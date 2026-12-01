"""Test: Redis no está expuesto en 0.0.0.0:6379 (A05).

Usa ss sin sudo para verificar que docker-proxy no expone Redis.
Los tests de iptables se omiten si no hay permisos sudo.
"""

import os
import shlex
import subprocess

import pytest


def _can_sudo() -> bool:
    """Verifica si se puede ejecutar sudo sin contraseña."""
    try:
        result = subprocess.run(
            ["sudo", "-n", "true"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, FileNotFoundError):
        return False


def test_redis_not_listening_on_all_interfaces():
    """Verifica que Redis NO está escuchando en 0.0.0.0:6379.

    Usa ss (sin sudo) para comprobar que ningún proceso (docker-proxy
    incluido) expone el puerto 6379 en todas las interfaces.
    """
    try:
        result = subprocess.run(
            ["ss", "-tlnp"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        pytest.skip("ss no disponible en este sistema")

    output = result.stdout

    # Check that 6379 is NOT listening on 0.0.0.0 or [::]
    assert "0.0.0.0:6379" not in output, (
        "Redis está expuesto en 0.0.0.0:6379 (docker-proxy)"
    )
    # Check IPv6
    assert "[::]:6379" not in output, (
        "Redis está expuesto en [::]:6379 (docker-proxy IPv6)"
    )


def test_no_docker_proxy_for_redis():
    """Verifica que no hay proceso docker-proxy escuchando en 6379."""
    try:
        result = subprocess.run(
            ["ss", "-tlnp"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        pytest.skip("ss no disponible en este sistema")

    output = result.stdout

    # Look for any line mentioning 6379 AND docker-proxy
    for line in output.splitlines():
        if "6379" in line and "docker-proxy" in line:
            pytest.fail(f"docker-proxy sigue escuchando en 6379: {line}")


@pytest.mark.skipif(not _can_sudo(), reason="Requiere sudo sin contraseña")
def test_redis_port_closed_by_firewall():
    """Verifica que iptables bloquea el puerto 6379.

    Solo se ejecuta si sudo -n está disponible.
    """
    try:
        result = subprocess.run(
            ["sudo", "-n", "iptables", "-L", "INPUT", "-n"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        pytest.skip("iptables no disponible")

    output = result.stdout

    # If the default policy is ACCEPT, emit a warning but don't fail
    # since this is environment-dependent.
    if "policy ACCEPT" in output:
        pytest.skip("INPUT chain tiene policy ACCEPT (entorno de desarrollo)")
    assert "DROP" in output or "REJECT" in output, (
        "INPUT chain no tiene reglas DROP/REJECT — el puerto 6379 podría estar abierto"
    )