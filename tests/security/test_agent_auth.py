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


# ── Fixtures for trace authorization tests ───────────────────────────


@pytest.fixture(scope="module")
def seed_manager():
    """Crea un usuario con rol manager."""
    import sys
    from services.api.security import hash_password
    from services.api import user_service

    Role = sys.modules["models"].Role

    m = user_service.create_user(
        email="agent-manager@test.com",
        hashed_password=hash_password("pass789"),
        role=Role.MANAGER,
    )
    yield m
    user_service.delete_user(m.id)


@pytest.fixture(scope="module")
def seed_other_manager():
    """Crea un segundo usuario manager (traces de este no deben ser accesibles por seed_manager)."""
    import sys
    from services.api.security import hash_password
    from services.api import user_service

    Role = sys.modules["models"].Role

    om = user_service.create_user(
        email="agent-other-manager@test.com",
        hashed_password=hash_password("pass000"),
        role=Role.MANAGER,
    )
    yield om
    user_service.delete_user(om.id)


@pytest.fixture(scope="module")
def manager_token(seed_manager):
    """Token JWT para el manager."""
    from services.api.security import create_access_token
    return create_access_token(subject=str(seed_manager.id))


@pytest.fixture(scope="module")
def other_manager_token(seed_other_manager):
    """Token JWT para el segundo manager."""
    from services.api.security import create_access_token
    return create_access_token(subject=str(seed_other_manager.id))


@pytest.fixture(scope="module")
def synthetic_traces(seed_manager, seed_other_manager, seed_users):
    """Crea archivos de traza sintéticos en disco para pruebas de autorización.

    Crea tres trazas:
      - run_a: pertenece a seed_manager (manager)
      - run_b: pertenece a seed_other_manager (otro manager)
      - run_c: pertenece a seed_users["admin_id"] (admin)

    Estas trazas contienen solo metadatos seguros (sin contenido sensible).
    """
    import json
    from pathlib import Path
    from services.agent.graph import _TRACE_DIR as TRACE_DIR

    traces_data = {
        "run-a": {
            "run_id": "run-a",
            "user_id": seed_manager.id,
            "execution_status": "ok",
            "routing_log": ["input_guardrail: domain", "retrieve: ok", "output_guardrail: ok"],
            "events": [
                {"node": "receive_question", "status": "ok", "timestamp": "2025-01-01T00:00:00"},
                {"node": "retrieve_context", "status": "ok", "timestamp": "2025-01-01T00:00:01"},
            ],
            "num_chunks_retrieved": 2,
            "final_answer_length": 150,
            "timestamp": "2025-01-01T00:00:02",
        },
        "run-b": {
            "run_id": "run-b",
            "user_id": seed_other_manager.id,
            "execution_status": "ok",
            "routing_log": ["input_guardrail: domain", "retrieve: ok"],
            "events": [{"node": "receive_question", "status": "ok", "timestamp": "2025-01-02T00:00:00"}],
            "num_chunks_retrieved": 1,
            "final_answer_length": 80,
            "timestamp": "2025-01-02T00:00:01",
        },
        "run-c": {
            "run_id": "run-c",
            "user_id": seed_users["admin_id"],
            "execution_status": "error",
            "routing_log": ["input_guardrail: domain", "retrieve: error"],
            "events": [{"node": "receive_question", "status": "ok", "timestamp": "2025-01-03T00:00:00"}],
            "num_chunks_retrieved": 0,
            "final_answer_length": 0,
            "timestamp": "2025-01-03T00:00:01",
        },
        "run-legacy": {
            "run_id": "run-legacy",
            "execution_status": "ok",
            "routing_log": ["input_guardrail: domain"],
            "events": [{"node": "receive_question", "status": "ok", "timestamp": "2025-01-04T00:00:00"}],
            "num_chunks_retrieved": 0,
            "final_answer_length": 30,
            "timestamp": "2025-01-04T00:00:01",
        },
    }

    created = []
    for run_id, data in traces_data.items():
        trace_path = TRACE_DIR / f"{run_id}.json"
        trace_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        created.append(trace_path)

    yield traces_data

    # Cleanup synthetic traces
    for tp in created:
        if tp.exists():
            tp.unlink()


# ── Trace authorization tests ────────────────────────────────────────


