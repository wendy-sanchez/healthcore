"""Test: Configuración de Redis en docker-compose (A05).

Verifica que docker-compose.yml tiene configurado:
  - requirepass condicional basado en REDIS_PASSWORD
  - REDIS_PASSWORD propagado a servicios que conectan a Redis
"""

import os
from pathlib import Path

# Resolve repository root dynamically from this file's location
# tests/security/test_redis_config.py -> tests/ -> repo root
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DOCKER_COMPOSE_PATH = str(_REPO_ROOT / "docker-compose.yml")


def test_redis_requirepass_configured():
    """Verifica que docker-compose.yml configura --requirepass condicional en Redis."""
    assert os.path.exists(DOCKER_COMPOSE_PATH), f"{DOCKER_COMPOSE_PATH} no existe"

    with open(DOCKER_COMPOSE_PATH, "r") as f:
        content = f.read()

    # Verificar que el comando de Redis incluye requirepass condicional
    assert "REDIS_PASSWORD" in content, (
        "REDIS_PASSWORD no está referenciado en docker-compose.yml"
    )
    assert "--requirepass" in content, (
        "--requirepass no está configurado en el comando de Redis"
    )


def test_redis_password_propagated_to_services():
    """Verifica que REDIS_PASSWORD se pasa como variable de entorno a los servicios.

    Servicios que deben recibirla: backend, incidents-backend, celery-worker, flower.
    """
    assert os.path.exists(DOCKER_COMPOSE_PATH)

    with open(DOCKER_COMPOSE_PATH, "r") as f:
        content = f.read()

    # Contar ocurrencias de REDIS_PASSWORD en la definición de environment
    # (5 servicios: backend, incidents, flower, celery-worker, redis)
    count = content.count("REDIS_PASSWORD:")
    assert count >= 5, (
        f"REDIS_PASSWORD solo aparece {count} veces en environment de servicios "
        f"(esperado al menos 5: backend, incidents, flower, celery-worker, redis)"
    )


def test_redis_no_host_ports_exposed():
    """Verifica que Redis no expone puertos al host (ports: !reset [])."""
    assert os.path.exists(DOCKER_COMPOSE_PATH)

    with open(DOCKER_COMPOSE_PATH, "r") as f:
        content = f.read()

    # Encontrar la sección del servicio Redis
    redis_marker = content.find("\n  redis:")
    assert redis_marker != -1, "No se encontró el servicio 'redis:'"

    # Buscar desde redis: hasta el siguiente servicio (## o línea vacía + espacio)
    rest = content[redis_marker + 1:]

    # El siguiente bloque comienza después de 'restart:', así que buscamos
    # el siguiente servicio (##)o "volumes:" global
    end_markers = ["\n  # ──", "\nvolumes:"]
    end_pos = len(rest)
    for m in end_markers:
        pos = rest.find(m)
        if pos != -1 and pos < end_pos:
            end_pos = pos

    redis_section = rest[:end_pos]

    assert "ports: !reset []" in redis_section, (
        f"Redis no usa 'ports: !reset []'. Sección encontrada:\n{redis_section[:500]}"
    )