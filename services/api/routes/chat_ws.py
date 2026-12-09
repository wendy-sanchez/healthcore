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
  - Los errores de autenticación o de base de datos rechazan la conexión
  - Se validan la estructura y el tamaño de los mensajes recibidos

Nota:
  - La validación estructural de este endpoint no sustituye un detector
    específico de PHI (información sanitaria identificable).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from services.agent.chat.manager import get_chat_manager
from services.agent.chat.models import make_session_snapshot, make_error
from services.agent.guardrails.content_guard import classify_input_scope, ScopeClassification
from services.api.rate_limit_middleware import check_endpoint_rate_limit

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------


def _get_jwt_secret() -> str:
    """Retorna la clave secreta JWT desde las variables de entorno.

    No existe secreto hardcodeado â€” si la variable de entorno no está
    configurada, la conexión será rechazada. Seguridad por diseño.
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

    Por seguridad, si la base de datos no está disponible o la verificación
    del usuario falla, se rechaza la conexión (no hay degradación controlada
    que permita conexiones sin verificar).
    """
    try:
        from jose import jwt
        from sqlmodel import Session, select

        from services.api.database import get_sql_engine
        from services.api.models import User
    except ImportError:
        logger.warning("Dependencias de autenticación no disponibles")
        return None

    try:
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

        # Verificar que el usuario existe y está activo en la base de datos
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
        return None


# ---------------------------------------------------------------------------
# Enviar error al WebSocket (helper)
# ---------------------------------------------------------------------------


async def _send_error(websocket: WebSocket, message: str) -> None:
    """Envía un mensaje de error estructurado al WebSocket."""
    try:
        await websocket.send_text(
            json.dumps({
                "event": "error",
                "data": {"message": message},
            })
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Endpoint WebSocket
# ---------------------------------------------------------------------------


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
         - user_message -> arrancar generación
         - interrupt_requested -> interrumpir y redirigir
      5. Limpiar al desconectar
    """
    # Extraer query params
    token = websocket.query_params.get("token", "")
    session_id = websocket.query_params.get("session_id", "")

    if not token or not session_id:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # Validar JWT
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

    # Obtener gestor de sesiones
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

    # Aceptar conexión
    await websocket.accept()

    # Crear cola para este WebSocket
    queue: asyncio.Queue[str] = asyncio.Queue()
    await manager.subscribe(session_id, queue)

    # Enviar snapshot del historial
    try:
        snapshot = await manager.get_snapshot(session_id)
        await websocket.send_text(
            json.dumps(
                {"event": snapshot.event, "data": snapshot.data},
                ensure_ascii=False,
                default=str,
            )
        )
    except Exception as exc:
        logger.warning("Error al enviar snapshot inicial: %s", exc)

    # Tarea de fondo: drenar cola pub/sub hacia WebSocket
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
        # Bucle principal: recibir mensajes del cliente
        while True:
            raw = await websocket.receive_text()

            # Validar longitud máxima del mensaje bruto
            if len(raw) > 100_000:
                await _send_error(websocket, "Mensaje demasiado largo")
                continue

            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await _send_error(websocket, "JSON inválido")
                continue

            # Validar que sea un objeto (dict)
            if not isinstance(msg, dict):
                await _send_error(websocket, "El mensaje debe ser un objeto JSON")
                continue

            event = msg.get("event", "")
            data = msg.get("data", {})

            # Validar que data sea un objeto
            if not isinstance(data, dict):
                await _send_error(websocket, "data debe ser un objeto")
                continue

            if not event:
                await _send_error(websocket, "Falta el campo event")
                continue

            if event == "user_message":
                text = data.get("text", "")

                if not isinstance(text, str):
                    await _send_error(websocket, "text debe ser un string")
                    continue

                text = text.strip()

                if len(text) > 50_000:
                    await _send_error(websocket, "text demasiado largo")
                    continue

                # ── Rate limiting por usuario en WebSocket chat ──
                if not check_endpoint_rate_limit(user_id, "chat_ws"):
                    await _send_error(
                        websocket,
                        "Has excedido el límite de mensajes. Intenta de nuevo más tarde.",
                    )
                    continue

                # ── Content guardrail: clasificar input antes de llegar al LLM ──
                guard_result = classify_input_scope(text)
                if guard_result.blocked:
                    logger.info(
                        "WebSocket guardrail bloqueó mensaje: classification=%s user=%s",
                        guard_result.classification.value,
                        user_id,
                    )
                    # Enviar respuesta de bloqueo como un token_chunk
                    blocked_response = guard_result.response or (
                        "Lo siento, no puedo procesar esa solicitud."
                    )
                    await websocket.send_text(
                        json.dumps({
                            "event": "generation_completed",
                            "data": {
                                "message": {
                                    "role": "assistant",
                                    "content": blocked_response,
                                }
                            },
                        })
                    )
                    continue

                if text:
                    await manager.handle_user_message(session_id, text)

            elif event == "interrupt_requested":
                new_input = data.get("new_input", "")

                if not isinstance(new_input, str):
                    await _send_error(websocket, "new_input debe ser un string")
                    continue

                new_input = new_input.strip()

                if new_input:                    # ── Rate limiting por usuario en interrupción ──
                    if not check_endpoint_rate_limit(user_id, "chat_ws"):
                        await _send_error(
                            websocket,
                            "Has excedido el límite de mensajes. Intenta de nuevo más tarde.",
                        )
                        continue

                    # ── Content guardrail: validar new_input antes de
                    #    pasarlo al manager (misma protección que user_message) ──
                    guard_result = classify_input_scope(new_input)
                    if guard_result.blocked:
                        logger.info(
                            "WebSocket guardrail bloqueó interrupción: classification=%s user=%s",
                            guard_result.classification.value,
                            user_id,
                        )
                        blocked_response = guard_result.response or (
                            "Lo siento, no puedo procesar esa solicitud."
                        )
                        await websocket.send_text(
                            json.dumps({
                                "event": "generation_completed",
                                "data": {
                                    "message": {
                                        "role": "assistant",
                                        "content": blocked_response,
                                    }
                                },
                            })
                        )
                        continue
                    await manager.handle_interrupt(session_id, new_input)
                else:
                    # Interrupción sin redirección â€” solo parar la
                    # generación y preservar el parcial mostrado, sin
                    # crear un mensaje de usuario espurio en el historial.
                    await manager.stop_generation_only(session_id)
            else:
                await _send_error(
                    websocket, f"Evento desconocido: {event}"
                )

    except WebSocketDisconnect:
        logger.info("WebSocket desconectado: session_id=%s", session_id)
    except Exception:
        logger.exception("Error en WebSocket para sesión %s", session_id)
    finally:
        # Limpieza
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass

        await manager.unsubscribe(session_id, queue)

        # Si no quedan WebSockets conectados a esta sesión, liberamos
        # los recursos asyncio (cola, tarea, evento) para evitar memory
        # leak de estructuras asyncio. El estado de la sesión (mensajes
        # e historial) se conserva, permitiendo reconexión.
        hub = manager._hubs.get(session_id)
        if hub is None or hub.subscriber_count == 0:
            await manager.close_session(session_id)

        logger.info(
            "WebSocket desconectado y limpiado: session_id=%s", session_id
        )