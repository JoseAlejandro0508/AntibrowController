"""Persistencia REAL de la DB entre arranques + migracion no destructiva.

Nacieron de un incidente real: regenerar la DB en cada cambio de
esquema se comio las configs de prueba del usuario. Desde aca, la
regla es dura: la DB NUNCA se borra; el esquema migra por ALTER.
"""

from __future__ import annotations

import sqlite3

import pytest

import antibrow_controller.db as db_mod
from antibrow_controller import create_app
from antibrow_controller.db import MIGRATIONS, init_db
from antibrow_controller.config import DB_PATH


def _register_and_config(client) -> None:
    client.post("/register", data={"username": "op", "password": "x"})
    client.post("/login", data={"username": "op", "password": "x"})
    resp = client.post("/config/new", data={
        "name": "persistente",
        "urls": "https://destino.com/a",
        "views": "3", "threads": "1",
        "time_sleep": "10", "time_jitter": "5", "pause": "2",
        "proxy_template": "http://{user}:{pass}@{host}",
        "proxy_user": "u", "proxy_pass": "p", "proxy_host": "g:1",
        "countries": "", "country_weights": "",
        "env_facebook_app": "85", "env_chrome_facebook": "15",
        "referer_mode": "auto", "custom_referer": "",
        "allow_domains": "", "blocked_patterns": "",
        "sfp_enabled": "", "sfp_domains": "",
        "provider_switch_after": "0",
        "ip_endpoint": "https://api.ipify.org/?format=json",
        "ip_check_enabled": "", "ip_check_max_score": "30",
        "scheduled_at": "", "scripts_pre": "", "scripts_post": "",
        "scroll_target": "", "inject_fbclid": "on", "keep_profiles": "",
        "click_targets": "", "ads_click": "", "ads_host_attr": "",
        "ads_selector": "", "click_prob": "0",
    }, follow_redirects=True)
    assert resp.status_code == 200


def test_las_configs_sobreviven_el_reinicio(tmp_path, monkeypatch):
    """Ciclo completo: crear config -> 'reiniciar' la app -> sigue ahi."""
    target = tmp_path / "persist.sqlite"
    monkeypatch.setattr(db_mod, "DB_PATH", target)

    with create_app().test_client() as c:      # arranque 1
        _register_and_config(c)

    with create_app().test_client() as c:      # "reinicio" (nueva app)
        c.post("/login", data={"username": "op", "password": "x"})
        r = c.get("/")
        assert r.status_code == 200
        assert b"persistente" in r.data        # LA CONFIG SIGUE VIVA


def test_migrate_agrega_columnas_sin_perder_datos(tmp_path, monkeypatch):
    """DB con esquema VIEJO: init_db migra por ALTER, datos intactos."""
    target = tmp_path / "vieja.sqlite"
    monkeypatch.setattr(db_mod, "DB_PATH", target)
    target.parent.mkdir(exist_ok=True)

    conn = sqlite3.connect(target)
    conn.executescript("""
        CREATE TABLE user (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL,
          created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE config (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          author_id INTEGER NOT NULL,
          name TEXT NOT NULL,
          created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          urls TEXT NOT NULL,
          views INTEGER NOT NULL DEFAULT 10,
          threads INTEGER NOT NULL DEFAULT 1,
          time_sleep REAL NOT NULL DEFAULT 30,
          time_jitter REAL NOT NULL DEFAULT 20,
          pause REAL NOT NULL DEFAULT 10,
          proxy_template TEXT NOT NULL,
          proxy_user TEXT DEFAULT '',
          proxy_pass TEXT DEFAULT '',
          proxy_host TEXT DEFAULT '',
          countries TEXT NOT NULL DEFAULT '{}'
        );
        INSERT INTO config (author_id, name, urls, proxy_template)
          VALUES (1, 'querida', '["https://a.com"]', 'http://u:p@h:1');
    """)
    conn.commit()
    conn.close()

    init_db()  # debe crear el resto de tablas Y migrar config

    conn = sqlite3.connect(target)
    for table, column, _ddl in MIGRATIONS:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info({0})".format(table))}
        assert column in columns, "falta migrar {0}.{1}".format(
            table, column)
    row = conn.execute("SELECT name FROM config").fetchone()
    conn.close()
    assert row is not None and row[0] == "querida"  # los datos VIVEN


def test_migrate_ip_cache_vieja_gana_payload_sin_perder_datos(
        tmp_path, monkeypatch):
    """La evolucion delicada (Ley de no perdida): ip_cache VIEJA sin la
    columna data la gana por ALTER y los scores existentes quedan."""
    import antibrow_controller.db as db_mod

    target = tmp_path / "vieja-ip.sqlite"
    monkeypatch.setattr(db_mod, "DB_PATH", target)
    conn = sqlite3.connect(target)
    conn.executescript("""
        CREATE TABLE ip_cache (
          ip TEXT PRIMARY KEY,
          score REAL NOT NULL,
          risk INTEGER NOT NULL DEFAULT 0,
          level TEXT NOT NULL DEFAULT '',
          hits INTEGER NOT NULL DEFAULT 0,
          checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO ip_cache (ip, score, risk, level, hits)
          VALUES ('1.2.3.4', 75, 1, 'High Risk', 3);
    """)
    conn.commit()
    conn.close()

    db_mod.init_db()  # migra: ip_cache gana data por ALTER

    conn = sqlite3.connect(target)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ip_cache)")}
    assert "data" in columns
    row = conn.execute(
        "SELECT score, risk, hits FROM ip_cache WHERE ip='1.2.3.4'").fetchone()
    conn.close()
    assert row == (75, 1, 3)  # el conocimiento del usuario INTACTO


def test_migrate_sobre_db_fresca_es_noop(tmp_path, monkeypatch):
    target = tmp_path / "fresca.sqlite"
    monkeypatch.setattr(db_mod, "DB_PATH", target)
    init_db()   # esquema completo
    with db_mod.db() as conn:
        applied = db_mod._migrate(conn)  # ya esta al dia
    assert applied == 0


def test_db_real_del_proyecto_no_se_borra():
    """Guardian: la DB real del proyecto vive en instance/ y esta
    cubierta por .gitignore — este test solo documenta el contrato."""
    assert DB_PATH.name == "antibrow.sqlite"
    assert "instance" in str(DB_PATH)
