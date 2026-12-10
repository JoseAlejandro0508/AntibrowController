"""Mapping: placeholders del proxy, paises, allow_domains y behaviour."""

from __future__ import annotations

import json

import pytest

from antibrow_controller.mapping import (
    behaviour,
    core_kwargs,
    csv_list,
    parse_countries,
    resolve_proxy,
)


def make_row(**overrides) -> dict:
    row = {
        "proxy_template": "http://{user}-country-{country}-session-{session}:{pass}@{host}",
        "proxy_user": "u1",
        "proxy_pass": "p1",
        "proxy_host": "gate.proveedor.com:7000",
        "env_probabilities": json.dumps({"facebook_app": 85, "chrome_facebook": 15}),
        "headless": 0,
        "real_fingerprint": 0,
        "geo_probe": 1,
        "allow_domains": json.dumps(["destino.com"]),
        "blocked_patterns": json.dumps(["doubleclick.net"]),
        "ip_endpoint": "https://api.ipify.org/?format=json",
        "urls": json.dumps(["https://destino.com/post/1", "https://destino.com/post/2"]),
        "views": 5,
        "time_sleep": 30,
        "time_jitter": 20,
        "pause": 5,
        "countries": json.dumps({"us": 70, "mx": 30}),
        "referer_mode": "auto",
        "custom_referer": "",
        "ip_reuse_days": 2,
        "keep_profiles": 0,
        "ip_check_enabled": 1,
        "ip_check_max_score": 30,
        "scheduled_at": "",
        "inject_fbclid": 1,
        "scroll_target": "#countdown",
        "scripts_pre": json.dumps([]),
        "scripts_post": json.dumps([]),
        "click_targets": json.dumps(["#next"]),
        "ads_click": 1,
        "ads_host_attr": "ads",
        "ads_selector": ".ad-unit",
        "click_prob": 50,
    }
    row.update(overrides)
    return row


def test_resolve_proxy_solo_placeholders_proveedor():
    out = resolve_proxy(
        "http://{user}-country-{country}-session-{session}:{pass}@{host}",
        "miuser", "mipass", "gate.decodo.com:7000")
    assert out == ("http://miuser-country-{country}-session-{session}"
                   ":mipass@gate.decodo.com:7000")
    # CRITICO: {country} y {session} pasan intactos al nucleo
    assert "{country}" in out and "{session}" in out


def test_resolve_proxy_ip_alias():
    out = resolve_proxy("http://{user}:{pass}@{ip}", "u", "p", "1.2.3.4:8080")
    assert out == "http://u:p@1.2.3.4:8080"


def test_csv_list_limpia_y_deduplica():
    assert csv_list("a.com, b.com,, a.com\n c.com") == ["a.com", "b.com", "c.com"]
    assert csv_list("") == []


def test_parse_countries_pesos():
    out = parse_countries("us, mx", "us:70, mx:30")
    assert out == {"us": 70.0, "mx": 30.0}
    # sin pesos explicitos: uniforme
    assert parse_countries("us, mx", "") == {"us": 50.0, "mx": 50.0}
    assert parse_countries("", "") == {}


def test_core_kwargs_agrega_ip_endpoint_a_allow():
    kwargs = core_kwargs(make_row())
    assert kwargs["allow_domains"] == ["destino.com", "api.ipify.org"]
    assert kwargs["proxy"].startswith("http://u1-country-")
    assert kwargs["env_probabilities"]["facebook_app"] == 85
    assert kwargs["blocked_patterns"] == ["doubleclick.net"]
    assert kwargs["referer"] is None  # el runner lo pasa por goto


def test_core_kwargs_sin_allow_no_toca_lista():
    kwargs = core_kwargs(make_row(allow_domains=json.dumps([])))
    assert kwargs["allow_domains"] == []


def test_behaviour_requiere_urls_validas():
    with pytest.raises(ValueError):
        behaviour(make_row(urls=json.dumps(["no-es-url"])))
    params = behaviour(make_row())
    assert params["views"] == 5
    assert params["domains"] == ["destino.com"]
    assert params["countries"] == {"us": 70, "mx": 30}
    assert params["ip_check_enabled"] is True
    assert params["ip_check_max_score"] == 30
