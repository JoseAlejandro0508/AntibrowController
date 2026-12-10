"""Render real de las paginas: cada template rediseñado debe dibujarse.

Con el test client de Flask (con sesion y usuario sembrados) pedimos
cada ruta de la UI y exigimos 200 + contenido clave. Un template que
revienta en Jinja falla aca antes que en el navegador.
"""

from __future__ import annotations

import pytest

from antibrow_controller import create_app
import antibrow_controller.db as db_mod


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "web.sqlite")
    db_mod.init_db()
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        c.post("/register", data={"username": "op", "password": "x"})
        c.post("/login", data={"username": "op", "password": "x"})
        yield c


CONFIG_FORM = {
    "name": "perfil-uno",
    "urls": "https://destino.com/a\nhttps://destino.com/b",
    "views": "5", "threads": "1",
    "time_sleep": "30", "time_jitter": "20", "pause": "5",
    "proxy_template": "http://{user}-country-{country}-session-{session}:{pass}@{host}",
    "proxy_user": "u", "proxy_pass": "p", "proxy_host": "g:1",
    "countries": "us,mx", "country_weights": "us:70,mx:30",
    "env_facebook_app": "85", "env_chrome_facebook": "15",
    "referer_mode": "auto", "custom_referer": "",
    "headless": "", "real_fingerprint": "", "geo_probe": "on",
    "allow_domains": "destino.com", "blocked_patterns": "",
    "ip_endpoint": "https://api.ipify.org/?format=json",
    "ip_check_enabled": "on", "ip_check_max_score": "30",
    "sfp_enabled": "on", "sfp_domains": "redirect-destino.com",
    "scheduled_at": "", "scripts_pre": "", "scripts_post": "",
    "scroll_target": "", "inject_fbclid": "on", "keep_profiles": "",
    "click_targets": "", "ads_click": "", "ads_host_attr": "",
    "ads_selector": "", "click_prob": "0",
}


def _make_config(client) -> int:
    resp = client.post("/config/new", data=CONFIG_FORM, follow_redirects=True)
    assert resp.status_code == 200
    from antibrow_controller.db import db
    with db() as conn:
        return conn.execute("SELECT id FROM config").fetchone()["id"]


def test_dashboard_empty_y_con_config(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"Panel de operaciones" in r.data
    assert b"Todav" in r.data or b"configuraciones" in r.data

    _make_config(client)
    r = client.get("/")
    assert b"perfil-uno" in r.data
    assert b"Lanzar" in r.data


def test_config_new_form_render(client):
    r = client.get("/config/new")
    assert r.status_code == 200
    for marker in (b"01", b"OBJETIVO", b"PROXY", b"IP CHECK", b"CLICKS",
                   b"datetime-local", b"Solo first-party", b"sfp_domains"):
        assert marker in r.data


def test_config_edit_render(client):
    config_id = _make_config(client)
    r = client.get("/config/{0}/edit".format(config_id))
    assert r.status_code == 200
    assert b"perfil-uno" in r.data
    assert b"https://destino.com/a" in r.data  # textarea repoblada


def test_settings_render_y_post(client):
    r = client.get("/settings")
    assert r.status_code == 200
    assert b"CHECKER" in r.data

    r = client.post("/settings", data={
        "checker_proxies": "http://u:p@g1:8000, http://u:p@g2:8000",
        "checker_max_failures": "7", "max_threads": "16",
        "ip_endpoint": "https://api.ipify.org/?format=json",
    }, follow_redirects=True)
    assert r.status_code == 200
    from antibrow_controller import settings as gs
    snap = gs.get_all()
    assert snap["checker_proxies"] == ["http://u:p@g1:8000", "http://u:p@g2:8000"]
    assert snap["checker_max_failures"] == 7
    assert snap["max_threads"] == 16


def test_stats_pages_y_pies(client):
    config_id = _make_config(client)
    for path in ("/stats", "/config/{0}/stats".format(config_id)):
        r = client.get(path)
        assert r.status_code == 200

    r = client.get("/api/config/{0}/pie.svg".format(config_id))
    assert r.status_code == 200
    assert r.mimetype == "image/svg+xml"
    assert b"sin datos" in r.data  # sin vistas todavia

    r = client.get("/api/stats/pie.svg?mode=traffic")
    assert r.status_code == 200
    assert r.mimetype == "image/svg+xml"


def test_login_gate_para_usuarios_sin_sesion(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "anon.sqlite")
    db_mod.init_db()
    app = create_app()
    with app.test_client() as anon:
        r = anon.get("/", follow_redirects=False)
        assert r.status_code == 302  # login_required manda al login
        r = anon.get("/login")
        assert b"Ingresar" in r.data
