"""Banco de sesiones: FIFO por antiguedad, atomico, purga por ventana."""

from __future__ import annotations

import sqlite3
import time

from antibrow_controller import session_pool
from antibrow_controller.db import db


def _seed_pool(tmp_db, rows):
    with tmp_db.db() as conn:
        conn.execute("INSERT INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        conn.execute(
            "INSERT INTO config (author_id, name, urls, proxy_template)"
            " VALUES (1, 'c', '[]', 'http://u@h:1')")
        conn.execute("INSERT INTO job (config_id, author_id) VALUES (1, 1)")
    for row in rows:
        session_pool.put_session(*row)


def test_take_fifo_la_mas_vieja_primera(tmp_db):
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-old", "1.1.1.1", 10),
        (1, "prov-a", "us", "sid-new", "2.2.2.2", 20),
        (1, "prov-a", "mx", "sid-mx", "3.3.3.3", 30),
    ])
    first = session_pool.take_session(1, "prov-a", "us", ttl_minutes=60)
    assert first["sid"] == "sid-old"  # FIFO: la mas vieja primero
    second = session_pool.take_session(1, "prov-a", "us", ttl_minutes=60)
    assert second["sid"] == "sid-new"
    # pais distinto: no se mezcla
    mx = session_pool.take_session(1, "prov-a", "mx", ttl_minutes=60)
    assert mx["sid"] == "sid-mx"
    # vacio ya
    assert session_pool.take_session(1, "prov-a", "us", 60) is None


def test_take_expira_por_ventana_del_proveedor(tmp_db):
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-1", "1.1.1.1", 10)])
    # envejece la fila 90 minutos: ventana 60 -> INUTILIZABLE
    past = time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(time.time() - 90 * 60))
    with db() as conn:
        conn.execute("UPDATE session_pool SET created = ?", (past,))
    assert session_pool.take_session(1, "prov-a", "us", ttl_minutes=60) is None


def test_take_atomico_entre_consumidores(tmp_db):
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-{0}".format(i), "1.0.0.{0}".format(i), 10)
        for i in range(10)
    ])
    taken = set()
    for _ in range(10):
        row = session_pool.take_session(1, "prov-a", "us", 60)
        assert row is not None
        taken.add(row["sid"])
    # 10 consumidores: 10 sesiones DISTINTAS (UPDATE...RETURNING atomico)
    assert len(taken) == 10
    assert session_pool.take_session(1, "prov-a", "us", 60) is None


def test_purge_marca_expired_sin_borrar(tmp_db):
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-1", "1.1.1.1", 10),
        (1, "prov-a", "us", "sid-2", "2.2.2.2", 20),
    ])
    past = time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(time.time() - 2 * 3600))
    with db() as conn:
        conn.execute("UPDATE session_pool SET created = ?", (past,))
    expired = session_pool.purge_expired({"prov-a": 60})
    assert expired == 2
    with db() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c FROM session_pool"
            " GROUP BY status").fetchall()
        statuses = {row["status"]: row["c"] for row in rows}
    assert statuses.get("expired") == 2  # NO se borraron: conocimiento


def test_ip_is_recent_anywhere_banco_y_vistas(tmp_db):
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-1", "9.9.9.9", 10)])
    # esta en el banco: repetida
    assert session_pool.ip_is_recent_anywhere("9.9.9.9", 2) is True
    # no esta en ningun lado: fresca
    assert session_pool.ip_is_recent_anywhere("8.8.8.8", 2) is False
    # genero vista hace poco: repetida
    with db() as conn:
        conn.execute(
            "INSERT INTO view_log (job_id, config_id, domain, ip,"
            " country, ua, profile, environment)"
            " VALUES (1, 1, 'a.com', '7.7.7.7', 'us', 'ua', 'p', 'env')")
    assert session_pool.ip_is_recent_anywhere("7.7.7.7", 2) is True


def test_provider_ttls_from_settings_con_defaults(tmp_db, monkeypatch):
    ttls = session_pool.provider_ttls_from_settings()
    assert ttls["gate.nodemaven.com:8080"] == 1440
    assert ttls["gw.dataimpulse.com:823"] == 30
    assert ttls.get("prov-x", 30) == 30  # desconocido: default conservador
