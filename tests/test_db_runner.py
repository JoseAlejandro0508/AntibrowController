"""DB y runner sin nucleo: esquema, eventos append-only y stats."""

from __future__ import annotations

from antibrow_controller.runner import (
    JobRunner,
    _JobHandle,
    log_event,
)


def _seed(conn) -> int:
    """user + config + job; devuelve job_id."""
    conn.execute("INSERT INTO user (username, password_hash)"
                 " VALUES ('t', 'x')")
    conn.execute(
        "INSERT INTO config (author_id, name, urls, proxy_template)"
        " VALUES (1, 'c', '[]', 'http://u@h:1')")
    cursor = conn.execute("INSERT INTO job (config_id, author_id)"
                          " VALUES (1, 1)")
    return int(cursor.lastrowid)


def test_schema_y_eventos_append_only(tmp_db):
    with tmp_db.db() as conn:
        conn.execute("INSERT INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        user_id = conn.execute("SELECT id FROM user").fetchone()["id"]
        conn.execute(
            "INSERT INTO config (author_id, name, urls, proxy_template)"
            " VALUES (?, 'c', '[]', 'http://u@h:1')", (user_id,))
        config_id = conn.execute("SELECT id FROM config").fetchone()["id"]
        cursor = conn.execute(
            "INSERT INTO job (config_id, author_id) VALUES (?, ?)",
            (config_id, user_id))
        job_id = int(cursor.lastrowid)

    log_event(job_id, "w1", kind="job_start", detail="hola")
    log_event(job_id, "w1", kind="page_loaded", ip="1.2.3.4", url="https://a.com")
    log_event(job_id, "w2", level="error", kind="error", detail="boom")

    with tmp_db.db() as conn:
        rows = conn.execute(
            "SELECT * FROM event WHERE job_id = ? ORDER BY id",
            (job_id,)).fetchall()
    assert len(rows) == 3  # NADA se pisa: cada evento es una fila
    assert rows[1]["ip"] == "1.2.3.4"
    assert rows[2]["level"] == "error"


def test_job_stats_cuenta_por_kind(tmp_db):
    with tmp_db.db() as conn:
        conn.execute("INSERT INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        conn.execute(
            "INSERT INTO config (author_id, name, urls, proxy_template)"
            " VALUES (1, 'c', '[]', 'http://u@h:1')")
        cursor = conn.execute("INSERT INTO job (config_id, author_id)"
                              " VALUES (1, 1)")
        job_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT INTO view_log (job_id, config_id, domain, ip, country,"
            " ua, profile, environment) VALUES (?,?,?,?,?,?,?,?)",
            (job_id, 1, "a.com", "5.5.5.5", "us", "ua", "p", "chrome_facebook"))

    log_event(job_id, "w1", level="skip", kind="ip_skip", detail="repetida")
    log_event(job_id, "w1", level="skip", kind="ip_risk", detail="score alto")
    log_event(job_id, "w2", level="skip", kind="ip_blacklisted", detail="cache")
    log_event(job_id, "w1", level="error", kind="error", detail="boom")

    stats = JobRunner().job_stats(job_id)
    assert stats["views"] == 1
    assert stats["skipped"] == 3  # repetidas + riesgo + cache cuentan todas
    assert stats["errors"] == 1
    assert stats["status"] == "running"  # nunca se cerro
    assert stats["running"] is True
    assert stats["workers_alive"] == 0


def test_cleanup_interrupted_cierra_jobs_huerfanos(tmp_db):
    with tmp_db.db() as conn:
        conn.execute("INSERT INTO user (username, password_hash)"
                     " VALUES ('t', 'x')")
        conn.execute(
            "INSERT INTO config (author_id, name, urls, proxy_template)"
            " VALUES (1, 'c', '[]', 'http://u@h:1')")
        conn.execute("INSERT INTO job (config_id, author_id) VALUES (1, 1)")
        conn.execute("UPDATE job SET status = 'stopping'")
    JobRunner().cleanup_interrupted()
    with tmp_db.db() as conn:
        row = conn.execute("SELECT status, ended FROM job").fetchone()
    assert row["status"] == "failed"
    assert row["ended"] is not None


# ----------------------------------------------------------------------
# fail-closed del checker: caidas consecutivas paran TODO el flujo
# ----------------------------------------------------------------------
def test_checker_failures_consecutivas_matan_el_job(tmp_db):
    with tmp_db.db() as conn:
        job_id = _seed(conn)
    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.checker_max_failures = 3
    runner = JobRunner()

    # 1 y 2: solo contan, el flujo sigue
    assert runner._register_checker_failure(handle) is False
    assert runner._register_checker_failure(handle) is False
    assert not handle.stop.is_set()

    # 3: KILL — stop, fatal y job failed en DB
    assert runner._register_checker_failure(handle) is True
    assert handle.stop.is_set()
    assert handle.fatal and "3 caidas" in handle.fatal
    with tmp_db.db() as conn:
        row = conn.execute("SELECT status FROM job WHERE id = ?",
                           (job_id,)).fetchone()
    assert row["status"] == "failed"

    # ya muerto: no re-cuenta, sigue devolviendo True
    assert runner._register_checker_failure(handle) is True


def test_checker_failure_resetea_con_exito_y_job_stats_trafico(tmp_db):
    with tmp_db.db() as conn:
        job_id = _seed(conn)
        conn.execute(
            "INSERT INTO traffic_log (job_id, config_id, ip, host, bytes)"
            " VALUES (?, 1, '1.2.3.4', 'destino.com', 53200)",
            (job_id,))
        conn.execute(
            "INSERT INTO traffic_log (job_id, config_id, ip, host, bytes)"
            " VALUES (?, 1, '1.2.3.4', 'ads.destino.com', 2100)",
            (job_id,))

    stats = JobRunner().job_stats(job_id)
    assert stats["traffic_bytes"] == 53200 + 2100

    # el gate resetea a 0 con un check exitoso: la cuenta es de
    # CONSECUTIVOS, no acumulada
    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.checker_max_failures = 2
    runner = JobRunner()
    assert runner._register_checker_failure(handle) is False
    handle.checker_failures = 0  # un ip_score ok paso por el medio
    assert runner._register_checker_failure(handle) is False
    assert not handle.stop.is_set()
