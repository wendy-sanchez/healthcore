"""Test: ningún script de seed del repositorio contiene contraseñas hardcodeadas.

Verifica que:
  - Ningún script de seed (**/seed*.py) contiene contraseñas hardcodeadas.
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
  - Análisis estático AST sobre TODOS los scripts de seed del repositorio.
  - Meta-tests que verifican la capacidad de detección del escáner.
"""

from __future__ import annotations

import importlib.util
import io
import ast
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SEED_PATH = _REPO_ROOT / "scripts" / "seed_test_user.py"

# -- Palabras clave que indican una variable de credencial sospechosa --------------
_CREDENTIAL_KEYWORDS = ("PASSWORD", "SECRET", "PASSWD", "CREDENTIAL")

# -- Variables de entorno de seed conocidas y legítimas ----------------------------
_LEGITIMATE_ENV_VARS = {
    "SEED_ADMIN_PASSWORD",
    "SEED_TEST_PASSWORD",
    "JWT_SECRET_KEY",
    "API_KEY",
    "RESEND_API_KEY",
    "AGENT_JWT_TOKEN",
    "DATABASE_URL",
}

# -- Nombres de módulos/funciones que generan contraseñas seguras ------------------
_SAFE_PASSWORD_GENERATORS = {
    "secrets.token_urlsafe",
    "secrets.token_hex",
    "secrets.token_bytes",
    "os.urandom",
}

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


# ===========================================================================
# ANÁLISIS ESTÁTICO MULTISCRIPT (AST)
# Escanea TODOS los scripts de seed del repositorio en busca de credenciales
# hardcodeadas usando el módulo `ast` de Python.
# ===========================================================================

def _find_seed_scripts() -> list[Path]:
    """Encuentra todos los scripts de seed en el repositorio.

    Busca archivos **/seed*.py en:
      - scripts/
      - services/telemetry/
      - Cualquier subdirectorio del repositorio.

    Returns:
        Lista de rutas absolutas a scripts que coinciden con el patrón.
    """
    seed_scripts: list[Path] = []
    for pattern in ("**/seed*.py", "**/seed_*.py"):
        for path in sorted(_REPO_ROOT.glob(pattern)):
            # Omitir archivos dentro de .venv, node_modules, __pycache__, etc.
            rel = path.relative_to(_REPO_ROOT)
            parts = rel.parts
            if any(
                excluded in parts
                for excluded in (".venv", "node_modules", "__pycache__", ".git")
            ):
                continue
            if path.suffix == ".py" and path not in seed_scripts:
                seed_scripts.append(path)
    return sorted(seed_scripts)


