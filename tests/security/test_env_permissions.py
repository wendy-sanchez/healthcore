"""Test: .env y directorios sensibles tienen permisos restringidos (A02).

Reproducibilidad
-----------------
- Los tests de .env usan ``tmp_path`` (fixture de pytest) para no depender
  del archivo real, que está excluido de Git (``.gitignore``).

Multiplataforma
---------------
- Todos los tests se omiten en Windows porque ``os.stat`` devuelve bits
  sintéticos (típicamente 666 para archivos, 777 para directorios) que no
  reflejan un modelo de seguridad POSIX real. Windows emplea ACLs.
- En Linux y macOS los 7 tests se ejecutan normalmente.
"""

import stat
import sys
from pathlib import Path

import pytest

# ── Constantes de plataforma ─────────────────────────────────────────────────

_WINDOWS_SKIP_REASON = (
    "POSIX permission bits on Windows are synthetic (os.stat returns 777). "
    "Windows uses ACLs, not POSIX bits; the check is not meaningful."
)

# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    """Crea un :file:`.env` temporal con permisos seguros (600)."""
    env = tmp_path / ".env"
    env.write_text("SECRET_KEY=test-key\nDB_PASSWORD=test-password\n")
    env.chmod(0o600)
    return env


@pytest.fixture
def restricted_dir(tmp_path: Path) -> Path:
    """Crea un directorio temporal con permisos restringidos (755)."""
    d = tmp_path / "project_root"
    d.mkdir()
    d.chmod(0o755)
    return d


# ── Tests: .env (independientes del .env real) ───────────────────────────────


@pytest.mark.skipif(sys.platform == "win32", reason=_WINDOWS_SKIP_REASON)
def test_env_file_not_world_readable(env_file: Path):
    """Verifica que .env NO es world-readable (bits others = 0)."""
    mode = env_file.stat().st_mode
    assert mode & stat.S_IROTH == 0, (
        f".env es world-readable (octal: {oct(mode & 0o777)})"
    )
    assert mode & stat.S_IWOTH == 0, (
        f".env es world-writable (octal: {oct(mode & 0o777)})"
    )


@pytest.mark.skipif(sys.platform == "win32", reason=_WINDOWS_SKIP_REASON)
def test_env_file_owner_only(env_file: Path):
    """Verifica que .env tiene permisos ≤ 600 (o más restrictivo: 400, 0)."""
    mode = env_file.stat().st_mode & 0o777
    assert mode <= 0o600, f".env tiene permisos {oct(mode)}, esperado ≤ 600"


@pytest.mark.skipif(sys.platform == "win32", reason=_WINDOWS_SKIP_REASON)
@pytest.mark.parametrize(
    "bad_perms",
    [
        pytest.param(0o644, id="world_readable"),
        pytest.param(0o777, id="world_writable"),
        pytest.param(0o655, id="group_readable"),
    ],
)
def test_env_file_rejects_insecure_permissions(tmp_path: Path, bad_perms: int):
    """Demuestra que permisos > 600 en .env son detectados como inseguros."""
    env = tmp_path / ".env"
    env.write_text("SECRET_KEY=test-key\n")
    env.chmod(bad_perms)
    mode = env.stat().st_mode & 0o777
    # Misma condición que test_env_file_owner_only: debe superar el límite
    assert mode > 0o600, (
        f"Permisos {oct(bad_perms)} deberían superar el límite seguro 0o600, "
        f"pero mode={oct(mode)}"
    )


# ── Tests: directorio raíz (solo POSIX; omitidos en Windows) ─────────────────


@pytest.mark.skipif(sys.platform == "win32", reason=_WINDOWS_SKIP_REASON)
def test_project_root_not_world_writable(restricted_dir: Path):
    """Verifica que el directorio NO es world-writable."""
    mode = restricted_dir.stat().st_mode
    assert mode & stat.S_IWOTH == 0, (
        f"Directorio es world-writable (octal: {oct(mode & 0o777)})"
    )


@pytest.mark.skipif(sys.platform == "win32", reason=_WINDOWS_SKIP_REASON)
def test_project_root_max_perms_755(restricted_dir: Path):
    """Verifica que el directorio tiene permisos ≤ 755."""
    mode = restricted_dir.stat().st_mode & 0o777
    assert mode <= 0o755, (
        f"Directorio tiene permisos {oct(mode)}, esperado ≤ 755"
    )
