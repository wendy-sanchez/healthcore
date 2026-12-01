"""Test: Endpoints del agente requieren autenticación JWT y rol staff/admin (A01).

Usa TestClient de FastAPI. Los tests verifican que:
  - Sin token → 401 UNAUTHORIZED
  - Token inválido → 401 UNAUTHORIZED
  - Token válido de rol USER → 403 FORBIDDEN (requiere admin/manager)
  - Token válido de rol ADMIN → llega al endpoint (no 401/403)
"""

import os

import pytest
from fastapi.testclient import TestClient

# Forzar variables de entorno antes de importar la app
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-for-agent-auth-tests")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ENABLE_DOCS", "true")
os.environ.setdefault("TINYDB_STORAGE", "memory")


@pytest.fixture(scope="module")
def client():
    """Crea un TestClient con la app real de FastAPI."""
    from services.api.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def seed_users():
    """Crea usuarios 'user' y 'admin' en TinyDB una vez por módulo.

    Devuelve un dict con {user_id, admin_id} para crear tokens.
    Importa Role desde el módulo ya cargado (sys.modules) para evitar
    conflictos de SQLModel al re-importar services.api.models.
    """
    import sys
    from services.api.security import hash_password
    from services.api import user_service

    # Role ya está cargado por services.api.main como módulo "models"
    Role = sys.modules["models"].Role

    u = user_service.create_user(
        email="agent-user@test.com",
        hashed_password=hash_password("pass123"),
        role=Role.USER,
    )
    a = user_service.create_user(
        email="agent-admin@test.com",
        hashed_password=hash_password("pass456"),
        role=Role.ADMIN,
    )
    yield {"user_id": u.id, "admin_id": a.id}
    user_service.delete_user(u.id)
    user_service.delete_user(a.id)


@pytest.fixture(scope="module")
def user_token(seed_users):
    """Token JWT para el usuario con rol 'user'."""
    from services.api.security import create_access_token
    return create_access_token(subject=str(seed_users["user_id"]))


@pytest.fixture(scope="module")
def admin_token(seed_users):
    """Token JWT para el usuario con rol 'admin'."""
    from services.api.security import create_access_token
    return create_access_token(subject=str(seed_users["admin_id"]))


def test_agent_query_requires_auth(client):
    """Verifica que POST /agent/query rechaza peticiones sin token (401)."""
    response = client.post("/agent/query", json={"question": "test"})
    assert response.status_code == 401, (
        f"Se esperaba 401, se obtuvo {response.status_code}: {response.text[:200]}"
    )


def test_agent_traces_requires_auth(client):
    """Verifica que GET /agent/traces rechaza peticiones sin token (401)."""
    response = client.get("/agent/traces")
    assert response.status_code == 401, (
        f"Se esperaba 401, se obtuvo {response.status_code}"
    )


def test_agent_trace_by_id_requires_auth(client):
    """Verifica que GET /agent/trace/{run_id} rechaza peticiones sin token (401)."""
    response = client.get("/agent/trace/test-run-id")
    assert response.status_code == 401, (
        f"Se esperaba 401, se obtuvo {response.status_code}"
    )


def test_agent_query_with_invalid_token_returns_401(client):
    """Verifica que un token inválido también es rechazado."""
    response = client.post(
        "/agent/query",
        json={"question": "test"},
        headers={"Authorization": "Bearer invalid-token-that-is-not-a-jwt"},
    )
    assert response.status_code == 401, (
        f"Se esperaba 401, se obtuvo {response.status_code}"
    )


def test_agent_query_with_user_role_returns_403(client, user_token):
    """Verifica que rol 'user' NO puede acceder (require_role exige admin/manager)."""
    response = client.post(
        "/agent/query",
        json={"question": "test"},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert response.status_code == 403, (
        f"Se esperaba 403 FORBIDDEN para rol user, se obtuvo {response.status_code}: {response.text[:200]}"
    )


def test_agent_traces_with_user_role_returns_403(client, user_token):
    """Verifica que rol 'user' NO puede listar trazas (403)."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert response.status_code == 403, (
        f"Se esperaba 403, se obtuvo {response.status_code}"
    )


def test_agent_query_with_admin_role_reaches_endpoint(client, admin_token):
    """Verifica que rol 'admin' pasa el control de acceso (no 401/403).

    Nota: El endpoint puede fallar con 404/422/503 si no hay datos
    reales (Qdrant, etc.), pero NO debe devolver 401/403.
    """
    response = client.post(
        "/agent/query",
        json={"question": "test"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code not in (401, 403), (
        f"Admin no debería recibir 401/403, se obtuvo {response.status_code}: {response.text[:200]}"
    )


def test_agent_trace_with_admin_role_reaches_endpoint(client, admin_token):
    """Verifica que admin puede acceder a GET /agent/trace/{run_id} (no 401/403).

    El endpoint puede devolver 404 si el run_id no existe.
    """
    response = client.get(
        "/agent/trace/nonexistent-run-id",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code not in (401, 403), (
        f"Admin no debería recibir 401/403, se obtuvo {response.status_code}"
    )
    # Esperable: 404 (run_id no existe) — eso significa que pasó auth
    assert response.status_code == 404, (
        f"Se esperaba 404 (no existe), se obtuvo {response.status_code}"
    )