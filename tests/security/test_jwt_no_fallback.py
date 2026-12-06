"""Test: JWT no tiene fallback hardcodeado (A02).

Verifica que:
  - chat_ws.py no contiene secret hardcodeado
  - security.py exporta require_role (nuevo control de acceso por rol)
"""

import os
from pathlib import Path

import pytest

# Resolve repository root dynamically from this file's location
# tests/security/test_jwt_no_fallback.py -> tests/ -> repo root
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CHAT_WS_PATH = str(_REPO_ROOT / "services/api/routes/chat_ws.py")
SECURITY_PATH = str(_REPO_ROOT / "services/api/security.py")


def test_jwt_secret_no_hardcoded_fallback():
    """Verifica que chat_ws.py NO contiene un secret hardcodeado como fallback."""
    assert os.path.exists(CHAT_WS_PATH), f"{CHAT_WS_PATH} no existe"

    with open(CHAT_WS_PATH, "r") as f:
        content = f.read()

    for pattern in ["dev-secret-key", "change-in-production"]:
        assert pattern not in content, \
            f"Hardcoded JWT secret encontrado: '{pattern}' en {CHAT_WS_PATH}"


def test_jwt_secret_reads_from_env():
    """Verifica que el código lee JWT_SECRET_KEY de variable de entorno."""
    with open(CHAT_WS_PATH, "r") as f:
        content = f.read()

    assert "os.getenv" in content or "os.environ" in content, \
        "chat_ws.py no lee JWT_SECRET_KEY de variable de entorno"
    assert "JWT_SECRET_KEY" in content, \
        "JWT_SECRET_KEY no referenciado en chat_ws.py"


def test_require_role_exists():
    """Verifica que security.py exporta require_role para control de acceso por rol."""
    assert os.path.exists(SECURITY_PATH), f"{SECURITY_PATH} no existe"

    with open(SECURITY_PATH, "r") as f:
        content = f.read()

    assert "def require_role" in content, \
        "require_role() no está definida en security.py"
    assert "current_user.role not in roles" in content, \
        "require_role() no valida current_user.role contra los roles permitidos"