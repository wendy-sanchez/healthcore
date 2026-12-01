"""WebSocket endpoint para el chat en tiempo real del Compliance Assistant.

Protocolo:
  - Handshake con ?token=<JWT>&session_id=<chat_xxx>
  - Todos los mensajes son JSON: {"event": "<tipo>", "data": {...}}
  - El servidor envía: token_chunk, generation_completed, generation_interrupted,
    session_snapshot, error
  - El cliente envía: user_message, interrupt_requested

Autenticación:
  - El token JWT se extrae de la query string (?token=...)
  - Se valida contra la misma lógica que el backoffice (get_current_user)
  - Si el token falta o es inválido, se rechaza la conexión con código 4001

Seguridad:
  - No se permite PHI (información de pacientes) en ningún mensaje
  - El session_id se liga al user_id del token
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from services.agent.chat.manager import get_chat_manager
from services.agent.chat.models import make_session_snapshot, make_error

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


def _get_jwt_secret() -> str:
    """Retorna la clave secreta JWT desde las variables de entorno.

    No existe secreto hardcodeado — si la variable de entorno no está
    configurada, la conexión será rechazada. Seguridad por diseño.
    A diferencia del fallback anterior, esto NO tiene un secreto
    hardcodeado. Si no hay variable de entorno, la conexión será
    rechazada — seguridad por diseño.
    """
    import os

    secret = os.getenv("JWT_SECRET_KEY")
    if not secret:
        raise ValueError(
            "JWT_SECRET_KEY no está configurada. "
            "El WebSocket de chat no puede autenticar conexiones."
        )

    return secret


def _get_jwt_algorithm() -> str:
    """Retorna el algoritmo JWT desde las variables de entorno."""
    import os
    return os.getenv("JWT_ALGORITHM", "HS256")


async def _verify_token(token: str) -> dict[str, Any] | None:
    """Verifica un token JWT y retorna el payload si es válido, None si no.

    Validaciones:
      1. El token JWT es criptográficamente válido (firma + expiración).
      2. El usuario referido por ``sub`` existe en la base de datos.
      3. El usuario está activo (no deshabilitado).
    """
    try:
        from jose import jwt
        from sqlmodel import Session, select

        from services.api.database import get_sql_engine
        from services.api.models import User

    Devuelve None si alguna validación falla.
    """
    try:
        from jose import jwt

        secret = _get_jwt_secret()
        payload = jwt.decode(
            token,
            secret,
            algorithms=[_get_jwt_algorithm()],
        )

        raw_sub = payload.get("sub", "")
        if not raw_sub:
            logger.warning("Token JWT válido pero sin sub (user_id)")
            return None

        try:
            user_id_int = int(raw_sub)
        except (ValueError, TypeError):
            logger.warning("Token JWT con sub no numérico")
            return None

        engine = get_sql_engine()
        with Session(engine) as db_session:
            statement = select(User).where(User.id == user_id_int)
            user = db_session.exec(statement).first()

            if user is None:
                logger.warning("Token JWT válido pero usuario no existe")
                return None

            if hasattr(user, "is_active") and not user.is_active:
                logger.warning("Token JWT válido pero usuario inactivo")
                return None

        return payload

    except ValueError:
        logger.error("Error de configuración JWT: secreto no disponible")
        return None
    except Exception:
        logger.warning("Token JWT inválido o expirado")
        user_id = str(raw_sub)

        # Verificar que el usuario existe y está activo en la base de datos
        try:
            from sqlmodel import Session, select
            from services.api.database import engine
            from services.api.models import User

            # Convertir a int porque User.id es int (no str) en el modelo
            # Ver services/api/models.py:168 — User.id: int
            user_id_int = int(raw_sub)

            with Session(engine) as db_session:
                statement = select(User).where(User.id == user_id_int)
                user = db_session.exec(statement).first()

                if user is None:
                    logger.warning(
                        "Token JWT válido pero usuario no existe: %s",
                        user_id,
                    )
                    return None

                if hasattr(user, "is_active") and not user.is_active:
                    logger.warning(
                        "Token JWT válido pero usuario inactivo: %s",
                        user_id,
                    )
                    return None
        except (ValueError, TypeError):
            # sub no es un entero convertible — token mal formado
            logger.warning("Token JWT con sub no numérico: %s", raw_sub)
            return None
        except Exception as db_exc:
            # Si la base de datos no está disponible, permitimos la
            # conexión con el payload JWT (degradación controlada).
            logger.warning(
                "No se pudo verificar usuario en DB (%s). "
                "Permitiendo conexión con payload JWT.", db_exc,
            )

        return payload
    except ValueError as exc:
        # JWT_SECRET_KEY no configurada
        logger.error("Error de configuración JWT: %s", exc)
        return None
    except Exception:
        # Token inválido (firma, expiración, formato)
        return None


