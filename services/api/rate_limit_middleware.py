"""
services/api/rate_limit_middleware.py — Rate limiting para endpoints de la API.

Extiende el patrón de rate limiting existente (``services/api/rate_limiter.py``)
a los endpoints que invocan modelos de lenguaje: RAG, Knowledge, Chat, y RFP.

Características:
  - Ventana de tiempo configurable por endpoint.
  - Límite de requests configurable por endpoint.
  - Clave por usuario (basada en JWT ``sub``) para rate limiting autenticado.
  - **Default-deny**: los endpoint_group desconocidos son DENEGADOS.
  - **Concurrencia**: candado thread-safe alrededor del patrón read/count/write
    para evitar race conditions en TinyDB (que no es atómico).
  - **Validación de configuración**: valores cero o negativos se rechazan.
  - Fail-closed: si la base de datos no está disponible, se DENIEGA.
  - Telemetría: emite señal ``rate_limit_triggered`` cuando se bloquea.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

import database

logger = logging.getLogger(__name__)

# ── Candado thread-safe para operaciones TinyDB no atómicas ──────────
_tinydb_operation_lock = threading.Lock()

# Cache de validación de config para no repetir en cada request
_config_validated: bool = False


def _validate_config_value(value: int, name: str, endpoint: str) -> int:
    """Valida que un valor de configuración sea positivo.

    Si el valor es <= 0, retorna el valor por defecto y loguea un warning.
    Esto previene configuraciones inválidas (cero o negativas) que causarían
    bloqueos inmediatos o ventanas imposibles.
    """
    if value <= 0:
        logger.warning(
            "Rate limit config inválido para %s/%s: %d. Usando valor por defecto.",
            endpoint, name, value,
        )
        # Valores por defecto seguros
        defaults = {
            "rag_query": {"max_requests": 30, "window_seconds": 60},
            "knowledge_query": {"max_requests": 30, "window_seconds": 60},
            "chat_ws": {"max_requests": 20, "window_seconds": 60},
            "rfp_upload": {"max_requests": 10, "window_seconds": 300},
        }
        return defaults.get(endpoint, {}).get(name, 1)
    return value


# ── Configuración por defecto (se puede sobrescribir vía env) ─────────

# Límites por endpoint (requests / ventana)
# Se pueden configurar individualmente con variables de entorno:
#   RATE_LIMIT_<ENDPOINT>_MAX_REQUESTS
#   RATE_LIMIT_<ENDPOINT>_WINDOW_SECONDS

_RATE_LIMIT_CONFIG: dict[str, dict[str, int]] = {
    "rag_query": {
        "max_requests": _validate_config_value(
            int(os.getenv("RATE_LIMIT_RAG_MAX_REQUESTS", "30")),
            "max_requests", "rag_query",
        ),
        "window_seconds": _validate_config_value(
            int(os.getenv("RATE_LIMIT_RAG_WINDOW_SECONDS", "60")),
            "window_seconds", "rag_query",
        ),
    },
    "knowledge_query": {
        "max_requests": _validate_config_value(
            int(os.getenv("RATE_LIMIT_KNOWLEDGE_MAX_REQUESTS", "30")),
            "max_requests", "knowledge_query",
        ),
        "window_seconds": _validate_config_value(
            int(os.getenv("RATE_LIMIT_KNOWLEDGE_WINDOW_SECONDS", "60")),
            "window_seconds", "knowledge_query",
        ),
    },
    "chat_ws": {
        "max_requests": _validate_config_value(
            int(os.getenv("RATE_LIMIT_CHAT_MAX_REQUESTS", "20")),
            "max_requests", "chat_ws",
        ),
        "window_seconds": _validate_config_value(
            int(os.getenv("RATE_LIMIT_CHAT_WINDOW_SECONDS", "60")),
            "window_seconds", "chat_ws",
        ),
    },
    "rfp_upload": {
        "max_requests": _validate_config_value(
            int(os.getenv("RATE_LIMIT_RFP_MAX_REQUESTS", "10")),
            "max_requests", "rfp_upload",
        ),
        "window_seconds": _validate_config_value(
            int(os.getenv("RATE_LIMIT_RFP_WINDOW_SECONDS", "300")),
            "window_seconds", "rfp_upload",
        ),
    },
}


def _user_key(user_id: str, endpoint_group: str) -> str:
    """Deriva una clave única por usuario+endpoint.

    Usa SHA-256 truncado para no almacenar el user_id original
    en logs o en la base de datos (aunque TinyDB es local).
    """
    raw = f"{user_id}::{endpoint_group}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def check_endpoint_rate_limit(
    user_id: str,
    endpoint_group: str,
) -> bool:
    """Verifica si el usuario ha superado el límite de requests para un endpoint.

    Args:
        user_id: Identificador del usuario (sub del JWT). Si está vacío o no es
                 string, se deniega (fail-closed).
        endpoint_group: Grupo de endpoint (rag_query, knowledge_query,
                       chat_ws, rfp_upload).

    Returns:
        ``True`` si la solicitud está dentro del límite.
        ``False`` si se ha superado el límite, si el endpoint es desconocido
        (default-deny), o si hay un error (fail-closed).
    """
    # ── Validar user_id ──
    if not user_id or not isinstance(user_id, str):
        logger.warning(
            "Rate limit: user_id inválido o vacío — denegando (fail-closed)",
        )
        return False

    # ── Default-deny: endpoint desconocido ──
    config = _RATE_LIMIT_CONFIG.get(endpoint_group)
    if config is None:
        logger.warning(
            "Rate limit: endpoint_group desconocido '%s' — denegando (default-deny)",
            endpoint_group,
        )
        return False

    max_requests = config["max_requests"]
    window_seconds = config["window_seconds"]
    key = _user_key(user_id, endpoint_group)

    try:
        table = database.get_rate_limits_table()
    except Exception:
        logger.warning(
            "Rate limit (key=%s, endpoint=%s): DB no disponible — denegando (fail-closed)",
            key[:8], endpoint_group,
        )
        return False

    window_start = _now() - timedelta(seconds=window_seconds)

    # ── Operación atómica bajo candado thread-safe ──
    # TinyDB no proporciona operaciones atómicas de read/count/write.
    # El candado threading.Lock asegura que dos requests concurrentes
    # no lean el mismo contador antes de que el otro haya insertado.
    with _tinydb_operation_lock:
        try:
            # Limpiar entradas antiguas (bajo el lock para consistencia)
            _clean_stale_entries(table, key, window_start)

            # Contar solicitudes activas
            active_count = table.count(
                lambda d: d.get("key") == key
                and datetime.fromisoformat(d["timestamp"]) >= window_start
            )

            if active_count >= max_requests:
                logger.info(
                    "Rate limit excedido (key=%s, endpoint=%s, %d/%d)",
                    key[:8], endpoint_group, active_count, max_requests,
                )
                # Emitir señal de telemetría
                try:
                    from inventory_telemetry import signal
                    signal("rate_limit_triggered", {
                        "application": "healthcore_api",
                        "endpoint_group": endpoint_group,
                        "limit_window_seconds": window_seconds,
                        "limit_action": "blocked",
                    })
                except ImportError:
                    pass
                return False

            # Registrar la nueva solicitud (bajo el lock)
            table.insert({
                "key": key,
                "endpoint_group": endpoint_group,
                "timestamp": _now().isoformat(),
            })
            return True
        except Exception:
            logger.warning(
                "Rate limit (key=%s, endpoint=%s): error interno — denegando (fail-closed)",
                key[:8], endpoint_group,
            )
            return False


def _clean_stale_entries(table, key: str, window_start: datetime) -> None:
    """Elimina entradas antiguas para una clave, ignorando fallos de TinyDB.

    Se invoca dentro del candado ``_tinydb_operation_lock`` para evitar
    que otro hilo lea entradas que están siendo eliminadas.
    """
    try:
        stale_ids: list[int] = []
        for doc in table:
            if doc.get("key") == key:
                ts = doc.get("timestamp")
                if ts is None or datetime.fromisoformat(ts) < window_start:
                    stale_ids.append(doc.doc_id)
        if stale_ids:
            table.remove(doc_ids=stale_ids)
    except Exception:
        logger.warning("Error al limpiar entradas antiguas de rate limit (key=%s)", key[:8])
