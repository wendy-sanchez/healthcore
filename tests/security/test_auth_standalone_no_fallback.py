"""Test: auth_standalone.py no tiene fallback hardcodeado de JWT.

Verifica que los dos módulos auth_standalone (API y Telemetry) fallen
de forma segura si JWT_SECRET_KEY no está definida en el entorno.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _check_import_fails_without_key(module_import_path: str) -> list[str]:
    """Intenta importar el módulo sin JWT_SECRET_KEY y captura el resultado."""
    env = os.environ.copy()
    env.pop("JWT_SECRET_KEY", None)

    check_code = textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, {str(_REPO_ROOT)!r})
        try:
            import {module_import_path}
            print("IMPORT_SUCCEEDED", flush=True)
        except RuntimeError as exc:
            print(f"RUNTIME_ERROR: {{exc}}", flush=True)
            sys.exit(1)
    """)

    result = subprocess.run(
        [sys.executable, "-c", check_code],
        env=env,
        capture_output=True,
        text=True,
    )
    return [result.returncode, result.stdout, result.stderr]


def _check_import_succeeds_with_key(module_import_path: str) -> list[str]:
    """Importa el módulo con JWT_SECRET_KEY definida."""
    env = os.environ.copy()
    env["JWT_SECRET_KEY"] = "test-key-not-for-production-abcdef123456"

    check_code = textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, {str(_REPO_ROOT)!r})
        try:
            import {module_import_path}
            print("IMPORT_SUCCEEDED", flush=True)
        except RuntimeError as exc:
            print(f"RUNTIME_ERROR: {{exc}}", flush=True)
            sys.exit(1)
    """)

    result = subprocess.run(
        [sys.executable, "-c", check_code],
        env=env,
        capture_output=True,
        text=True,
    )
    return [result.returncode, result.stdout, result.stderr]


def _check_import_fails_with_empty_key(module_import_path: str) -> list[str]:
    """Importa el módulo con JWT_SECRET_KEY='' (vacía)."""
    env = os.environ.copy()
    env["JWT_SECRET_KEY"] = ""

    check_code = textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, {str(_REPO_ROOT)!r})
        try:
            import {module_import_path}
            print("IMPORT_SUCCEEDED", flush=True)
        except RuntimeError as exc:
            print(f"RUNTIME_ERROR: {{exc}}", flush=True)
            sys.exit(1)
    """)

    result = subprocess.run(
        [sys.executable, "-c", check_code],
        env=env,
        capture_output=True,
        text=True,
    )
    return [result.returncode, result.stdout, result.stderr]


_API_IMPORT = "services.api.auth_standalone"
_TELEMETRY_IMPORT = "services.telemetry.auth_standalone"


# ── API auth_standalone ──────────────────────────────────────────────


def test_api_auth_standalone_fails_without_key():
    """API auth_standalone: sin JWT_SECRET_KEY debe fallar al arrancar."""
    rc, stdout, stderr = _check_import_fails_without_key(_API_IMPORT)
    assert rc != 0, (
        "El módulo NO debió arrancar sin JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )
    assert "JWT_SECRET_KEY" in stdout or "JWT_SECRET_KEY" in stderr, (
        "El error debe mencionar JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )


def test_api_auth_standalone_succeeds_with_key():
    """API auth_standalone: con JWT_SECRET_KEY válida debe arrancar."""
    rc, stdout, stderr = _check_import_succeeds_with_key(_API_IMPORT)
    assert "IMPORT_SUCCEEDED" in stdout, (
        "El módulo debió importarse correctamente con JWT_SECRET_KEY. "
        f"rc={rc} stdout={stdout[:300]} stderr={stderr[:300]}"
    )


def test_api_auth_standalone_fails_with_empty_key():
    """API auth_standalone: con JWT_SECRET_KEY='' (vacía) debe fallar."""
    rc, stdout, stderr = _check_import_fails_with_empty_key(_API_IMPORT)
    assert rc != 0, (
        "El módulo NO debió arrancar con JWT_SECRET_KEY vacía. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )
    assert "JWT_SECRET_KEY" in stdout or "JWT_SECRET_KEY" in stderr, (
        "El error debe mencionar JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )


# ── Telemetry auth_standalone ─────────────────────────────────────────


def test_telemetry_auth_standalone_fails_without_key():
    """Telemetry auth_standalone: sin JWT_SECRET_KEY debe fallar al arrancar."""
    rc, stdout, stderr = _check_import_fails_without_key(_TELEMETRY_IMPORT)
    assert rc != 0, (
        "El módulo NO debió arrancar sin JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )
    assert "JWT_SECRET_KEY" in stdout or "JWT_SECRET_KEY" in stderr, (
        "El error debe mencionar JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )


def test_telemetry_auth_standalone_succeeds_with_key():
    """Telemetry auth_standalone: con JWT_SECRET_KEY válida debe arrancar."""
    rc, stdout, stderr = _check_import_succeeds_with_key(_TELEMETRY_IMPORT)
    assert "IMPORT_SUCCEEDED" in stdout, (
        "El módulo debió importarse correctamente con JWT_SECRET_KEY. "
        f"rc={rc} stdout={stdout[:300]} stderr={stderr[:300]}"
    )


def test_telemetry_auth_standalone_fails_with_empty_key():
    """Telemetry auth_standalone: con JWT_SECRET_KEY='' (vacía) debe fallar."""
    rc, stdout, stderr = _check_import_fails_with_empty_key(_TELEMETRY_IMPORT)
    assert rc != 0, (
        "El módulo NO debió arrancar con JWT_SECRET_KEY vacía. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )
    assert "JWT_SECRET_KEY" in stdout or "JWT_SECRET_KEY" in stderr, (
        "El error debe mencionar JWT_SECRET_KEY. "
        f"stdout={stdout[:200]}, stderr={stderr[:200]}"
    )


# ── Verificación de que ningún fallback inseguro permanece en el código ──


@pytest.mark.parametrize("path,label", [
    (str(_REPO_ROOT / "services/api/auth_standalone.py"), "api/auth_standalone.py"),
    (str(_REPO_ROOT / "services/telemetry/auth_standalone.py"), "telemetry/auth_standalone.py"),
])
def test_no_hardcoded_fallback_remaining(path, label):
    """Verifica que no queden fallbacks hardcodeados en auth_standalone."""
    with open(path) as f:
        content = f.read()

    forbidden_patterns = [
        "change-me-generate-a-random-secret",
        "dev-secret-not-for-production",
    ]
    for pattern in forbidden_patterns:
        assert pattern not in content, (
            f"Patrón inseguro encontrado en {label}: '{pattern}'"
        )
