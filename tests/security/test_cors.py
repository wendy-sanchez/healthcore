"""Test: CORS está correctamente restringido (A05).

Usa TestClient de FastAPI para verificar que solo orígenes conocidos
reciben el header Access-Control-Allow-Origin.
"""

import os

import pytest
from fastapi.testclient import TestClient

# Forzar variables de entorno antes de importar la app
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-for-testing-cors")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ENABLE_DOCS", "true")


@pytest.fixture(scope="module")
def client():
    """Crea un TestClient con la app real de FastAPI."""
    from services.api.main import app
    with TestClient(app) as c:
        yield c


def test_cors_rejects_random_origin(client):
    """Verifica que un origen no autorizado NO recibe access-control-allow-origin."""
    response = client.get(
        "/",
        headers={"Origin": "https://evil-site.com"},
    )
    assert "access-control-allow-origin" not in response.headers, (
        f"Origen no autorizado recibió CORS: {response.headers.get('access-control-allow-origin')}"
    )


def test_cors_allows_known_origin(client):
    """Verifica que un origen autorizado SÍ recibe access-control-allow-origin."""
    response = client.get(
        "/",
        headers={"Origin": "http://localhost:3000"},
    )
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000", (
        f"Esperado http://localhost:3000, obtenido {response.headers.get('access-control-allow-origin')}"
    )


def test_cors_allows_known_production_origin(client):
    """Verifica que el origen de producción está en la whitelist."""
    response = client.get(
        "/",
        headers={"Origin": "https://healthcore.app"},
    )
    assert response.headers.get("access-control-allow-origin") == "https://healthcore.app", (
        f"Esperado https://healthcore.app, obtenido {response.headers.get('access-control-allow-origin')}"
    )


def test_cors_preflight_rejects_random_origin(client):
    """Verifica que una solicitud OPTIONS de origen no autorizado no recibe CORS."""
    response = client.options(
        "/",
        headers={
            "Origin": "https://evil-site.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in response.headers, (
        f"OPTIONS de origen no autorizado recibió CORS: {response.headers.get('access-control-allow-origin')}"
    )