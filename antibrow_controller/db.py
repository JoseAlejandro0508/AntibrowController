"""Conexiones SQLite.

Cada llamada abre SU PROPIA conexion (workers y request handlers viven
en threads distintos) y SIEMPRE en modo WAL: la UI puede leer eventos
mientras los workers escriben, sin bloquearse mutuamente.

``init_db`` es IDEMPOTENTE y NO DESTRUCTIVO:

* tablas nuevas -> ``CREATE TABLE IF NOT EXISTS`` las crea;
* columnas nuevas -> ``_migrate`` las agrega con ``ALTER TABLE ADD
  COLUMN`` (lista explicita ``MIGRATIONS``: tabla, columna, DDL).

La leccion aprendida (medida en carne propia): "borrar y recrear" la
DB en cada cambio de esquema se come los datos de quien este
trabajando en paralelo. La DB persiste SIEMPRE; el esquema migra.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DB_PATH, PROJECT_DIR

SCHEMA = PROJECT_DIR / "antibrow_controller" / "schema.sql"

# Historial de columnas anadidas tras la v0 (para DBs viejas).
# DDL = lo que va despues de "ADD COLUMN".
MIGRATIONS = [
    # v0.2 — ip check
    ("config", "ip_check_enabled", "INTEGER NOT NULL DEFAULT 0"),
    ("config", "ip_check_max_score", "REAL NOT NULL DEFAULT 30"),
    # v0.3 — programador
    ("config", "scheduled_at", "TEXT NOT NULL DEFAULT ''"),
    # v0.4 — solo first-party
    ("config", "sfp_enabled", "INTEGER NOT NULL DEFAULT 0"),
    ("config", "sfp_domains", "TEXT NOT NULL DEFAULT '[]'"),
    # v0.5 — multi-proveedor
    ("config", "proxy_providers", "TEXT NOT NULL DEFAULT '[]'"),
    ("config", "provider_switch_after", "INTEGER NOT NULL DEFAULT 0"),
    # v0.6 — pre-check: payload completo del checker en ip_cache
    # (Ley de no perdida: ALTER, nunca borrar)
    ("ip_cache", "data", "TEXT NOT NULL DEFAULT ''"),
    # v0.7 — banco de sesiones
    ("config", "pool_enabled", "INTEGER NOT NULL DEFAULT 0"),
    ("config", "pool_threads", "INTEGER NOT NULL DEFAULT 2"),
    ("config", "pool_consume", "INTEGER NOT NULL DEFAULT 0"),
    # v0.8 — huella completa por vista (Ley: ALTER, nunca borrar)
    ("view_log", "fingerprint", "TEXT NOT NULL DEFAULT ''"),
]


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


def _migrate(conn: sqlite3.Connection) -> int:
    """Agrega columnas faltantes a tablas existentes (no destructivo)."""
    applied = 0
    for table, column, ddl in MIGRATIONS:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not exists:
            continue  # la tabla la crea el schema.sql fresco
        present = conn.execute(
            "PRAGMA table_info({0})".format(table)).fetchall()
        names = {row[1] for row in present}
        if column in names:
            continue
        conn.execute(
            "ALTER TABLE {0} ADD COLUMN {1} {2}".format(table, column, ddl))
        applied += 1
    return applied


def init_db() -> None:
    """Crea/migra el esquema (idempotente) — NUNCA borra datos."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        _migrate(conn)
