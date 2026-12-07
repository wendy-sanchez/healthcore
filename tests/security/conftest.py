"""Shared fixtures and configuration for security tests.

Añade services/api al sys.path para poder importar la aplicación FastAPI
y sus dependencias (database, services.api.security, etc.).
"""

import sys
from pathlib import Path

# Agregar services/api/ al path de Python
API_DIR = str(Path(__file__).resolve().parents[2] / "services" / "api")
if API_DIR not in sys.path:
    sys.path.insert(0, API_DIR)

# Agregar la raíz del proyecto al path de Python
ROOT_DIR = str(Path(__file__).resolve().parents[2])
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)