"""Feeds de log + cola del banco en vivo + pool_risk visible."""

from __future__ import annotations

from antibrow_controller import session_pool


def _job_with_event(client):
    from antibrow_controller.db import db
    from antibrow_controller.runner import log_event
    config_id = _make_config(client)
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO job (config_id, author_id) VALUES (?, 1)",
            (config_id,))
        job_id = int(cursor.lastrowid)
    log_event(job_id, kind="pool_risk", detail="x")
    log_event(job_id, kind="pool_fill", detail="y")
    return job_id


def _make_config(client):
    from conftest import CONFIG_FORM
    resp = client.post("/config/new", data=CONFIG_FORM, follow_redirects=True)
    assert resp.status_code == 200
    from antibrow_controller.db import db
    with db() as conn:
        return conn.execute("SELECT id FROM config").fetchone()["id"]


def test_feed_pool_solo_trae_eventos_del_pool(client):
    """El tab 'pool checkers' filtra server-side: solo la vida de los
    checkers (fill/risk/repeat/unknown/rotate/take)."""
    job_id = _job_with_event(client)
    r = client.get("/api/job/{0}/events?after=0&feed=pool".format(job_id))
    data = r.get_json()
    kinds = {ev["kind"] for ev in data["events"]}
    assert kinds == {"pool_risk", "pool_fill"}  # los dos del pool

    r = client.get("/api/job/{0}/events?after=0&feed=views".format(job_id))
    kinds = {ev["kind"] for ev in r.get_json()["events"]}
    assert kinds == set()  # ninguno es del flujo de vistas

    r = client.get("/api/job/{0}/events?after=0&feed=all".format(job_id))
    assert len(r.get_json()["events"]) == 2  # sin filtro: todo


def _make_config(client):
    from conftest import CONFIG_FORM
    resp = client.post("/config/new", data=CONFIG_FORM, follow_redirects=True)
    assert resp.status_code == 200
    from antibrow_controller.db import db
    with db() as conn:
        return conn.execute("SELECT id FROM config").fetchone()["id"]


def test_snapshot_de_la_cola_fifo(client):
    """La vista de la cola: queued en orden FIFO + recientes."""
    config_id = _make_config(client)
    session_pool.put_session(config_id, "prov-a", "us", "sid-old", "1.1.1.1", 10)
    session_pool.put_session(config_id, "prov-a", "us", "sid-new", "2.2.2.2", 20)
    taken = session_pool.take_session(config_id, "prov-a", "us", 60)
    assert taken["sid"] == "sid-old"  # FIFO: se lleva la vieja

    snap = session_pool.snapshot(config_id)
    assert snap["by_status"]["queued"] == 1
    assert snap["by_status"]["used"] == 1
    assert [q["sid"] for q in snap["queued"]] == ["sid-new"]
    assert snap["recent"][0]["status"] == "used"
    assert snap["recent"][0]["ip"] == "1.1.1.1"


def test_pool_risk_es_visible_en_el_feed(tmp_db, monkeypatch):
    """El gate rechazando una IP del filler ANTES era silencioso —
    pedido del usuario: ver todos los chequeos con su resultado."""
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

    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.behaviour = {
        "countries": {"us": 1.0},
        "providers": [{"proxy": "http://u-session-{session}@g:1",
                       "label": "prov"}],
        "ip_reuse_days": 2, "ip_check_max_score": 30,
        "ip_endpoint": "https://api.ipify.org",
        "keep_profiles": True,
    }
    handle.ip_lookup = lambda ip: {"score": 91.0, "level": "Critical"}

    monkeypatch.setattr(runner_mod.ipcheck, "probe_exit_ip",
                         lambda *a, **k: "9.9.9.9")
    monkeypatch.setattr(runner_mod.session_pool, "ip_is_recent_anywhere",
                        lambda *a, **k: False)

    outcome = JobRunner()._fill_one(handle, "p1", __import__("random").Random(1))
    assert outcome == "risk"
    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT kind, detail FROM event WHERE job_id = ?"
            " AND kind = 'pool_risk'", (job_id,)).fetchone()
    assert row is not None
    assert "score 91" in row["detail"]  # el resultado del chequeo, visible
