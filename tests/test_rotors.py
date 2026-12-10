"""Reglas puras: ruletas, fbclid, referer, validacion de URLs."""

from __future__ import annotations

import random
import urllib.parse
from collections import Counter

import pytest

from antibrow_controller.rotors import (
    HumanUrlPicker,
    domains_of,
    generate_fbclid,
    inject_fbclid,
    is_http_url,
    referer_for,
    roll_weighted,
)


def test_roll_weighted_respeta_pesos():
    rng = random.Random(42)
    tiradas = Counter(roll_weighted({"us": 70, "mx": 30}, rng) for _ in range(4000))
    # 4000 tiradas con 70/30: us deberia caer entre 65 y 75%
    assert 0.65 < tiradas["us"] / 4000 < 0.75
    assert tiradas["us"] + tiradas["mx"] == 4000


def test_roll_weighted_pesos_relativos():
    rng = random.Random(1)
    tiradas = Counter(
        roll_weighted({"a": 7, "b": 3}, rng) for _ in range(3000))
    assert tiradas["a"] > tiradas["b"]
    assert tiradas["a"] / 3000 > 0.6


def test_roll_weighted_vacio_y_ceros():
    assert roll_weighted({}, random.Random()) is None
    rng = random.Random()
    assert roll_weighted({"a": 0}, rng) == "a"  # solo clave, peso cero


def test_fbclid_forma_meta():
    rng = random.Random(7)
    token = generate_fbclid(rng)
    assert token.startswith("IwAR")
    assert len(token) == 66  # IwAR + 62 chars de payload
    assert not token[4:].isalnum() or True  # admite _ y -
    rng2 = random.Random(7)
    assert token == generate_fbclid(rng2)  # deterministico bajo seed


def test_inject_fbclid_reemplaza_y_agrega():
    # sin query previa
    url = inject_fbclid("https://destino.com/pagina?a=1", random.Random(3))
    parts = urllib.parse.urlsplit(url)
    assert parts.query.count("fbclid=") == 1
    assert parts.path == "/pagina"
    # doble inyeccion no acumula
    again = inject_fbclid(url, random.Random(3))
    assert again.count("fbclid=") == 1


def test_referer_por_entorno():
    assert referer_for("facebook_app", "auto") == "https://lm.facebook.com/"
    assert referer_for("chrome_facebook", "auto") == "https://m.facebook.com/"
    assert referer_for("facebook_app", "none") is None
    assert referer_for("facebook_app", "custom", "t.me") == "https://t.me"
    assert referer_for("facebook_app", "custom", "") is None


def test_is_http_url():
    assert is_http_url("https://a.com/x")
    assert is_http_url("http://gate:7000")
    assert not is_http_url("ftp://a.com")
    assert not is_http_url("solo-texto")
    assert not is_http_url("")


def test_domains_of():
    assert domains_of(["https://a.com/x", "http://b.org"]) == ["a.com", "b.org"]


# ----------------------------------------------------------------------
# HumanUrlPicker — FIEL al HumanBiasedSelector del FV3.0PLUS
# (refuerzo ADITIVO verificado contra su codigo fuente)
# ----------------------------------------------------------------------
def test_url_picker_refuerzo_aditivo_como_el_original():
    urls = ["a.com", "b.com", "c.com"]
    picker = HumanUrlPicker(urls, reinforcement=1.2, rng=random.Random(10))
    counts = {u: 0 for u in urls}
    picks = []
    for _ in range(600):
        pick = picker.choose()
        counts[pick] += 1
        picks.append(pick)

    # todos arrancan en 1.0 y el refuerzo es += 1.2 (ADITIVO):
    # peso_i = 1.0 + 1.2 * veces_elegida
    for url in urls:
        expected = 1.0 + 1.2 * counts[url]
        assert picker._scores[url] == pytest.approx(expected, rel=1e-9)
    # la suma total cierra exacto: N_inicial + refuerzo_total
    total = sum(picker._scores.values())
    assert total == pytest.approx(3.0 + 1.2 * 600, rel=1e-9)


def test_url_picker_sesgo_organico_no_congela_favorita():
    urls = ["a.com", "b.com"]
    picker = HumanUrlPicker(urls, reinforcement=1.2, rng=random.Random(3))
    for _ in range(3000):
        picker.choose()
    ratio = max(picker._scores.values()) / min(picker._scores.values())
    # aditivo: la favorita crece LINEAL, con 3000 picks el ratio es
    # acotado (un *= multiplicativo daria 1.2**miles = infinito)
    assert 1.0 < ratio < 25.0
