"""Banco de sesiones: FIFO por antiguedad, atomico, purga por ventana."""

from __future__ import annotations

import sqlite3
import time

from antibrow_controller import session_pool
from antibrow_controller.db import db


def _seed_pool(tmp_db, rows):
    with tmp_db.db() as conn:
        conn.execute("INSERT OR IGNORE INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        conn.execute(
            "INSERT OR IGNORE INTO config (author_id, name, urls,"
            " proxy_template) VALUES (1, 'c', '[]', 'http://u@h:1')")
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
    # esta en el banco (dentro de la ventana del proveedor): repetida
    assert session_pool.ip_is_recent_anywhere("9.9.9.9", 2, ttl_minutes=60) is True
    # no esta en ningun lado: fresca
    assert session_pool.ip_is_recent_anywhere("8.8.8.8", 2, ttl_minutes=60) is False
    # genero vista hace poco: repetida (ventana de IP unica)
    with db() as conn:
        conn.execute(
            "INSERT INTO job (config_id, author_id) VALUES (1, 1)")
        conn.execute(
            "INSERT INTO view_log (job_id, config_id, domain, ip,"
            " country, ua, profile, environment)"
            " VALUES (1, 1, 'a.com', '7.7.7.7', 'us', 'ua', 'p', 'env')")
    assert session_pool.ip_is_recent_anywhere("7.7.7.7", 2, ttl_minutes=60) is True


def test_ip_is_recent_dos_ventanas_dos_sentidos(tmp_db):
    """Diseno del usuario: fila NO USADA vencida de la ventana del
    PROVEEDOR ya no frena (renace); la vista generada frena por la
    ventana de IP unica (dias)."""
    # fila expired hace 90 min (vencida del pool, pero 'joven' en dias)
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-viejo", "5.5.5.5", 10)])
    past = time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(time.time() - 90 * 60))
    with db() as conn:
        conn.execute(
            "UPDATE session_pool SET created = ?, status = 'expired'",
            (past,))
    # vencida del pool (60 min) -> NO frena: renace
    assert session_pool.ip_is_recent_anywhere("5.5.5.5", 2, ttl_minutes=60) is False
    # pero dentro de la ventana del proveedor -> SI frena
    assert session_pool.ip_is_recent_anywhere("5.5.5.5", 2, ttl_minutes=120) is True


def test_put_renace_ip_vencida_sin_duplicar_filas(tmp_db):
    """EL corazon del diseno: la IP con fila previa vencida NO usa una
    INSERT nuevo — UPDATE de la misma fila (sid nuevo, created=now,
    vuelve a queued). El banco queda compacto."""
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-viejo", "4.4.4.4", 33)])
    past = time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(time.time() - 120 * 60))
    with db() as conn:
        conn.execute(
            "UPDATE session_pool SET created = ?, status = 'expired'",
            (past,))

    outcome = session_pool.put_session(
        1, "prov-a", "us", "sid-nuevo", "4.4.4.4", 5,
        ttl_minutes=60)
    assert outcome == "reborn"
    with db() as conn:
        rows = conn.execute(
            "SELECT sid, ip, score, status, used_at FROM session_pool"
            " WHERE ip = '4.4.4.4'").fetchall()
    assert len(rows) == 1                      # UNA fila: cero basura
    assert rows[0]["sid"] == "sid-nuevo"       # el sid del probe fresco
    assert rows[0]["score"] == 5               # el score fresco
    assert rows[0]["status"] == "queued"       # volvio a la cola
    assert rows[0]["used_at"] is None


def test_put_ignora_si_ya_vive_en_cola(tmp_db):
    """Carrera entre fillers: la IP ya tiene fila VALIDA en la ventana
    -> no se duplica (ignored)."""
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-1", "3.3.3.3", 10)])
    outcome = session_pool.put_session(
        1, "prov-a", "us", "sid-2", "3.3.3.3", 20, ttl_minutes=60)
    assert outcome == "ignored"
    with db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) c FROM session_pool WHERE ip='3.3.3.3'"
        ).fetchone()["c"] == 1