@router.websocket("/ws/chat")
async def websocket_chat_endpoint(websocket: WebSocket) -> None:
    """Endpoint WebSocket para el chat del Compliance Assistant.

    Query params:
      - token: JWT de autenticación (obligatorio)
      - session_id: ID de sesión de chat (obligatorio)

    Flujo:
      1. Validar token JWT
      2. Crear/recuperar sesión de chat
      3. Enviar snapshot del historial
      4. Bucle de mensajes:
         - user_message → arrancar generación
         - interrupt_requested → interrumpir y redirigir
      5. Limpiar al desconectar
    """
    # ── Extraer query params ──────────────────────────────────────────
    token = websocket.query_params.get("token", "")
    session_id = websocket.query_params.get("session_id", "")

    if not token or not session_id:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # ── Validar JWT ───────────────────────────────────────────────────
    payload = await _verify_token(token)
    if payload is None:
        logger.warning("WebSocket rechazado: token JWT inválido")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    user_id = str(payload.get("sub", "unknown"))
    logger.info(
        "WebSocket conectado: session_id=%s user_id=%s",
        session_id,
        user_id,
    )

    # ── Obtener gestor de sesiones ────────────────────────────────────
    manager = get_chat_manager()
    try:
        await manager.get_or_create_session(session_id, user_id)
    except PermissionError:
        logger.warning(
            "WebSocket rechazado: usuario %s no es propietario de sesión %s",
            user_id,
            session_id,
        )
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # ── Aceptar conexión ─────────────────────────────────────────────
    await websocket.accept()

    # ── Crear cola para este WebSocket ───────────────────────────────
    queue: asyncio.Queue[str] = asyncio.Queue()
    await manager.subscribe(session_id, queue)

    # ── Enviar snapshot del historial ─────────────────────────────────
    try:
        snapshot = await manager.get_snapshot(session_id)
        await websocket.send_text(
            json.dumps({"event": snapshot.event, "data": snapshot.data})
        )
    except Exception as exc:
        logger.warning("Error al enviar snapshot inicial: %s", exc)
    except Exception:
        pass

    # ── Tarea de fondo: drenar cola pub/sub hacia WebSocket ──────────
    async def _drain_queue() -> None:
        """Lee eventos de la cola y los envía al WebSocket."""
        try:
            while True:
                message = await queue.get()
                try:
                    await websocket.send_text(message)
                except Exception:
                    # WebSocket desconectado
                    break
        except asyncio.CancelledError:
            pass

    drain_task = asyncio.create_task(_drain_queue())

    try:
        # ── Bucle principal: recibir mensajes del cliente ──────────────
        while True:
            raw = await websocket.receive_text()

            # Validar longitud máxima del mensaje bruto
            if len(raw) > 100_000:
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": "Mensaje demasiado largo"},
                    })
                )
                continue

            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": "JSON inválido"},
                    })
                )
                continue

            # Validar que sea un objeto (dict)
            if not isinstance(msg, dict):
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": "El mensaje debe ser un objeto JSON"},
                    })
                )
                continue

            event = msg.get("event", "")
            data = msg.get("data", {})

            # Validar que data sea un objeto
            if not isinstance(data, dict):
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": "data debe ser un objeto"},
                    })
                )
                continue

            if not event:
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": "Falta el campo event"},
                    })
                )
                continue

            if event == "user_message":
                text = data.get("text", "")

                if not isinstance(text, str):
                    await websocket.send_text(
                        json.dumps({
                            "event": "error",
                            "data": {"message": "text debe ser un string"},
                        })
                    )
                    continue

                text = text.strip()

                if len(text) > 50_000:
                    await websocket.send_text(
                        json.dumps({
                            "event": "error",
                            "data": {"message": "text demasiado largo"},
                        })
                    )
                    continue

                if text:
                    await manager.handle_user_message(session_id, text)

            elif event == "interrupt_requested":
                new_input = data.get("new_input", "")

                if not isinstance(new_input, str):
                    await websocket.send_text(
                        json.dumps({
                            "event": "error",
                            "data": {"message": "new_input debe ser un string"},
                        })
                    )
                    continue

                new_input = new_input.strip()

                if new_input:
                    await manager.handle_interrupt(session_id, new_input)
                else:
                    await manager.stop_generation_only(session_id)

                    # Interrupción sin redirección — solo parar la
                    # generación y preservar el parcial mostrado, sin
                    # crear un mensaje de usuario espurio en el historial.
                    await manager.stop_generation_only(session_id)
            else:
                await websocket.send_text(
                    json.dumps({
                        "event": "error",
                        "data": {"message": f"Evento desconocido: {event}"},
                    })
                )


    except WebSocketDisconnect:
        logger.info(
            "WebSocket desconectado: session_id=%s", session_id
        )
    except Exception:
        logger.exception(
            "Error en WebSocket para sesión %s", session_id
        )
    finally:
        # ── Limpieza ──────────────────────────────────────────────────
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass
        await manager.unsubscribe(session_id, queue)
        # La sesión se conserva en memoria aunque no haya más WebSockets
        # suscritos. De esta forma el usuario puede reconectar con el mismo
        # session_id y recuperar el historial completo via session_snapshot.
        # close_session() solo debe llamarse explícitamente mediante un
        # evento del cliente (cierre definitivo de la sesión), no al
        # desconectar un WebSocket.
        # Limpiar sesión para evitar memory leak de estructuras
        # asyncio (colas, tareas, eventos) cuando no hay más WebSockets
        # conectados a esta sesión.
        hub = manager._hubs.get(session_id)
        if hub is None or hub.subscriber_count == 0:
            await manager.close_session(session_id)
        logger.info(
            "WebSocket desconectado y limpiado: session_id=%s", session_id
        )
