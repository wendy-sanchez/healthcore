"""Seed a default admin user in TinyDB for the backoffice login.

Works without importing services/api/models.py (which crashes on Python 3.14
due to SQLModel incompatibility).

Usage:
    # With explicit passwords (recommended):
    SEED_ADMIN_PASSWORD="<strong-password>" SEED_TEST_PASSWORD="<strong-password>" \
        python services/telemetry/seed_auth_users.py

    # Without env vars (generates cryptographically random passwords):
    python services/telemetry/seed_auth_users.py

Security:
    - Passwords MUST come from environment variables, not from code.
    - If not set, a cryptographically secure random password is generated
      using secrets.token_urlsafe(32) — no hardcoded defaults.
    - In CI/production, set SEED_ADMIN_PASSWORD and SEED_TEST_PASSWORD.
"""

import os
import secrets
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


def _get_password(env_var: str) -> str:
    """Get password from environment variable or generate a secure random one.

    Priority:
    1. Environment variable (SEED_ADMIN_PASSWORD or SEED_TEST_PASSWORD).
    2. Cryptographically secure random password via secrets.token_urlsafe(32).

    No hardcoded defaults, no fallback passwords, no credentials in code.
    """
    pwd = os.getenv(env_var)
    if pwd:
        return pwd
    return secrets.token_urlsafe(32)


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

    admin_pass = _get_password("SEED_ADMIN_PASSWORD")
    test_pass = _get_password("SEED_TEST_PASSWORD")

    seed_user(_ADMIN_EMAIL, admin_pass, "admin", "Admin HealthCore", "+1-555-0000")
    seed_user(_TEST_EMAIL, test_pass, "user", "Test User", "+1-555-0100")
    print("\nDone. Users are available in TinyDB.")


if __name__ == "__main__":
    main()