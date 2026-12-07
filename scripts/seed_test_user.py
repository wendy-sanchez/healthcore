#!/usr/bin/env python3
"""Crea un usuario de prueba para el chat WebSocket del Compliance Assistant.

Uso:
    uv run python scripts/seed_test_user.py
    uv run python scripts/seed_test_user.py --show-password

Comportamiento:
  - Si el usuario NO existe:
      * Si SEED_TEST_PASSWORD está definida: crea la cuenta sin mostrar
        la contraseña en la salida.
      * Si SEED_TEST_PASSWORD NO está definida: requiere --show-password
        como consentimiento explícito para generar una contraseña
        aleatoria segura y mostrarla una única vez durante la creación.
      * Nunca crea una cuenta con una contraseña aleatoria desconocida.
  - Si el usuario YA existe:
      * Confirma su existencia mostrando el rol real del usuario.
      * No muestra ninguna contraseña.
      * Con --show-password explica que la contraseña no se puede
        recuperar desde el hash y recomienda usar el procedimiento
        autorizado de restablecimiento de contraseña.
  - El comando curl de ejemplo usa siempre el marcador ``CONTRASENA``;
    nunca contiene la contraseña real.

Variables de entorno:
    SEED_TEST_EMAIL     (opcional, por defecto test@healthcore.local)
    SEED_TEST_PASSWORD  (opcional; si no se define, se requiere
                         --show-password para crear la cuenta)

Para probar el WebSocket, obtener un token JWT:
    curl -X POST http://localhost:8000/auth/login \\
        -H "Content-Type: application/x-www-form-urlencoded" \\
        -d "username=test@healthcore.local&password=CONTRASENA"

(Reemplace CONTRASENA por la contraseña real mostrada con --show-password
en el momento de la creación o configurada via SEED_TEST_PASSWORD.)
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
from pathlib import Path

# Asegurar que el proyecto está en sys.path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import user_service
from models import Role
from services.api.security import hash_password

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("seed_test_user")

TEST_EMAIL = os.getenv("SEED_TEST_EMAIL", "test@healthcore.local")
TEST_NAME = "Test User"


def _get_password() -> str:
    """Obtiene la contraseña desde el entorno o genera una aleatoria segura.

    Returns:
        El valor de SEED_TEST_PASSWORD si está definido y no vacío,
        o una cadena aleatoria de 43 caracteres (32 bytes en base64-url-safe).
    """
    return os.getenv("SEED_TEST_PASSWORD") or secrets.token_urlsafe(32)


def _print_new_user(
    email: str,
    user_id: int,
    role: str = "admin",
    password: str | None = None,
) -> None:
    """Muestra información del nuevo usuario creado.

    La contraseña solo se muestra si se pasa explícitamente (cuando
    se solicitó con ``--show-password``). El comando curl de ejemplo
    usa siempre el marcador ``CONTRASENA``.

    Args:
        email: Correo electrónico del usuario.
        user_id: Identificador del usuario asignado por user_service.
        role: Rol del usuario.
        password: Contraseña en texto plano (solo se muestra si no es None).
    """
    print(f"\n✅ Usuario creado: id={user_id}, email={email}")
    print(f"   Email:    {email}")
    print(f"   Role:     {role}")
    if password is not None:
        print(f"   Password: {password}")
    print()
    if password is not None:
        print(
            "⚠️  Esta contraseña se muestra por solicitud explícita "
            "(--show-password)."
        )
        print("   No la almacenes en logs, archivos ni la compartas.")
        print()
    print("Para obtener un token JWT (reemplaza CONTRASENA por tu contraseña):")
    print(
        f'  curl -X POST http://localhost:8000/auth/login '
        f'-H "Content-Type: application/x-www-form-urlencoded" '
        f'-d "username={email}&password=CONTRASENA"'
    )
    print()


def _print_existing_user(email: str, user_id: int, role: str) -> None:
    """Muestra información del usuario existente SIN revelar la contraseña.

    La contraseña no se muestra porque no es posible recuperarla desde
    el hash almacenado en la base de datos.

    Args:
        email: Correo electrónico del usuario.
        user_id: Identificador del usuario.
        role: Rol del usuario.
    """
    print(f"\n✅ Usuario existente: id={user_id}, email={email}")
    print(f"   Email:    {email}")
    print(f"   Role:     {role}")
    print()


def main() -> None:
    """Crea o recupera el usuario de prueba.

    Comportamiento:
      - Si el usuario NO existe:
          * Con --show-password: genera contraseña aleatoria, crea
            usuario y perfil, muestra la contraseña una única vez.
          * Sin --show-password pero con SEED_TEST_PASSWORD: crea
            la cuenta sin mostrar la contraseña.
          * Sin --show-password y sin SEED_TEST_PASSWORD: muestra
            error y termina sin crear la cuenta.
      - Si el usuario YA existe:
          * Confirma existencia mostrando el rol real.
          * Con --show-password explica que la contraseña no puede
            recuperarse desde el hash almacenado.
    """
    show_password = "--show-password" in sys.argv

    existing = user_service.get_user_by_email(TEST_EMAIL)
    if existing:
        logger.info(
            "Usuario de prueba ya existe: id=%d email=%s role=%s",
            existing.id,
            existing.email,
            existing.role,
        )
        _print_existing_user(TEST_EMAIL, existing.id, existing.role)

        if show_password:
            print(
                "⚠️  No es posible recuperar la contraseña desde el "
                "hash almacenado.\n"
                "   Utilice el procedimiento autorizado de "
                "restablecimiento de contraseña\n"
                "   si necesita acceder con una nueva.\n"
            )
        return

    # ── Usuario nuevo ──────────────────────────────────────────────
    if show_password:
        # Consentimiento explícito: generar aleatoria y mostrarla
        password = _get_password()
        user = user_service.create_user(
            email=TEST_EMAIL,
            hashed_password=hash_password(password),
            role=Role.ADMIN,
        )
        user_service.create_profile(
            user_id=user.id,
            name=TEST_NAME,
        )
        logger.info(
            "Usuario de prueba creado: id=%d email=%s",
            user.id,
            user.email,
        )
        _print_new_user(TEST_EMAIL, user.id, role=Role.ADMIN, password=password)
        return

    # Sin --show-password: solo crear si hay SEED_TEST_PASSWORD
    env_password = os.getenv("SEED_TEST_PASSWORD")
    if env_password:
        user = user_service.create_user(
            email=TEST_EMAIL,
            hashed_password=hash_password(env_password),
            role=Role.ADMIN,
        )
        user_service.create_profile(
            user_id=user.id,
            name=TEST_NAME,
        )
        logger.info(
            "Usuario de prueba creado: id=%d email=%s",
            user.id,
            user.email,
        )
        _print_new_user(TEST_EMAIL, user.id, role=Role.ADMIN)
        return

    # No hay SEED_TEST_PASSWORD ni --show-password: negar creación
    print(
        "ERROR: No se puede crear el usuario de prueba.\n"
        "  - Defina SEED_TEST_PASSWORD para usar una contraseña conocida, o\n"
        "  - Use --show-password para generar y mostrar una contraseña\n"
        "    aleatoria segura (se muestra una sola vez durante la creación).\n",
        file=sys.stderr,
    )
    sys.exit(1)


if __name__ == "__main__":
    main()