def test_put_fila_used_es_intocable(tmp_db):
    """Ley de no perdida: la fila que genero vista JAMAS se updatea —
    la IP que re-entra (fuera de ventana de vistas) lo hace en fila
    nueva; la historia queda intacta."""
    _seed_pool(tmp_db, [(1, "prov-a", "us", "sid-1", "2.2.2.2", 10)])
    with db() as conn:
        conn.execute(
            "UPDATE session_pool SET status = 'used',"
            " used_at = CURRENT_TIMESTAMP WHERE ip = '2.2.2.2'")
    outcome = session_pool.put_session(
        1, "prov-a", "us", "sid-2", "2.2.2.2", 50, ttl_minutes=60)
    assert outcome == "created"                 # fila nueva: no roza la used
    with db() as conn:
        rows = conn.execute(
            "SELECT sid, status FROM session_pool WHERE ip='2.2.2.2'"
            " ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["sid"] == "sid-1" and rows[0]["status"] == "used"   # intacta
    assert rows[1]["sid"] == "sid-2" and rows[1]["status"] == "queued"


def test_take_blindado_no_used_no_vencidas(tmp_db):
    """El requisito del usuario, en piedra: el take SOLO toca filas
    no-used dentro de la ventana del proveedor, FIFO."""
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-viva", "1.1.1.1", 10),
        (1, "prov-a", "us", "sid-usada", "1.1.1.2", 10),
        (1, "prov-a", "us", "sid-vencida", "1.1.1.3", 10),
    ])
    with db() as conn:
        conn.execute("UPDATE session_pool SET status = 'used',"
                     " used_at = CURRENT_TIMESTAMP WHERE sid = 'sid-usada'")
        past = time.strftime("%Y-%m-%d %H:%M:%S",
                             time.localtime(time.time() - 999 * 60))
        conn.execute("UPDATE session_pool SET created = ?"
                     " WHERE sid = 'sid-vencida'", (past,))
    row = session_pool.take_session(1, "prov-a", "us", ttl_minutes=60)
    assert row is not None
    assert row["sid"] == "sid-viva"   # la unica valida: FIFO y sana


# ----------------------------------------------------------------------
# llenado adaptativo por deficit + rescate (balance del banco)
# ----------------------------------------------------------------------
def test_deficit_por_pais_lo_que_falta_no_lo_que_abunda(tmp_db):
    """El desbalance medido (co:80 vs us:8 contra 20%): el deficit
    ordena llenar lo hambriento y descansar lo saturado."""
    _seed_pool(tmp_db, [
        (1, "prov-a", "co", "sid-co{0}".format(i), "10.0.0.{0}".format(i), 10)
        for i in range(10)  # co saturado
    ] + [
        (1, "prov-a", "us", "sid-us", "11.0.0.1", 10),  # us hambriento
    ])
    weights = {"us": 20.0, "co": 20.0}
    deficits = session_pool.deficit_by_country(
        "prov-a", weights, target_total=20, ttl_minutes=60, config_id=1)
    # target = 0.5 * 20 = 10 por pais
    assert deficits["co"] == 0        # 10 en stock: cubierto
    assert deficits["us"] == 9        # 1 de 10: hambriento
    # pesos no normalizados: misma proporcion
    deficits_raw = session_pool.deficit_by_country(
        "prov-a", {"us": 2, "co": 2}, target_total=20,
        ttl_minutes=60, config_id=1)
    assert deficits_raw == deficits


def test_deficit_total_cero_con_banco_cubierto(tmp_db):
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-us{0}".format(i), "12.0.0.{0}".format(i), 10)
        for i in range(5)
    ] + [
        (1, "prov-a", "mx", "sid-mx{0}".format(i), "13.0.0.{0}".format(i), 10)
        for i in range(5)
    ])
    deficits = session_pool.deficit_by_country(
        "prov-a", {"us": 50.0, "mx": 50.0}, target_total=10,
        ttl_minutes=60, config_id=1)
    assert deficits == {"us": 0, "mx": 0}   # lleno: el filler descansa


