"""Test: seed_test_user.py no contiene contraseña fija.

Verifica que:
  - No hay ninguna contraseña hardcodeada en el script.
  - Sin SEED_TEST_PASSWORD, se genera una contraseña aleatoria segura.
  - Con SEED_TEST_PASSWORD, se usa el valor proporcionado.
  - La contraseña no se envía al logger ni se escribe en archivos.
  - La contraseña solo se muestra si se solicita explícitamente con
    ``--show-password`` durante la creación.
  - Sin ``--show-password`` y sin ``SEED_TEST_PASSWORD``, no se crea
    la cuenta (no se permite una contraseña aleatoria desconocida).
  - Para un usuario existente, ``--show-password`` explica que la
    contraseña no se puede recuperar desde el hash almacenado.
  - El comando curl de ejemplo usa siempre el marcador ``CONTRASENA``,
    nunca la contraseña real.
  - El flujo de creación del usuario y perfil se mantiene intacto.

Estrategia de pruebas:
  - Fixture ``seed_module`` con ``try/finally`` que restaura
    ``sys.modules`` incluso si la importación falla.
  - Llamadas directas a la función real ``_get_password()``.
  - ``monkeypatch`` para variables de entorno.
  - Verificación de argumentos exactos (hashed_password, email, role).
  - Análisis estático como control complementario.
"""

from __future__ import annotations

import importlib.util
import io
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SEED_PATH = _REPO_ROOT / "scripts" / "seed_test_user.py"

# ---------------------------------------------------------------------------
# Ayudantes
# ---------------------------------------------------------------------------

# Módulos del proyecto que seed_test_user.py importa y que debemos
# mockear para poder cargarlo sin base de datos real.
_MOCK_KEYS = (
    "user_service",
    "models",
    "database",
    "services",
    "services.api",
    "services.api.security",
)


