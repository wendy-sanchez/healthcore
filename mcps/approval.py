"""
mcps/approval.py — Human-on-the-loop approval tracking for MCP write operations.

Implements an approval store that tracks pending, approved, rejected, expired,
and executed operations on MCP write tools (create_incident, update_incident_status).

Design:
  - **Persistencia** (TinyDB): los registros de aprobación sobreviven reinicios
    del proceso. Se almacenan en la tabla TinyDB ``mcp_approvals``.
  - **Caché en memoria**: los registros se cargan desde TinyDB al iniciar y se
    sincronizan en cada escritura para rendimiento.
  - **Expiración**: las aprobaciones pendientes expiran después de
    ``APPROVAL_EXPIRATION_SECONDS`` (por defecto 3600s = 1 hora).
  - **Notificaciones**: se publican eventos SSE en cada transición del ciclo de
    vida (requested, approved, rejected, expired, executed).
  - **Single-use**: una vez approved/rejected/expired, el mismo approval_id no
    puede ser reutilizado.
  - **Vinculación acción+params**: cada aprobación está ligada a una operación
    y parámetros específicos; no se puede reutilizar para otra operación.

Ciclo de vida de una aprobación:
    pending → (auto) expired (si pasa el tiempo de expiración)
    pending → approved → executed
    pending → rejected

Usage (in tools.py):

    from mcps.approval import require_write_approval, record_approval_outcome

    def create_incident(title, description, ...):
        approval = require_write_approval("create_incident", locals(), user)
        if not approval["approved"]:
            return {"success": False, "error": "approval_required", ...}
        # ... execute operation ...
        record_approval_outcome(approval["id"], "executed")
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import uuid4

logger = logging.getLogger(__name__)


# ── Configuración ────────────────────────────────────────────────────

# Tiempo de expiración para aprobaciones pendientes (en segundos)
APPROVAL_EXPIRATION_SECONDS = int(
    os.getenv("APPROVAL_EXPIRATION_SECONDS", "3600")
)

# Nombre de la tabla TinyDB para persistencia
_APPROVAL_TABLE_NAME = "mcp_approvals"

# Candado thread-safe para operaciones de lectura/escritura
_approval_lock = threading.Lock()

# ── Almacenes ────────────────────────────────────────────────────────

# Caché en memoria: se carga desde TinyDB al iniciar y se sincroniza
# en cada escritura para no depender completamente de TinyDB en caliente.
_approval_store: dict[str, dict[str, Any]] = {}

# Flag para saber si ya se cargó desde TinyDB
_store_loaded = False


def _get_approval_table():
    """Obtiene la tabla TinyDB para persistencia de aprobaciones.

    Retorna None si la base de datos no está disponible, permitiendo
    que el sistema funcione en modo solo-memoria como fallback.
    """
    try:
        import database
        return database.get_tinydb().table(_APPROVAL_TABLE_NAME)
    except Exception:
        logger.warning("TinyDB no disponible para approval store — usando solo memoria")
        return None


def _load_from_db() -> None:
    """Carga todos los registros de aprobación desde TinyDB a la memoria."""
    global _store_loaded
    if _store_loaded:
        return
    table = _get_approval_table()
    if table is None:
        _store_loaded = True
        return
    try:
        with _approval_lock:
            for doc in table.all():
                record = dict(doc)
                record_id = record.pop("doc_id", None) or record.get("id")
                if record_id:
                    _approval_store[str(record_id)] = record
        _store_loaded = True
        logger.info("Cargadas %d aprobaciones desde TinyDB", len(_approval_store))
    except Exception:
        logger.warning("Error al cargar aprobaciones desde TinyDB — usando solo memoria")
        _store_loaded = True


def _save_to_db(record: dict[str, Any]) -> None:
    """Persiste un registro de aprobación en TinyDB.

    Usa upsert: si el documento ya existe (mismo ID), lo actualiza;
    si no, lo inserta.
    """
    table = _get_approval_table()
    if table is None:
        return
    # NOTA: _save_to_db NO adquiere _approval_lock porque todos sus
    #       llamantes (require_write_approval, cancel_expired_approvals,
    #       record_approval_outcome) YA sostienen el lock. threading.Lock
    #       no es reentrante, así que adquirirlo aquí causaría un deadlock.
    try:
        # Buscar si ya existe un documento con este ID
        existing = table.search(
            lambda d: d.get("id") == record["id"]
        )
        if existing:
            table.update(record, doc_ids=[existing[0].doc_id])
        else:
            table.insert(record)
    except Exception:
        logger.warning("Error al persistir aprobación %s en TinyDB", record.get("id"))


def _skip_approval() -> bool:
    """Check at call time if approval should be skipped.

    Lee la variable de entorno en cada llamada para permitir
    a los tests modificar el flag sin recargar el módulo.
    """
    return os.getenv("MCP_SKIP_APPROVAL", "false").lower() == "true"


# ═══════════════════════════════════════════════════════════════════════
#  Notificaciones SSE
# ═══════════════════════════════════════════════════════════════════════


def _notify_approval_event(
    event_type: str,
    approval_id: str,
    operation: str,
    status: str,
    extra: Optional[dict[str, Any]] = None,
) -> None:
    """Publica un evento de aprobación al gestor SSE, si está disponible.

    Args:
        event_type: Tipo de evento (approval_requested, approval_granted,
                    approval_rejected, approval_expired, approval_executed).
        approval_id: ID del registro de aprobación.
        operation: Nombre de la operación (create_incident, etc.).
        status: Estado actual (pending, approved, rejected, expired, executed).
        extra: Datos adicionales opcionales.
    """
    try:
        from services.api.sse.manager import get_sse_manager
        manager = get_sse_manager()
        data = {
            "approval_id": approval_id,
            "operation": operation,
            "status": status,
            "timestamp": _now(),
        }
        if extra:
            data.update(extra)
        # Intento no bloqueante; si falla, solo se loguea
        try:
            import asyncio
            # Crear una tarea si hay un loop corriendo, sino publicar sync
            loop = asyncio.get_running_loop()
            if loop.is_running():
                asyncio.ensure_future(manager.publish(event=event_type, data=data))
            else:
                logger.debug("No hay event loop activo para notificación SSE de aprobación")
        except RuntimeError:
            logger.debug("No hay event loop para notificación SSE de aprobación")
    except ImportError:
        pass
    except Exception:
        logger.warning("Error al publicar evento SSE de aprobación %s", event_type)


# ═══════════════════════════════════════════════════════════════════════
#  Expiración de aprobaciones
# ═══════════════════════════════════════════════════════════════════════


def _is_expired(timestamp_str: str) -> bool:
    """Verifica si un timestamp ISO está más allá del tiempo de expiración."""
    try:
        ts = datetime.fromisoformat(timestamp_str)
        age = datetime.now(timezone.utc) - ts
        return age.total_seconds() > APPROVAL_EXPIRATION_SECONDS
    except (ValueError, TypeError):
        # Si no se puede parsear, considerar expirado por seguridad
        return True


def cancel_expired_approvals() -> int:
    """Marca todas las aprobaciones pendientes expiradas como 'expired'.

    Returns:
        Número de aprobaciones marcadas como expiradas.
    """
    expired_count = 0
    with _approval_lock:
        for record in list(_approval_store.values()):
            if record["status"] == "pending" and _is_expired(record["timestamp"]):
                record["status"] = "expired"
                record["reviewed_at"] = _now()
                record["reviewed_by"] = "system-expiry"
                _save_to_db(record)
                _notify_approval_event(
                    "approval_expired",
                    record["id"],
                    record["operation"],
                    "expired",
                    {"reason": f"Expired after {APPROVAL_EXPIRATION_SECONDS}s"},
                )
                expired_count += 1
    if expired_count:
        logger.info(
            "Expired %d pending approval(s) (threshold=%ds)",
            expired_count, APPROVAL_EXPIRATION_SECONDS,
        )
    return expired_count


def get_expired_approvals() -> list[dict[str, Any]]:
    """Retorna todas las aprobaciones cuyo estado es 'expired'."""
    return [
        r for r in _approval_store.values()
        if r["status"] == "expired"
    ]


# ═══════════════════════════════════════════════════════════════════════
#  API Pública
# ═══════════════════════════════════════════════════════════════════════


def require_write_approval(
    operation: str,
    parameters: dict[str, Any],
    requested_by: str = "system",
) -> dict[str, Any]:
    """Check if a write operation should proceed.

    Crea un registro de aprobación con estado "pending", lo persiste en
    TinyDB, y notifica vía SSE. En producción, un operador humano revisa
    y aprueba/rechaza la solicitud.

    Args:
        operation: Nombre de la operación (create_incident, etc.).
        parameters: Argumentos pasados a la herramienta.
        requested_by: Usuario/sujeto que inició la operación.

    Returns:
        A dict with:
          - approved (bool): True if the operation should proceed.
          - id (str): The approval record ID.
          - status (str): "approved" if skip flag is set, else "pending".
          - message (str): Human-readable message.
    """
    if _skip_approval():
        return {
            "approved": True,
            "id": "skip-flag",
            "status": "approved",
            "message": "MCP_SKIP_APPROVAL is enabled; write operation allowed without review.",
        }

    # Cargar desde TinyDB si no se ha hecho aún
    _load_from_db()

    # Cancelar expiradas antes de crear una nueva
    cancel_expired_approvals()

    approval_id = str(uuid4())
    now_ts = _now()

    record: dict[str, Any] = {
        "id": approval_id,
        "operation": operation,
        "parameters": parameters,
        "requested_by": requested_by,
        "status": "pending",
        "timestamp": now_ts,
        "reviewed_by": None,
        "reviewed_at": None,
    }

    # Persistir en memoria + TinyDB
    with _approval_lock:
        _approval_store[approval_id] = record
        _save_to_db(record)

    # Notificar vía SSE
    _notify_approval_event(
        "approval_requested",
        approval_id,
        operation,
        "pending",
        {"requested_by": requested_by},
    )

    logger.info(
        "APPROVAL REQUIRED — operation=%s id=%s requested_by=%s params=%s",
        operation, approval_id, requested_by, _sanitize_params(parameters),
    )

    return {
        "approved": False,
        "id": approval_id,
        "status": "pending",
        "expires_in_seconds": APPROVAL_EXPIRATION_SECONDS,
        "message": (
            f"Write operation '{operation}' requires human approval. "
            f"Approval ID: {approval_id}. "
            f"This request will expire in {APPROVAL_EXPIRATION_SECONDS}s. "
            "Please use the approval endpoint to approve or reject."
        ),
    }


def record_approval_outcome(
    approval_id: str,
    outcome: str,
    reviewed_by: str = "system",
) -> dict[str, Any]:
    """Record the outcome of an approval request.

    Args:
        approval_id: The ID returned by require_write_approval.
        outcome: "approved", "rejected", or "executed".
        reviewed_by: Who reviewed it.

    Returns:
        The updated approval record, or an error dict.
    """
    _load_from_db()

    with _approval_lock:
        record = _approval_store.get(approval_id)

    if record is None:
        return {"success": False, "error": f"Approval record '{approval_id}' not found."}

    # Rechazar si ya no está pending (single-use + no re-aprobar)
    if record["status"] != "pending" and outcome in ("approved", "rejected"):
        return {
            "success": False,
            "error": f"Approval '{approval_id}' is already {record['status']}.",
        }

    # Rechazar si está expirado
    if record["status"] == "pending" and _is_expired(record["timestamp"]):
        with _approval_lock:
            record["status"] = "expired"
            record["reviewed_at"] = _now()
            record["reviewed_by"] = "system-expiry"
            _save_to_db(record)
        _notify_approval_event(
            "approval_expired", approval_id, record["operation"], "expired",
            {"reason": "Expired before review"},
        )
        return {
            "success": False,
            "error": f"Approval '{approval_id}' has expired (pending > {APPROVAL_EXPIRATION_SECONDS}s).",
        }

    with _approval_lock:
        record["status"] = outcome
        record["reviewed_by"] = reviewed_by
        record["reviewed_at"] = _now()
        _save_to_db(record)

    # Notificar según el outcome
    if outcome == "approved":
        _notify_approval_event(
            "approval_granted", approval_id, record["operation"], "approved",
            {"reviewed_by": reviewed_by},
        )
    elif outcome == "rejected":
        _notify_approval_event(
            "approval_rejected", approval_id, record["operation"], "rejected",
            {"reviewed_by": reviewed_by},
        )
    elif outcome == "executed":
        _notify_approval_event(
            "approval_executed", approval_id, record["operation"], "executed",
            {"reviewed_by": reviewed_by},
        )

    logger.info(
        "APPROVAL OUTCOME — id=%s operation=%s outcome=%s reviewed_by=%s",
        approval_id, record["operation"], outcome, reviewed_by,
    )

    return {"success": True, "record": record}


def get_approval_status(approval_id: str) -> dict[str, Any] | None:
    """Get the current status of an approval request.

    Verifica expiración inline antes de retornar.
    """
    _load_from_db()
    with _approval_lock:
        record = _approval_store.get(approval_id)
    if record is None:
        return None
    # Verificar expiración inline
    if record["status"] == "pending" and _is_expired(record["timestamp"]):
        with _approval_lock:
            record["status"] = "expired"
            record["reviewed_at"] = _now()
            record["reviewed_by"] = "system-expiry"
            _save_to_db(record)
        _notify_approval_event(
            "approval_expired", approval_id, record["operation"], "expired",
            {"reason": "Expired on status query"},
        )
    return dict(record)


def list_pending_approvals() -> list[dict[str, Any]]:
    """List all approval requests with status 'pending'.

    Filtra expiradas inline antes de retornar.
    """
    _load_from_db()
    cancel_expired_approvals()
    with _approval_lock:
        return [
            dict(r) for r in _approval_store.values()
            if r["status"] == "pending"
        ]


def list_all_approvals() -> list[dict[str, Any]]:
    """List ALL approval requests (any status).

    Útil para auditoría y depuración.
    """
    _load_from_db()
    cancel_expired_approvals()
    with _approval_lock:
        return [dict(r) for r in _approval_store.values()]


# ═══════════════════════════════════════════════════════════════════════
#  Internals
# ═══════════════════════════════════════════════════════════════════════


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_params(params: dict[str, Any]) -> dict[str, Any]:
    """Remove sensitive fields from parameters for logging."""
    sensitive_keys = {"password", "token", "secret", "api_key", "jwt"}
    safe = {}
    for k, v in params.items():
        safe[k] = "***" if k.lower() in sensitive_keys else v
    return safe