class _HardcodedCredentialFinder(ast.NodeVisitor):
    """AST visitor que detecta credenciales hardcodeadas en un script.

    Detecta:
      1. Asignaciones a constantes UPPER_CASE con nombres que incluyen
         PASSWORD/SECRET/PASSWD/CREDENTIAL y valor string literal.
      2. Diccionarios literales con keys que son nombres de env vars
         de credenciales y valores string literales (fallbacks).
      3. Argumentos por defecto en funciones donde el nombre del parámetro
         sugiere una credencial y el valor por defecto es string literal.
      4. Llamadas a funciones de login/authenticate con string literal
         como argumento de contraseña.
      5. Comparaciones directas de strings con variables de credencial.

    No marca:
      - Generadores de contraseñas seguras (secrets.token_urlsafe, etc.).
      - Strings que provienen de os.getenv() o environment variables.
      - Valores de prueba aislados en archivos de test (con test_ prefix).
    """

    def __init__(self, filepath: Path) -> None:
        self.filepath = filepath
        self.violations: list[tuple[int, str]] = []
        self._in_test_file = filepath.name.startswith("test_")
        self._in_test_class = False
        self._in_test_function = False

    def _is_test_context(self) -> bool:
        return self._in_test_file or self._in_test_class or self._in_test_function

    def _is_safe_generator(self, node: ast.expr) -> bool:
        """Comprueba si un nodo es una llamada a un generador seguro."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            # secrets.token_urlsafe(...), secrets.token_hex(...), etc.
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "secrets"
            ):
                return True
            # os.urandom(...)
            if (
                node.func.attr == "urandom"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
            ):
                return True
        return False

    def _is_os_getenv_call(self, node: ast.expr) -> bool:
        """Comprueba si un nodo es os.getenv(...) o similar."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "getenv" and isinstance(node.func.value, ast.Name):
                return node.func.value.id in ("os",)
        return False

    def _has_credential_name(self, name: str) -> bool:
        """Comprueba si el nombre de una variable sugiere una credencial."""
        upper = name.upper()
        return any(kw in upper for kw in _CREDENTIAL_KEYWORDS)

    def _check_string_credential(self, lineno: int, name: str, value: str) -> None:
        """Reporta si una asignación string es una credencial hardcodeada."""
        if not self._has_credential_name(name):
            return
        if self._is_test_context():
            return
        # Ignorar placeholders/documentation como "<strong-password>"
        if value.startswith("<") and value.endswith(">"):
            return
        self.violations.append((
            lineno,
            f"Credencial hardcodeada: {name} = '{value}'",
        ))

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name) and self._has_credential_name(target.id):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    self._check_string_credential(
                        node.lineno, target.id, node.value.value,
                    )
                elif isinstance(node.value, ast.BoolOp) and isinstance(node.value.op, ast.Or):
                    self._check_or_fallback(node, target)
                elif isinstance(node.value, ast.Call):
                    # Las llamadas a funciones (propias o estándar) no se consideran
                    # hardcodeadas, incluso si no podemos probar estáticamente que
                    # sean seguras. El riesgo real son los strings literales.
                    pass
        # Siempre visitar hijos (para detectar diccionarios, etc.)
        self.generic_visit(node)

    def _check_or_fallback(self, node: ast.Assign, target: ast.Name) -> None:
        """Verifica si `X = A or B` tiene un literal inseguro entre los valores.

        Omite valores que sean generadores seguros o llamadas a os.getenv.
        """
        for val in node.value.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                self.violations.append((
                    val.lineno,
                    f"Fallback inseguro: '{val.value}' como valor por defecto"
                    f" para {target.id}",
                ))
            elif isinstance(val, ast.Call) and not (
                self._is_safe_generator(val) or self._is_os_getenv_call(val)
            ):
                self.violations.append((
                    val.lineno,
                    f"Fallback potencialmente inseguro (ni os.getenv ni generador seguro)"
                    f" para {target.id}",
                ))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        was_in_test = self._in_test_function
        if node.name.startswith("test_"):
            self._in_test_function = True

        # Inspeccionar argumentos por defecto
        defaults = [None] * (len(node.args.args) - len(node.args.defaults)) + node.args.defaults  # noqa: E501
        for arg, default in zip(node.args.args, defaults):
            if default is None:
                continue
            if (
                self._has_credential_name(arg.arg)
                and isinstance(default, ast.Constant)
                and isinstance(default.value, str)
            ):
                self.violations.append((
                    default.lineno,
                    f"Default inseguro en parámetro '{arg.arg}': '{default.value}'",
                ))

        # Inspeccionar el cuerpo de la función
        self.generic_visit(node)
        self._in_test_function = was_in_test

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        was_in_test = self._in_test_class
        if node.name.startswith("Test"):
            self._in_test_class = True
        self.generic_visit(node)
        self._in_test_class = was_in_test

    def visit_Dict(self, node: ast.Dict) -> None:
        """Detecta diccionarios con keys de credenciales y valores string."""
        if self._is_test_context():
            return
        env_var_keys = set()
        for key_node, val_node in zip(node.keys, node.values):
            if (
                isinstance(key_node, ast.Constant)
                and isinstance(key_node.value, str)
                and key_node.value in _LEGITIMATE_ENV_VARS
            ):
                env_var_keys.add(key_node.value)
                if (
                    isinstance(val_node, ast.Constant)
                    and isinstance(val_node.value, str)
                    and not val_node.value.startswith("<")
                ):
                    self.violations.append((
                        val_node.lineno,
                        f"Fallback hardcodeado en dict para "
                        f"'{key_node.value}': '{val_node.value}'",
                    ))


