"""Seed a default admin user in TinyDB for the backoffice login.

Works without importing services/api/models.py (which crashes on Python 3.14
due to SQLModel incompatibility).

Usage:
    # With explicit passwords (recommended):
    SEED_ADMIN_PASSWORD="<strong-password>" SEED_TEST_PASSWORD="<strong-password>" \
        python services/telemetry/seed_auth_users.py

    # With defaults (dev only, prints warning):
    python services/telemetry/seed_auth_users.py

Security:
    - Passwords MUST come from environment variables, not from code.
    - Default passwords are only for local development and print a warning.
    - In CI/production, set SEED_ADMIN_PASSWORD and SEED_TEST_PASSWORD.
"""

import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from passlib.hash import bcrypt
from tinydb import TinyDB, Query

# TinyDB path (same as database.py)
_TINYDB_PATH = Path(__file__).resolve().parents[2] / "data" / "process" / "suppliers_db.json"
_USERS_TABLE = "users"
_PROFILES_TABLE = "profiles"

_ADMIN_EMAIL = "admin@healthcore.com"
_TEST_EMAIL = "test@healthcore.com"


def _get_db() -> TinyDB:
    os.makedirs(_TINYDB_PATH.parent, exist_ok=True)
    return TinyDB(str(_TINYDB_PATH), indent=2, ensure_ascii=False)


def _get_password(env_var: str, label: str) -> str:
    """Get password from environment variable or use a default with warning."""
    pwd = os.getenv(env_var)
    if pwd:
        return pwd
    # Dev-only defaults (print warning)
    defaults = {
        "SEED_ADMIN_PASSWORD": "adminpass456",
        "SEED_TEST_PASSWORD": "securepassword123",
    }
    fallback = defaults.get(env_var)
    if fallback:
        print(f"⚠️  WARNING: {env_var} not set. Using default {label} password (dev only).")
        return fallback
    raise ValueError(f"{env_var} must be set in production/CI")


def seed_user(email: str, password: str, role: str, name: str, phone: str) -> bool:
    db = _get_db()
    users = db.table(_USERS_TABLE)
    profiles = db.table(_PROFILES_TABLE)

    # Check if user already exists
    existing = users.get(Query().email == email)
    if existing:
        print(f"✓ User {email} already exists (id={existing.doc_id}).")
        return True

    # Create user
    hashed = bcrypt.hash(password)
    now = datetime.now(timezone.utc).isoformat()
    user_doc_id = users.insert({
        "email": email,
        "hashed_password": hashed,
        "is_active": True,
        "role": role,
        "created_at": now,
    })

    # Create profile
    profiles.insert({
        "user_id": user_doc_id,
        "name": name,
        "phone": phone,
        "address": None,
    })

    print(f"✓ Created: {email} (id={user_doc_id}, role={role})")
    return True


def main():
    load_dotenv()

    print("=== Seed users for backoffice ===\n")
    print(f"Database: {_TINYDB_PATH}\n")

    admin_pass = _get_password("SEED_ADMIN_PASSWORD", "admin")
    test_pass = _get_password("SEED_TEST_PASSWORD", "test")

    seed_user(_ADMIN_EMAIL, admin_pass, "admin", "Admin HealthCore", "+1-555-0000")
    seed_user(_TEST_EMAIL, test_pass, "user", "Test User", "+1-555-0100")
    print("\nDone. Users are available in TinyDB.")


if __name__ == "__main__":
    main()