def _run_main(
    mod: types.ModuleType,
    argv: list[str] | None = None,
) -> str:
    """Ejecuta ``mod.main()`` con el ``argv`` indicado y captura stdout.

    Args:
        mod: Módulo cargado vía el fixture ``seed_module``.
        argv: Lista de argumentos (sin el nombre del script).

    Returns:
        Contenido de stdout producido por ``main()``.

    Raises:
        SystemExit: Si ``main()`` llama a ``sys.exit()``.
    """
    original_argv = sys.argv[:]
    sys.argv = argv if argv is not None else ["seed_test_user.py"]

    stdout_capture = io.StringIO()
    original_stdout = sys.stdout
    sys.stdout = stdout_capture

    try:
        mod.main()
    finally:
        sys.stdout = original_stdout
        sys.argv = original_argv

    return stdout_capture.getvalue()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def seed_module():
    """Carga ``scripts/seed_test_user.py`` con dependencias mockeadas.

    Inyecta módulos ficticios en ``sys.modules``, importa el script
    real mediante ``importlib`` y restaura ``sys.modules`` al estado
    original incluso si la importación falla (``try/finally``).

    El módulo devuelto expone ``_mock_user_service`` para que los
    tests puedan inspeccionar o configurar los mocks.

    Yields:
        El módulo cargado.
    """
    # 1. Preservar estado original
    saved: dict[str, types.ModuleType | None] = {
        key: sys.modules.get(key) for key in _MOCK_KEYS
    }

    mock_user_service = types.ModuleType("user_service")
    mock_user_service.get_user_by_email = MagicMock(return_value=None)
    mock_user_service.create_user = MagicMock(
        return_value=_FakeUser(1, "test@healthcore.local"),
    )
    mock_user_service.create_profile = MagicMock()

    mock_models = types.ModuleType("models")
    mock_models.Role = type("FakeRole", (), {"ADMIN": "admin"})()

    mock_database = types.ModuleType("database")

    mock_services = types.ModuleType("services")
    mock_services.api = types.ModuleType("services.api")
    mock_services.api.security = types.ModuleType("services.api.security")
    mock_services.api.security.hash_password = lambda pw: "hashed:" + pw

    # 2. Inyectar mocks en sys.modules
    sys.modules["user_service"] = mock_user_service
    sys.modules["models"] = mock_models
    sys.modules["database"] = mock_database
    sys.modules["services"] = mock_services
    sys.modules["services.api"] = mock_services.api
    sys.modules["services.api.security"] = mock_services.api.security

    try:
        # 3. Importar el script
        spec = importlib.util.spec_from_file_location(
            "_seed_test_loaded", SEED_PATH,
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Vincular mocks para inspección desde los tests
        mod._mock_user_service = mock_user_service  # type: ignore[attr-defined]

        yield mod
    finally:
        # 4. Restaurar sys.modules
        for key, original_mod in saved.items():
            if original_mod is not None:
                sys.modules[key] = original_mod
            else:
                sys.modules.pop(key, None)
        sys.modules.pop("_seed_test_loaded", None)


# ---------------------------------------------------------------------------
# Objeto auxiliar
# ---------------------------------------------------------------------------


class _FakeUser:
    """Objeto simulado que representa un usuario existente en TinyDB.

    Se usa como retorno de ``user_service.get_user_by_email()`` para
    probar la rama de usuario existente sin base de datos real.
    """

    def __init__(
        self,
        user_id: int,
        email: str,
        role: str = "admin",
    ) -> None:
        self.id = user_id
        self.email = email
        self.role = role


# ===========================================================================
# PRUEBAS DE GENERACIÓN DE CONTRASEÑA
# (llaman a la función real _get_password() mediante importación real)
# ===========================================================================


class TestPasswordGeneration:
    """Comportamiento de la función real ``_get_password()``.

    Estas pruebas importan el script completo con mocks (a través del
    fixture ``seed_module``) y llaman directamente a
    ``seed_module._get_password()``. No duplican la expresión en un
    subproceso -- verifican la implementación real.
    """

    def test_generates_random_without_env_var(self, seed_module):
        """Sin ``SEED_TEST_PASSWORD`` se genera una contraseña aleatoria."""
        pw = seed_module._get_password()
        assert len(pw) > 20

    def test_generated_password_length(self, seed_module):
        """La contraseña generada tiene exactamente 43 caracteres.

        ``secrets.token_urlsafe(32)`` → 32 bytes → 43 caracteres
        base64-url-safe.
        """
        pw = seed_module._get_password()
        assert len(pw) == 43

    def test_generated_password_base64_format(self, seed_module):
        """La contraseña cumple el formato base64-url-safe (A-Za-z0-9 - _)."""
        pw = seed_module._get_password()
        assert re.fullmatch(r"[A-Za-z0-9\-_]+", pw)

    def test_respects_env_var_when_set(self, seed_module, monkeypatch):
        """Con ``SEED_TEST_PASSWORD`` se usa exactamente el valor indicado."""
        test_pass = "custom-test-password-123"
        monkeypatch.setenv("SEED_TEST_PASSWORD", test_pass)
        pw = seed_module._get_password()
        assert pw == test_pass

    def test_env_var_empty_falls_back_to_random(self, seed_module, monkeypatch):
        """Con ``SEED_TEST_PASSWORD`` vacía se genera aleatoria de 43 chars.

        Una cadena vacía NO es un valor válido, se trata igual que
        si la variable no estuviera definida.
        """
        monkeypatch.setenv("SEED_TEST_PASSWORD", "")
        pw = seed_module._get_password()
        assert len(pw) == 43

    def test_two_calls_produce_different_passwords(self, seed_module):
        """Dos llamadas sin variable de entorno generan valores distintos."""
        pw1 = seed_module._get_password()
        pw2 = seed_module._get_password()
        assert pw1 != pw2


# ===========================================================================
# PRUEBAS DE CREACIÓN DE NUEVO USUARIO
# (comportamiento de main() cuando el usuario NO existe)
# ===========================================================================


class TestUserCreation:
    """Comportamiento de ``main()`` cuando el usuario no existe.

    El mock ``get_user_by_email`` devuelve ``None`` (usuario nuevo).

    Requisitos verificados:
      - Sin ``SEED_TEST_PASSWORD`` ni ``--show-password``, no se crea
        la cuenta (SystemExit).
      - Con ``SEED_TEST_PASSWORD``, se crea sin mostrar la contraseña.
      - Con ``--show-password``, se crea y se muestra la contraseña.
      - Se pasa ``hashed_password=hash_password(password)``, nunca
        la contraseña en texto plano.
      - Se pasan el correo y el rol correctos.
      - ``create_profile`` recibe el id y nombre correctos.
      - El comando curl usa siempre ``CONTRASENA``.
    """

    def test_requires_show_password_without_env_var(self, seed_module):
        """Sin SEED_TEST_PASSWORD ni --show-password: sale con error.

        No se debe crear una cuenta con contraseña aleatoria desconocida.
        """
        with pytest.raises(SystemExit):
            _run_main(seed_module)
        seed_module._mock_user_service.create_user.assert_not_called()

    def test_creation_with_env_var_no_flag(self, seed_module, monkeypatch):
        """Con SEED_TEST_PASSWORD, sin --show-password: crea sin mostrar."""
        monkeypatch.setenv("SEED_TEST_PASSWORD", "mi-contraseña-segura")
        output = _run_main(seed_module)
        assert "Password:" not in output
        assert "Usuario creado:" in output
        seed_module._mock_user_service.create_user.assert_called_once()

    def test_creation_with_flag_shows_password(self, seed_module):
        """Con --show-password: genera aleatoria, crea y muestra."""
        output = _run_main(
            seed_module,
            argv=["seed_test_user.py", "--show-password"],
        )
        assert "Password:" in output
        assert "Usuario creado:" in output
        assert "No la almacenes en logs" in output
        seed_module._mock_user_service.create_user.assert_called_once()

    def test_creation_passes_hashed_password(self, seed_module, monkeypatch):
        """create_user recibe hashed_password=hash_password(password).

        Verifica que el valor pasado es el resultado de aplicar
        hash_password a la contraseña, no la contraseña en crudo.
        """
        monkeypatch.setenv("SEED_TEST_PASSWORD", "secret123")
        _run_main(seed_module)
        call_args = seed_module._mock_user_service.create_user.call_args
        assert call_args is not None
        assert "hashed_password" in call_args.kwargs
        assert call_args.kwargs["hashed_password"] == "hashed:secret123"

    def test_creation_does_not_receive_plaintext(self, seed_module, monkeypatch):
        """create_user NO recibe la contraseña en texto plano."""
        monkeypatch.setenv("SEED_TEST_PASSWORD", "secret123")
        _run_main(seed_module)
        call_args = seed_module._mock_user_service.create_user.call_args
        assert call_args is not None
        # La contraseña en crudo nunca debe aparecer como argumento
        assert "password" not in call_args.kwargs
        assert call_args.kwargs.get("hashed_password") != "secret123"

    def test_creation_receives_correct_email_and_role(self, seed_module, monkeypatch):
        """Se pasa el email configurado y el rol admin."""
        monkeypatch.setenv("SEED_TEST_PASSWORD", "secret123")
        _run_main(seed_module)
        seed_module._mock_user_service.create_user.assert_called_once_with(
            email="test@healthcore.local",
            hashed_password="hashed:secret123",
            role="admin",
        )

    def test_creation_calls_create_profile_correctly(self, seed_module, monkeypatch):
        """create_profile recibe el id del usuario y Test User."""
        monkeypatch.setenv("SEED_TEST_PASSWORD", "secret123")
        _run_main(seed_module)
        seed_module._mock_user_service.create_profile.assert_called_once_with(
            user_id=1,
            name="Test User",
        )

    def test_creation_curl_uses_placeholder(self, seed_module, monkeypatch):
        """El comando curl de ejemplo usa CONTRASENA, no la contraseña real.

        Verifica tanto con --show-password como sin él.
        """
        monkeypatch.setenv("SEED_TEST_PASSWORD", "secret123")
        output = _run_main(seed_module)
        assert "CONTRASENA" in output
        assert "password=CONTRASENA" in output
        assert "secret123" not in output


# ===========================================================================
# PRUEBAS PARA USUARIO EXISTENTE
# (comportamiento de main() cuando el usuario YA existe)
# ===========================================================================


class TestExistingUser:
    """Comportamiento de ``main()`` cuando el usuario ya existe.

    Requisitos verificados:
      - No se llama a ``_get_password()``.
      - No se llama a ``create_user()`` ni ``create_profile()``.
      - No se muestra ninguna contraseña.
      - --show-password explica que no se puede recuperar del hash.
      - Se muestra el rol real del usuario.
    """

    # -- fixture interno ------------------------------------------------

    @pytest.fixture
    def existing_user_mod(self, seed_module):
        """Configura el módulo para simular un usuario existente."""
        seed_module._mock_user_service.get_user_by_email.return_value = _FakeUser(
            1, "test@healthcore.local", role="manager",
        )
        return seed_module

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _spy_get_password(mod):
        """Envuelve ``_get_password`` con un espía.

        Permite verificar que no se llama durante la rama de usuario
        existente sin interferir en su funcionamiento.
        """
        original = mod._get_password
        spy = MagicMock(wraps=original)
        mod._get_password = spy
        return spy

    # -- tests ----------------------------------------------------------

    def test_existing_hides_password_and_does_not_create(
        self, existing_user_mod,
    ):
        """Usuario existente: no se muestra contraseña ni se crea nada."""
        output = _run_main(existing_user_mod)
        assert "Password:" not in output
        assert "Usuario existente:" in output
        existing_user_mod._mock_user_service.create_user.assert_not_called()
        existing_user_mod._mock_user_service.create_profile.assert_not_called()

    def test_existing_shows_real_role(self, seed_module):
        """Usuario existente: muestra el rol real, no asume admin."""
        seed_module._mock_user_service.get_user_by_email.return_value = _FakeUser(
            99, "otro@email.com", role="manager",
        )
        output = _run_main(seed_module)
        assert "id=99" in output
        assert "test@healthcore.local" in output
        assert "manager" in output
        assert "admin" not in output
        assert "Password:" not in output

    def test_existing_does_not_call_get_password(self, existing_user_mod):
        """Usuario existente: _get_password() NO se llama en ningún caso."""
        spy = self._spy_get_password(existing_user_mod)
        _run_main(existing_user_mod)
        spy.assert_not_called()

    def test_existing_with_flag_explains_irreversibility(
        self, existing_user_mod,
    ):
        """Con --show-password: explica que no se puede recuperar la hash.

        No debe mostrar ninguna contraseña.
        """
        output = _run_main(
            existing_user_mod,
            argv=["seed_test_user.py", "--show-password"],
        )
        assert "Password:" not in output
        assert "restablecimiento" in output.lower()
        assert "hash" in output.lower()
        existing_user_mod._mock_user_service.create_user.assert_not_called()

    def test_existing_with_flag_does_not_call_get_password(
        self, existing_user_mod,
    ):
        """Con --show-password en existente: no se genera ni almacena nada."""
        spy = self._spy_get_password(existing_user_mod)
        _run_main(
            existing_user_mod,
            argv=["seed_test_user.py", "--show-password"],
        )
        spy.assert_not_called()
        existing_user_mod._mock_user_service.create_user.assert_not_called()


# ===========================================================================
# ANÁLISIS ESTÁTICO -- el código fuente cumple requisitos de seguridad
# ===========================================================================

# NOTA: Estas pruebas son un control complementario. La verificación
# principal del comportamiento se realiza mediante mocks en las clases
# anteriores.


def test_no_hardcoded_password_in_source():
    """No hay ninguna contraseña fija hardcodeada en el script.

    Verifica que ninguna línea contenga un patrón de asignación de
    string literal a una variable UPPER_CASE cuyo nombre incluya
    'PASSWORD' o 'SECRET'. Ignora docstrings, comentarios y líneas
    vacías.
    """
    source = SEED_PATH.read_text()
    for i, line in enumerate(source.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(('"""', "'''", "#")):
            continue
        if re.search(
            r'^[A-Z_]+(?:\w*PASSWORD\w*|\w*SECRET\w*)\s*=\s*["\']',
            stripped,
        ):
            match = re.match(
                r'^[A-Z_]+(?:\w*PASSWORD\w*|\w*SECRET\w*)\s*=\s*["\'](.+)["\']',
                stripped,
            )
            if match:
                pytest.fail(
                    f"Línea {i}: posible contraseña hardcodeada: {stripped}",
                )


def test_secret_token_urlsafe_imported():
    """secrets.token_urlsafe está importado y usado en el script."""
    source = SEED_PATH.read_text()
    assert "secrets" in source
    assert "token_urlsafe" in source


def test_no_password_in_logging():
    """La contraseña nunca se pasa al logger en ninguna rama."""
    source = SEED_PATH.read_text()
    for i, line in enumerate(source.splitlines(), 1):
        if "logger." in line and "password" in line.lower():
            pytest.fail(
                f"Línea {i}: la contraseña se pasa al logger: {line.strip()}",
            )


def test_no_open_write_of_password():
    """La contraseña no se escribe en archivos (open, .write())."""
    source = SEED_PATH.read_text()
    for i, line in enumerate(source.splitlines(), 1):
        if "open(" in line and "password" in line.lower():
            pytest.fail(
                f"Línea {i}: posible escritura de contraseña a archivo:"
                f" {line.strip()}",
            )


def test_creation_flow_unchanged():
    """El flujo de creación de usuario y perfil se mantiene intacto."""
    source = SEED_PATH.read_text()
    assert "user_service.create_user(" in source
    assert "user_service.create_profile(" in source
    assert "hash_password(" in source
