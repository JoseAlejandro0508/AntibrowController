"""Configuracion del proyecto: rutas y constantes."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent          # .../antibrow-controller/antibrow_controller
PROJECT_DIR = BASE_DIR.parent                        # .../antibrow-controller

# scripts JS del usuario (pre/post) viven aca, referenciados por nombre
SCRIPTS_DIR = PROJECT_DIR / "scripts"

# SQLite: instancia por repositorio (gitignored)
DB_PATH = PROJECT_DIR / "instance" / "antibrow.sqlite"

SECRET_KEY = os.environ.get("ANTIBROW_CONTROLLER_SECRET", "dev-cambialo-en-produccion")
