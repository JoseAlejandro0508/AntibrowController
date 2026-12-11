"""La huella completa por vista: fingerprint_of + endpoint /views."""

from __future__ import annotations

import json

from antibrow_controller.runner import fingerprint_of

IDENTITY = {
    "profile": "mob-smamsung-s11-a998877",
    "profile_dir": "C:/algo/mob-smamsung-s11-a998877",  # ruido local: FUERA
    "reused": False,                                     # estado: FUERA
    "warnings": ["un warning"],                           # ruido: FUERA
    "conf": "verified",
    "model": "SM-A155F",
    "name": "Galaxy A15",
    "brand": "samsung",
    "soc": "Helio G99",
    "gpu": "Mali-G57 MC2",
    "android": 14,
    "build": "UP1A.231005.007",
    "screen": [360, 800],
    "dpr": 2.75,
    "deviceMemory": 4,
    "cores": 8,
    "ua": "Mozilla/5.0 (Linux; Android 14; SM-A155F) Chrome/131 Mobile",
    "uaMode": "browser",
    "environment": "chrome_facebook",
}


def test_fingerprint_of_toma_lo_fisico_y_tira_el_ruido():
    fp = fingerprint_of(IDENTITY)
    assert fp["model"] == "SM-A155F"
    assert fp["name"] == "Galaxy A15"
    assert fp["brand"] == "samsung"
    assert fp["cores"] == 8
    assert fp["deviceMemory"] == 4
    assert fp["screen"] == [360, 800]
    assert fp["dpr"] == 2.75
    assert fp["android"] == 14
    assert fp["build"] == "UP1A.231005.007"
    assert "Chrome/131" in fp["ua"]
    assert fp["environment"] == "chrome_facebook"
    # el ruido local y de estado NO entra a la huella
    for noisy in ("profile", "profile_dir", "reused", "warnings", "conf"):
        assert noisy not in fp


def test_fingerprint_of_defensivo_con_identity_incompleta():
    fp = fingerprint_of({"model": "X", "environment": "facebook_app"})
    assert fp == {"model": "X", "environment": "facebook_app"}
    assert fingerprint_of({}) == {}


def test_endpoint_views_devuelve_la_huella_parseada(client):
    """view_log con fingerprint JSON -> el endpoint entrega el dict."""
    from test_pool_feeds import _make_config
    from antibrow_controller.db import db
    config_id = _make_config(client)
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO job (config_id, author_id) VALUES (?, 1)",
            (config_id,))
        job_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT INTO view_log (job_id, config_id, domain, ip, country,"
            " ua, profile, environment, fingerprint)"
            " VALUES (?, ?, 'a.com', '1.2.3.4', 'us', 'ua', 'p', 'env', ?)",
            (job_id, config_id,
             json.dumps(fingerprint_of(IDENTITY))))

    r = client.get("/api/job/{0}/views".format(job_id))
    views = r.get_json()["views"]
    assert len(views) == 1
    fp = views[0]["fingerprint"]
    assert isinstance(fp, dict)           # parseado, no string crudo
    assert fp["model"] == "SM-A155F"
    assert fp["deviceMemory"] == 4
