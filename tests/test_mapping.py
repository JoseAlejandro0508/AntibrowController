"""Mapping: placeholders del proxy, paises, allow_domains y behaviour."""

from __future__ import annotations

import json

import pytest

from antibrow_controller.mapping import (
    behaviour,
    core_kwargs,
    csv_list,
    make_solo_first_party,
    parse_countries,
    resolve_proxy,
    resolve_session_proxy,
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
        "sfp_enabled": 0,
        "sfp_domains": json.dumps(["redirect-destino.com"]),
        "proxy_providers": json.dumps([
            {"template": "http://{user}-country-{country}:{pass}@{host}",
             "user": "u2", "pass": "p2", "host": "gw.otro.com:8000"},
        ]),
        "provider_switch_after": 3,
        "pool_enabled": 1,
        "pool_threads": 3,
        "pool_consume": 1,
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


# ----------------------------------------------------------------------
# normalizacion: formato Host:Port de NodeMaven -> URL
# ----------------------------------------------------------------------
def test_nodemaven_host_port_se_normaliza_a_url():
    # formato doc: gate:port:USERNAME-parametros:PASSWORD
    out = resolve_proxy(
        "gate.nodemaven.com:8080:{user}-country-{country}-sid-{session}"
        "-filter-medium:{pass}",
        "MINODE", "CLAVE", "")  # host va pegado en el template, sin placeholder
    assert out == ("http://MINODE-country-{country}-sid-{session}"
                   "-filter-medium:CLAVE@gate.nodemaven.com:8080")
    # los placeholders del nucleo siguen intactos
    assert "{country}" in out and "{session}" in out


def test_nodemaven_host_port_con_placeholders_de_4_campos():
    out = resolve_proxy(
        "{host}:8080:{user}-country-{country}-sid-{session}:{pass}",
        "MINODE", "CLAVE", "gate.nodemaven.com")
    assert out == ("http://MINODE-country-{country}-sid-{session}"
                   ":CLAVE@gate.nodemaven.com:8080")


def test_urls_ya_en_formato_url_quedan_iguales():
    # sin placeholders: sustitucion no toca nada
    assert resolve_proxy("http://u:p@g:1", "u", "p", "g:1") == "http://u:p@g:1"
    assert resolve_proxy("socks5://u:p@h:1080", "u", "p", "h") == \
        "socks5://u:p@h:1080"
    # con placeholders: se sustituyen y el formato URL se conserva
    assert resolve_proxy("http://{user}:{pass}@{host}", "u", "p", "g:1") == \
        "http://u:p@g:1"


def test_patron_no_convencible_pasa_tal_cual():
    # sin puerto numerico o sin 4 partes: el launch dara el error claro
    assert resolve_proxy("no-soy-un-proxy", "u", "p", "h") == "no-soy-un-proxy"
    assert resolve_proxy("g:abc:u:p", "u", "p", "h") == "g:abc:u:p"
    assert resolve_proxy("gate:8080:solo-user", "u", "p", "h") == \
        "gate:8080:solo-user"


def test_password_vacia_en_host_port_los_cubre():
    out = resolve_proxy("gate.nodemaven.com:8080:USER:", "", "", "")
    assert out == "http://USER:@gate.nodemaven.com:8080"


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
    assert params["sfp_domains"] == ["redirect-destino.com"]


# ----------------------------------------------------------------------
# multi-proveedor: array resuelto (clasico = item 0) + failover
# ----------------------------------------------------------------------
def test_behaviour_providers_clasico_mas_extras():
    params = behaviour(make_row())
    # item 0 = el clasico (proxy de las columnas de siempre)
    assert params["providers"][0]["proxy"] == (
        "http://u1-country-{country}-session-{session}:p1"
        "@gate.proveedor.com:7000")
    assert params["providers"][0]["label"] == "gate.proveedor.com:7000"
    # item 1 = el extra del JSON, con SUS credenciales resueltas
    assert params["providers"][1]["proxy"] == (
        "http://u2-country-{country}:p2@gw.otro.com:8000")
    assert params["providers"][1]["label"] == "gw.otro.com:8000"
    assert params["provider_switch_after"] == 3


def test_behaviour_providers_compat_sin_json():
    """Configs creadas antes del multi-proveedor: array de UNO."""
    params = behaviour(make_row(proxy_providers="[]",
                                provider_switch_after=0))
    assert len(params["providers"]) == 1
    assert params["providers"][0]["proxy"].startswith("http://u1-")
    assert params["provider_switch_after"] == 0


# ----------------------------------------------------------------------
# resolve_session_proxy: la URL EXACTA que usara new_session(country, sid)
# ----------------------------------------------------------------------
def test_resolve_session_proxy_sustituye_y_deja_igual_al_nucleo():
    template = ("http://u1-country-{country}-session-{session}:p1"
                "@gate.proveedor.com:7000")
    out = resolve_session_proxy(template, "mx", "abc123def456")
    assert out == ("http://u1-country-mx-session-abc123def456:p1"
                   "@gate.proveedor.com:7000")


def test_resolve_session_proxy_sin_placeholders():
    out = resolve_session_proxy("http://u:p@g:1", "us", "sid1")
    assert out == "http://u:p@g:1"


def test_resolve_session_proxy_country_vacio_no_toca():
    template = "http://u-country-{country}-session-{session}:p@g:1"
    out = resolve_session_proxy(template, None, "mitsid")
    assert "{country}" in out          # sin pais: el launch frene despues
    assert "session-mitsid" in out     # el sid si se sustituyo


# ----------------------------------------------------------------------
# solo first-party — semantica EXACTA de examples/firewallTest.py
# ----------------------------------------------------------------------
class _FakeRoute:
    def __init__(self):
        self.aborted = None

    def abort(self, reason):
        self.aborted = reason


def _req(url):
    class R:
        pass
    r = R()
    r.url = url
    return r


def test_sfp_match_exacto_y_sufijo():
    guard = make_solo_first_party(["destino.com", "CDN.Destino.com "])

    # party exacta y subdominios: siguen normal (None)
    assert guard(_FakeRoute(), _req("https://destino.com/pagina")) is None
    assert guard(_FakeRoute(), _req("https://www.destino.com/x")) is None
    assert guard(_FakeRoute(), _req("https://cdn.destino.com/a.js")) is None

    # tercero: abort + True (manejado)
    route = _FakeRoute()
    assert guard(route, _req("https://doubleclick.net/ad")) is True
    assert route.aborted == "blockedbyclient"


def test_sfp_nunca_substring():
    """La diferencia clave con allow_domains: un host creado para colar
    (party.com.evil.net) NO pasa el guard."""
    guard = make_solo_first_party(["destino.com"])
    route = _FakeRoute()
    assert guard(route, _req("https://destino.com.evil.net/x")) is True
    assert route.aborted == "blockedbyclient"


def test_sfp_hosts_sin_hostname_ni_tocar():
    guard = make_solo_first_party(["destino.com"])
    assert guard(_FakeRoute(), _req("about:blank")) is None
    assert guard(_FakeRoute(), _req("data:text/html,hola")) is None


def test_sfp_parties_vacias_abortan_todo_lo_con_host():
    guard = make_solo_first_party(["  "])
    route = _FakeRoute()
    assert guard(route, _req("https://destino.com/x")) is True
    assert route.aborted == "blockedbyclient"
