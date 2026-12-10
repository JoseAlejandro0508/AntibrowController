"""Conexiones SQLite.

Cada llamada abre SU PROPIA conexion (workers y request handlers viven
en threads distintos) y SIEMPRE en modo WAL: la UI puede leer eventos
mientras los workers escriben, sin bloquearse mutuamente.

El ejemplo compartia una conexion entre threads y pisaba los logs con
UPDATE; aca cada evento es un INSERT y las conexiones son de corto
plazo.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DB_PATH, PROJECT_DIR

SCHEMA = PROJECT_DIR / "antibrow_controller" / "schema.sql"


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """Conexion corta con commit/rollback/close garantizados."""
    conn = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Crea el esquema (idempotente) y la carpeta instance/."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
