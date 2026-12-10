"""Fixtures: DB aislada en tmp para tests de db/runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import antibrow_controller.db as db_mod  # noqa: E402


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "test.sqlite")
    db_mod.init_db()
    return db_mod
