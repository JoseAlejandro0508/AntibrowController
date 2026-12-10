"""Fixtures: DB aislada en tmp para tests de db/runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import antibrow_controller.db as db_mod  # noqa: E402

from antibrow_controller import create_app  # noqa: E402


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "test.sqlite")
    db_mod.init_db()
    return db_mod


# form base para crear configs desde los tests (valida contra el
# procesamiento real del form del controller)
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
    "provider_switch_after": "0",
    "scheduled_at": "", "scripts_pre": "", "scripts_post": "",
    "scroll_target": "", "inject_fbclid": "on", "keep_profiles": "",
    "click_targets": "", "ads_click": "", "ads_host_attr": "",
    "ads_selector": "", "click_prob": "0",
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """App con DB tmp + usuario registrado y logueado."""
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "web.sqlite")
    db_mod.init_db()
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        c.post("/register", data={"username": "op", "password": "x"})
        c.post("/login", data={"username": "op", "password": "x"})
        yield c