def test_take_any_rescata_la_mas_vieja_de_cualquier_pais(tmp_db):
    _seed_pool(tmp_db, [
        (1, "prov-a", "us", "sid-old", "20.0.0.1", 10),
        (1, "prov-a", "mx", "sid-new", "20.0.0.2", 20),
    ])
    past = time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(time.time() - 5))
    with db() as conn:
        conn.execute("UPDATE session_pool SET created = ?"
                     " WHERE sid = 'sid-old'", (past,))
    row = session_pool.take_any_session(1, "prov-a", ttl_minutes=60)
    assert row["sid"] == "sid-old"        # FIFO global: la mas vieja
    assert row["country"] == "us"         # con SU pais (el sid manda)
    # vencidas y used nunca se rescatan (proveedor limpio para aislar)
    _seed_pool(tmp_db, [(1, "prov-b", "es", "sid-vencida", "20.0.0.3", 10)])
    with db() as conn:
        past2 = time.strftime("%Y-%m-%d %H:%M:%S",
                              time.localtime(time.time() - 999 * 60))
        conn.execute("UPDATE session_pool SET created = ?"
                     " WHERE sid = 'sid-vencida'", (past2,))
    assert session_pool.take_any_session(1, "prov-b", 60) is None


def test_fill_one_llena_por_deficit_no_el_saturado(tmp_db, monkeypatch):
    """El hambriento (us) se llena; el saturado (co, deficit 0) JAMAS
    se sortea — el banco converge a la regla."""
    import random as _random
    import antibrow_controller.runner as runner_mod
    from antibrow_controller.runner import JobRunner, _JobHandle

    with tmp_db.db() as conn:
        conn.execute("INSERT INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        conn.execute(
            "INSERT INTO config (author_id, name, urls, proxy_template)"
            " VALUES (1, 'c', '[]', 'http://u@h:1')")
        cursor = conn.execute(
            "INSERT INTO job (config_id, author_id) VALUES (1, 1)")
        job_id = int(cursor.lastrowid)

    for i in range(10):  # co saturado
        session_pool.put_session(1, "prov-a", "co",
                                 "sid-co{0}".format(i), "30.0.0.{0}".format(i),
                                 10, ttl_minutes=60)

    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.behaviour = {
        "countries": {"us": 20.0, "co": 20.0},
        "providers": [{"proxy": "http://u-country-{country}-session-{session}@g:1",
                       "label": "prov-a"}],
        "ip_reuse_days": 2, "ip_check_max_score": 30,
        "ip_endpoint": "https://api.ipify.org",
        "keep_profiles": True,
    }
    handle.provider_ttls = {"prov-a": 60}
    handle.pool_target = 20
    handle.ip_lookup = lambda ip: {"score": 1.0, "level": "Low"}

    probed_countries = []
    probe_state = {"n": 0}

    def fake_probe(url, *a, **k):
        probed_countries.append(
            url.split("country-")[1].split("-")[0])
        probe_state["n"] += 1
        return "40.0.0.{0}".format(probe_state["n"])

    monkeypatch.setattr(runner_mod.ipcheck, "probe_exit_ip", fake_probe)

    runner = JobRunner()
    outcomes = [runner._fill_one(handle, "p1", _random.Random(i))
                for i in range(12)]
    assert "full" not in outcomes[:10]               # us tenia deficit 10
    assert set(probed_countries) == {"us"}            # SOLO el hambriento
    assert outcomes.count("filled") >= 8               # IPs distintas: llenan
    # y cuando us tambien se cubre (deficit 10 cubierto): full
    assert runner._fill_one(handle, "p1", _random.Random(99)) == "full"


def test_provider_ttls_from_settings_con_defaults(tmp_db, monkeypatch):
    ttls = session_pool.provider_ttls_from_settings()
    assert ttls["gate.nodemaven.com:8080"] == 1440
    assert ttls["gw.dataimpulse.com:823"] == 30
    assert ttls.get("prov-x", 30) == 30  # desconocido: default conservador