def test_manager_can_access_own_trace(client, manager_token, synthetic_traces):
    """Manager puede acceder a sus propias trazas (no 404)."""
    response = client.get(
        "/agent/trace/run-a",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 200, (
        f"Manager debería ver su propia traza. Status: {response.status_code}: {response.text[:200]}"
    )
    body = response.json()
    assert body["run_id"] == "run-a"
    assert body["execution_status"] == "ok"


def test_manager_cannot_access_other_trace(client, manager_token, synthetic_traces):
    """Manager NO puede acceder a traza de otro manager (devuelve 404, no 403)."""
    response = client.get(
        "/agent/trace/run-b",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 404, (
        f"Manager debería recibir 404 al acceder a traza ajena. Status: {response.status_code}: {response.text[:200]}"
    )


def test_manager_cannot_enumerate_admin_trace(client, manager_token, synthetic_traces):
    """Manager NO puede acceder a traza de admin (devuelve 404)."""
    response = client.get(
        "/agent/trace/run-c",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 404, (
        f"Manager debería recibir 404 al acceder a traza de admin. Status: {response.status_code}"
    )


def test_admin_can_access_any_trace(client, admin_token, synthetic_traces):
    """Admin puede acceder a cualquier traza (manager y admin)."""
    for run_id in ("run-a", "run-b", "run-c"):
        response = client.get(
            f"/agent/trace/{run_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert response.status_code == 200, (
            f"Admin debería ver traza '{run_id}'. Status: {response.status_code}"
        )


def test_manager_trace_listing_only_own(client, manager_token, synthetic_traces):
    """Manager solo ve sus propias trazas en el listado."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 200
    body = response.json()
    run_ids = [t["run_id"] for t in body["traces"]]
    assert "run-a" in run_ids, "Manager debería ver su propia traza en el listado"
    assert "run-b" not in run_ids, (
        f"Manager NO debería ver traza de otro manager en el listado. Run_ids: {run_ids}"
    )
    assert "run-c" not in run_ids, (
        f"Manager NO debería ver traza de admin en el listado. Run_ids: {run_ids}"
    )


def test_admin_trace_listing_shows_all(client, admin_token, synthetic_traces):
    """Admin ve todas las trazas en el listado."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    body = response.json()
    run_ids = [t["run_id"] for t in body["traces"]]
    for expected in ("run-a", "run-b", "run-c"):
        assert expected in run_ids, (
            f"Admin debería ver traza '{expected}' en el listado. Run_ids: {run_ids}"
        )


def test_other_manager_cannot_access_manager_trace(client, other_manager_token, synthetic_traces):
    """Un manager NO puede acceder a traza de otro manager distinto (404)."""
    response = client.get(
        "/agent/trace/run-a",
        headers={"Authorization": f"Bearer {other_manager_token}"},
    )
    assert response.status_code == 404, (
        f"Manager no debería ver traza de otro manager. Status: {response.status_code}"
    )


def test_manager_cannot_access_legacy_trace(client, manager_token, synthetic_traces):
    """Manager NO puede acceder a traza legacy sin user_id (404 — falta ownership)."""
    response = client.get(
        "/agent/trace/run-legacy",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 404, (
        f"Manager debería recibir 404 en traza legacy. Status: {response.status_code}"
    )


def test_admin_can_access_legacy_trace(client, admin_token, synthetic_traces):
    """Admin SÍ puede acceder a traza legacy sin user_id (200)."""
    response = client.get(
        "/agent/trace/run-legacy",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200, (
        f"Admin debería ver traza legacy. Status: {response.status_code}: {response.text[:200]}"
    )


def test_legacy_trace_hidden_in_manager_listing(client, manager_token, synthetic_traces):
    """Traza legacy sin user_id NO aparece en el listado del manager."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {manager_token}"},
    )
    assert response.status_code == 200
    run_ids = [t["run_id"] for t in response.json()["traces"]]
    assert "run-legacy" not in run_ids, (
        f"Manager NO debería ver traza legacy en listado. Run_ids: {run_ids}"
    )


def test_admin_sees_legacy_trace_in_listing(client, admin_token, synthetic_traces):
    """Admin SÍ ve la traza legacy en el listado."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    run_ids = [t["run_id"] for t in response.json()["traces"]]
    assert "run-legacy" in run_ids, (
        f"Admin debería ver traza legacy en listado. Run_ids: {run_ids}"
    )


def test_traces_list_item_has_no_user_id(client, admin_token, synthetic_traces):
    """Verifica que el modelo TracesListItem NO expone user_id en la API pública."""
    response = client.get(
        "/agent/traces",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    for item in response.json()["traces"]:
        assert "user_id" not in item, (
            f"TracesListItem no debe exponer user_id. Item: {item}"
        )