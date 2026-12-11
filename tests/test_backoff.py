"""Fixes del incidente job #5/#6: backoff del checker + cierre unificado."""

from __future__ import annotations

import threading
import time

from antibrow_controller.runner import (
    JobRunner,
    _JobHandle,
    _checker_backoff,
)
from test_db_runner import _seed  # tests/ esta en sys.path (conftest)


def test_checker_backoff_creciente_con_tope():
    """La leccion del job #5: 10 reintentos instantaneos cabian en UNA
    ventana de cooldown de 60s -> el job se mataba solo. Con el
    backoff, superar 10 vidas exige minutos de caida REAL sostenida
    (la ventana se atraviesa y expira mucho antes)."""
    assert _checker_backoff(1) == 5.0
    assert _checker_backoff(2) == 10.0
    assert _checker_backoff(4) == 20.0
    assert _checker_backoff(6) == 30.0
    assert _checker_backoff(99) == 30.0  # tope
    assert _checker_backoff(0) == 5.0    # defensivo: minimo 5s

    # la suma de las primeras 10 caidas >> cualquier ventana de cooldown
    total = sum(_checker_backoff(n) for n in range(1, 11))
    assert total > 120.0  # 2+ ventanas de 60s: el checker revive antes


def test_worker_exit_unificado_fillers_cierran_el_job(tmp_db):
    """El bug del job #6: los fillers no cerraban el job; si morian
    ultimos, el job quedaba 'stopping' colgado eternamente. Ahora el
    ULTIMO hilo de CUALQUIER tipo cierra."""
    with tmp_db.db() as conn:
        job_id = _seed(conn)

    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.stop.set()  # el escenario real: detencion -> todos mueren -> cierre
    # hilo filler 'muerto' + current thread (worker que sale de ultimo)
    filler = threading.Thread(target=lambda: None)  # nunca arranca: muerto
    filler.start(); filler.join()
    handle.threads.append(filler)
    handle.threads.append(threading.current_thread())

    runner = JobRunner()
    runner._worker_exit(handle, "w1")  # el worker sale, filler ya muerto

    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT status, ended FROM job WHERE id = ?", (job_id,)).fetchone()
    assert row["status"] == "stopped"  # CERRADO (no 'stopping' eterno)
    assert row["ended"] is not None


def test_pool_exit_log_distingue_filler_de_worker(tmp_db):
    with tmp_db.db() as conn:
        job_id = _seed(conn)
    handle = _JobHandle(job_id=job_id, config_id=1, views=10)
    handle.stop.set()
    handle.threads.append(threading.current_thread())
    runner = JobRunner()
    runner._worker_exit(handle, "p7")  # un FILLER sale de ultimo
    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT kind, detail FROM event WHERE job_id = ?"
            " AND kind = 'pool_exit' ORDER BY id DESC LIMIT 1",
            (job_id,)).fetchone()
    assert row["kind"] == "pool_exit"
    assert "llenador" in row["detail"]