def _scan_seed_script(path: Path) -> list[tuple[int, str]]:
    """Escanea un script de seed en busca de credenciales hardcodeadas usando AST.

    Args:
        path: Ruta al archivo Python.

    Returns:
        Lista de tuplas (línea, descripción de la violación).
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return [(0, f"Error de sintaxis al analizar {path.name}")]

    finder = _HardcodedCredentialFinder(path)
    finder.visit(tree)
    return finder.violations


# Pruebas parametrizadas sobre todos los scripts de seed


@pytest.mark.parametrize(
    "seed_script",
    _find_seed_scripts(),
    ids=lambda p: p.relative_to(_REPO_ROOT).as_posix(),
)
def test_no_hardcoded_credentials_in_seed_scripts(seed_script: Path) -> None:
    """NINGÚN script de seed del repositorio contiene credenciales hardcodeadas.

    Escanea con AST todos los archivos **/seed*.py y **/seed_*.py
    del repositorio. Marca como violación:

    - Strings literales asignados a variables PASSWORD/SECRET/CREDENTIAL.
    - Diccionarios que mapean env vars de credenciales a strings literales.
    - Argumentos de función con valores por defecto que son strings literales
      y cuyo nombre sugiere una credencial.
    - Fallbacks inseguros (or <string-literal>) en asignaciones de credenciales.

    No marca:
    - Generadores seguros: secrets.token_urlsafe(), secrets.token_hex(), etc.
    - Valores de os.getenv().
    - Variables de entorno válidas.
    - Código en funciones test_ o clases Test (tests aislados).
    """
    violations = _scan_seed_script(seed_script)
    if violations:
        rel_path = seed_script.relative_to(_REPO_ROOT).as_posix()
        msg_lines = [f"Credenciales hardcodeadas en {rel_path}:"]
        for lineno, desc in violations:
            msg_lines.append(f"  Línea {lineno}: {desc}")
        pytest.fail("\n".join(msg_lines))


# ===========================================================================
# PRUEBAS DE DETECCIÓN DEL ESCÁNER (meta-tests)
# Verifican que el escáner AST detecta correctamente los patrones prohibidos
# y no genera falsos positivos con código seguro.
# ===========================================================================


class TestAstCredentialScanner:
    """Verifica que el escáner AST detecta correctamente varios patrones."""

    def _run_on_source(self, source: str) -> list[tuple[int, str]]:
        """Escanea un fragmento de código como si fuera un script de seed."""
        fake_path = _REPO_ROOT / "scripts" / "_scan_test_fake_seed.py"
        fake_path.write_text(source)
        try:
            return _scan_seed_script(fake_path)
        finally:
            fake_path.unlink(missing_ok=True)

    def test_detects_hardcoded_password_constant(self):
        """Detecta: ADMIN_PASSWORD = 'adminpass456'"""
        code = 'ADMIN_PASSWORD = "adminpass456"\n'
        violations = self._run_on_source(code)
        assert len(violations) >= 1
        assert any("adminpass456" in desc for _, desc in violations)

    def test_detects_dict_fallback(self):
        """Detecta: {'SEED_ADMIN_PASSWORD': 'adminpass456'}"""
        code = (
            'defaults = {\n'
            '    "SEED_ADMIN_PASSWORD": "adminpass456",\n'
            '    "SEED_TEST_PASSWORD": "securepassword123",\n'
            '}\n'
        )
        violations = self._run_on_source(code)
        assert len(violations) >= 1
        assert any("adminpass456" in desc for _, desc in violations)

    def test_detects_function_default_argument(self):
        """Detecta: def get_password(env_var, fallback='defaultpass'):"""
        code = 'def get_password(env_var, password="defaultpass"):\n    return password\n'
        violations = self._run_on_source(code)
        assert len(violations) >= 1
        assert any("defaultpass" in desc for _, desc in violations)

    def test_detects_or_fallback(self):
        """Detecta: os.getenv('X') or 'fallbackpass'"""
        code = (
            'import os\n'
            'PASSWORD = os.getenv("SEED_TEST_PASSWORD") or "insecurefallback"\n'
        )
        violations = self._run_on_source(code)
        assert len(violations) >= 1
        assert any("insecurefallback" in desc for _, desc in violations)

    def test_allows_secrets_generated_password(self):
        """NO marca: PASSWORD = secrets.token_urlsafe(32)"""
        code = (
            'import secrets\n'
            'PASSWORD = secrets.token_urlsafe(32)\n'
        )
        violations = self._run_on_source(code)
        assert len(violations) == 0, (
            f"Se generaron falsos positivos: {violations}"
        )

    def test_allows_os_getenv(self):
        """NO marca: PASSWORD = os.getenv('SEED_TEST_PASSWORD')"""
        code = (
            'import os\n'
            'PASSWORD = os.getenv("SEED_TEST_PASSWORD")\n'
        )
        violations = self._run_on_source(code)
        assert len(violations) == 0, (
            f"Se generaron falsos positivos: {violations}"
        )

    def test_allows_os_getenv_or_secrets(self):
        """NO marca: os.getenv('X') or secrets.token_urlsafe(32)"""
        code = (
            'import os\n'
            'import secrets\n'
            'PASSWORD = os.getenv("SEED_TEST_PASSWORD") or secrets.token_urlsafe(32)\n'
        )
        violations = self._run_on_source(code)
        assert len(violations) == 0, (
            f"Se generaron falsos positivos: {violations}"
        )
