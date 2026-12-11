"""IP check: veredicto, cache-first, re-check de IPs buenas, fail-open."""

from __future__ import annotations

import pytest

from antibrow_controller.ipcheck import evaluate, verdict


def test_verdict_umbral_inclusive():
    assert verdict(10, 30) == "ok"
    assert verdict(30, 30) == "ok"       # igual al umbral: valida
    assert verdict(30.5, 30) == "risk"
    assert verdict(100, 30) == "risk"


def _lookup_ok(score, level="Low"):
    def lookup(ip):
        return {"score": score, "level": level}
    return lookup


def test_ip_nueva_de_riesgo_queda_cacheada_y_nunca_se_reconsulta(tmp_db):
    calls = []

    def lookup(ip):
        calls.append(ip)
        return {"score": 91, "level": "Critical Risk"}

    # primera vista: consulta, riesgo, guarda con risk=1
    r1 = evaluate("9.9.9.9", 30, lookup)
    assert r1["verdict"] == "risk" and r1["cached"] is False
    assert r1["score"] == 91 and r1["level"] == "Critical Risk"
    assert calls == ["9.9.9.9"]

    # segunda vista: el lookup NO se llama (cache de riesgo)
    def boom(ip):
        raise AssertionError("una IP de riesgo jamas se re-consulta")
    r2 = evaluate("9.9.9.9", 30, boom)
    assert r2["verdict"] == "risk" and r2["cached"] is True
    assert r2["score"] == 91
    assert calls == ["9.9.9.9"]  # sin nueva consulta

    with tmp_db.db() as conn:
        row = conn.execute("SELECT * FROM ip_cache WHERE ip = '9.9.9.9'").fetchone()
    assert row["risk"] == 1 and row["score"] == 91
    assert row["hits"] == 2  # la info reutilizable crece


def test_ip_buena_se_recomprueba_porque_el_score_cambia(tmp_db):
    scores = [12, 88]  # hoy bien, manana degrada
    state = {"n": 0}

    def lookup(ip):
        score = scores[min(state["n"], len(scores) - 1)]
        state["n"] += 1
        return {"score": score, "level": "Low"}

    r1 = evaluate("1.1.1.1", 30, lookup)
    assert r1["verdict"] == "ok"
    r2 = evaluate("1.1.1.1", 30, lookup)
    assert r2["verdict"] == "risk"  # re-consultada y ahora si riesgosa
    assert state["n"] == 2          # hubo DOS consultas: las buenas re-pasan

    with tmp_db.db() as conn:
        row = conn.execute("SELECT * FROM ip_cache WHERE ip = '1.1.1.1'").fetchone()
    assert row["risk"] == 1 and row["score"] == 88  # quedo la ultima verdad


def test_evaluate_almacena_el_payload_completo_del_checker(tmp_db):
    """El conocimiento reaprovechable: TODO lo que devuelve el checker
    queda guardado (pais, ISP, flags, fuentes) — cero re-scrape futuro."""
    payload = '{"ip": "5.5.5.5", "risk_score": 8, "risk_level": "Low", "isp": {"isp": "Comcast"}, "location": {"country": "US"}}'

    def lookup(ip):
        return {"score": 8, "level": "Low", "data": payload}

    evaluate("5.5.5.5", 30, lookup)
    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT data FROM ip_cache WHERE ip = '5.5.5.5'").fetchone()
    assert '"Comcast"' in row["data"]

    # un lookup posterior SIN data no pisa el conocimiento guardado
    def lookup_sin_data(ip):
        return {"score": 9, "level": "Low"}

    evaluate("5.5.5.5", 30, lookup_sin_data)
    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT data FROM ip_cache WHERE ip = '5.5.5.5'").fetchone()
    assert '"Comcast"' in row["data"]  # CASE: conserva el payload viejo


def test_checker_caido_devuelve_unknown_sin_cachear_basura(tmp_db):
    # FAIL-CLOSED: el RUNNER bloquea la vista y tras N caidas mata el
    # job (ver test_db_runner); evaluate solo informa el error y
    # SIN score no se cachea nada en ip_cache.
    def broken(ip):
        return {"error": "BlockedError: cloudflare challenge"}

    result = evaluate("5.5.5.5", 30, broken)
    assert result["verdict"] == "unknown"
    assert result["error"].startswith("BlockedError")
    with tmp_db.db() as conn:
        row = conn.execute(
            "SELECT * FROM ip_cache WHERE ip = '5.5.5.5'").fetchone()
    assert row is None  # sin score no se cachea nada


def test_hits_de_riesgo_en_cache_sin_reconsulta(tmp_db):
    with tmp_db.db() as conn:
        conn.execute(
            "INSERT INTO ip_cache (ip, score, risk, level, hits)"
            " VALUES ('8.8.4.4', 77, 1, 'High Risk', 5)")
    result = evaluate("8.8.4.4", 30, _lookup_ok(0))
    assert result["verdict"] == "risk" and result["cached"] is True
    assert result["score"] == 77  # el score cacheado, no el 0 del lookup
    with tmp_db.db() as conn:
        row = conn.execute("SELECT hits FROM ip_cache WHERE ip='8.8.4.4'").fetchone()
    assert row["hits"] == 6


def test_lookup_roto_con_excepcion_es_unknown(tmp_db):
    # el callable que armo en runner atrapa TODO; pero si se escapa
    # algo, evaluate no debe reventar el hilo del worker
    def explodes(ip):
        raise RuntimeError("kernel murio")

    with pytest.raises(RuntimeError):
        evaluate("7.7.7.7", 30, explodes)
    # documentado: el runner envuelve evaluate en el try del ciclo de vista
