from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import AsyncGenerator, Generator

from dotenv import load_dotenv
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine
from tinydb import TinyDB
from tinydb.table import Table

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "process" / "suppliers_db.json"
SUPPLIERS_TABLE = "suppliers"
USERS_TABLE = "users"
PROFILES_TABLE = "profiles"
RESET_TOKENS_TABLE = "reset_tokens"
RATE_LIMITS_TABLE = "password_reset_rate_limits"
AUDIT_LOG_TABLE = "password_reset_audit"

_db: TinyDB | None = None

# ── SQLModel / Supabase engine ───────────────────────────────────────

DATABASE_URL: str | None = os.getenv("DATABASE_URL")

_engine = None


def get_sql_engine():
    """Lazy-init the SQLModel engine pointing to Supabase (PostgreSQL)."""
    global _engine
    if _engine is None:
        if not DATABASE_URL:
            raise RuntimeError(
                "DATABASE_URL no está configurada. "
                "Define esta variable en el fichero .env"
            )
        url = DATABASE_URL
        # Si psycopg (v3) no está instalado, usar psycopg2
        if url.startswith("postgresql://"):
            try:
                import psycopg  # noqa: F401
            except ImportError:
                url = url.replace("postgresql://", "postgresql+psycopg2://")
        _engine = create_engine(url, echo=False, pool_pre_ping=True)
    return _engine


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a SQLModel session per request."""
    engine = get_sql_engine()
    with Session(engine) as session:
        yield session


def init_supabase_schema() -> None:
    """Create all tables in Supabase on application startup.
    Gracefully skips if DATABASE_URL is not set.
    """
    if not DATABASE_URL:
        logger.info("DATABASE_URL no configurada. Omitiendo inicialización de Supabase.")
        return
    engine = get_sql_engine()
    SQLModel.metadata.create_all(engine)
    from inventory_migration import migrate_inventory
    migrate_inventory(engine)

    # Create telemetry_events table (not managed by SQLModel to avoid
    # Python 3.14 / SQLModel compat issue with model-level imports)
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS telemetry_events (
                id              BIGSERIAL    PRIMARY KEY,
                event_id        VARCHAR(36)  NOT NULL UNIQUE,
                timestamp       TIMESTAMPTZ  NOT NULL,
                session_id      VARCHAR(128) NOT NULL,
                user_id         VARCHAR(128) NOT NULL,
                event_type      VARCHAR(64)  NOT NULL,
                schema_version  VARCHAR(16)  NOT NULL,
                request_id      VARCHAR(128) NOT NULL,
                tags            JSONB,
                created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
            )
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_telemetry_events_timestamp ON telemetry_events (timestamp)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_telemetry_events_event_type ON telemetry_events (event_type)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_telemetry_events_tags ON telemetry_events USING GIN (tags)"))
        conn.commit()


# ── TinyDB existing ──────────────────────────────────────────────────


def get_db_path() -> Path:
    raw_path = os.getenv("HEALTHCORE_DB_PATH")
    return Path(raw_path).expanduser().resolve() if raw_path else DEFAULT_DB_PATH


def get_tinydb() -> TinyDB:
    global _db
    if _db is None:
        path = get_db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _db = TinyDB(path, indent=2, ensure_ascii=False)
    return _db


def get_suppliers_table() -> Table:
    return get_tinydb().table(SUPPLIERS_TABLE)


def get_users_table() -> Table:
    return get_tinydb().table(USERS_TABLE)


def get_profiles_table() -> Table:
    return get_tinydb().table(PROFILES_TABLE)


def get_reset_tokens_table() -> Table:
    return get_tinydb().table(RESET_TOKENS_TABLE)


def get_rate_limits_table() -> Table:
    """Tabla para control de tasa: impide abusos en /forgot-password por email."""
    return get_tinydb().table(RATE_LIMITS_TABLE)


def get_audit_log_table() -> Table:
    """Registro de auditoría de eventos de restablecimiento de contraseña."""
    return get_tinydb().table(AUDIT_LOG_TABLE)


def close_db() -> None:
    global _db
    if _db is not None:
        _db.close()
        _db = None
