"""Control de tasa para el endpoint de restablecimiento de contraseña.

Previene abusos limitando el número de solicitudes de restablecimiento
por hash de email en una ventana de tiempo configurable.

PRIVACIDAD:
    - Los emails solo se usan para derivar un hash SHA-256 truncado.
    - El hash truncado se almacena en TinyDB (no el email original).
    - Los logs solo referencian el hash truncado, nunca el email.

FAIL-CLOSED:
    - Si la base de datos no está disponible, la solicitud se DENIEGA
      (retorna False) para evitar que una falla permita abusos.
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone

import database

logger = logging.getLogger(__name__)

# Número máximo de solicitudes de restablecimiento permitidas por hash de email
# en la ventana de tiempo configurada.
RATE_LIMIT_MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "5"))
RATE_LIMIT_WINDOW_MINUTES = int(os.getenv("RATE_LIMIT_WINDOW_MINUTES", "60"))


def _email_hash(email: str) -> str:
    """Deriva un hash truncado SHA-256 del email para almacenar en logs y DB.

    Nunca se persiste ni loguea el email original.
    """
    raw = email.strip().lower().encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _now() -> datetime:
    """Devuelve el timestamp UTC actual."""
    return datetime.now(timezone.utc)


def check_rate_limit(email: str) -> bool:
    """Verifica si el hash de email ha superado el límite de solicitudes.

    Args:
        email: Email original (solo se usa para derivar hash, nunca se loguea).

    Returns:
        ``True`` si la solicitud está dentro del límite (permitida),
        ``False`` si se ha superado el límite (denegada) o si hay un error.
    """
    email_id = _email_hash(email)

    try:
        table = database.get_rate_limits_table()
    except Exception:
        logger.warning("Rate limit (hash=%s): DB no disponible — denegando (fail-closed)", email_id)
        return False

    window_start = _now() - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)

    # Limpiar entradas antiguas (ventana expirada) para este hash.
    _clean_stale_entries(table, email_id, window_start)

    try:
        # Contar solicitudes activas (dentro de la ventana) para este hash.
        active_count = table.count(
            lambda d: d.get("email_hash") == email_id
            and datetime.fromisoformat(d["timestamp"]) >= window_start
        )

        if active_count >= RATE_LIMIT_MAX_REQUESTS:
            logger.info("Rate limit excedido para hash=%s (%d/%d)", email_id, active_count, RATE_LIMIT_MAX_REQUESTS)
            from inventory_telemetry import signal
            signal("auth_rate_limit_triggered", {"application": "healthcore_api", "endpoint_group": "password_reset",
                "limit_window_seconds": RATE_LIMIT_WINDOW_MINUTES * 60, "limit_action": "blocked"})
            return False

        # Registrar la nueva solicitud con hash, no email original.
        table.insert({"email_hash": email_id, "timestamp": _now().isoformat()})
        return True
    except Exception:
        logger.warning("Rate limit (hash=%s): error interno — denegando (fail-closed)", email_id)
        return False


def _clean_stale_entries(table, email_hash: str, window_start: datetime) -> None:
    """Elimina entradas antiguas para un hash de email, ignorando fallos de TinyDB."""
    try:
        stale_ids: list[int] = []
        for doc in table:
            if doc.get("email_hash") == email_hash:
                ts = doc.get("timestamp")
                if ts is None or datetime.fromisoformat(ts) < window_start:
                    stale_ids.append(doc.doc_id)
        if stale_ids:
            table.remove(doc_ids=stale_ids)
    except Exception:
        logger.warning("Error al limpiar entradas antiguas de rate limit (hash=%s)", email_hash[:8])