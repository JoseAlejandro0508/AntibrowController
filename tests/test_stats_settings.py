"""Stats: trafico desde routing_log, formatos y pastel SVG. Settings."""

from __future__ import annotations

import pytest

from antibrow_controller.settings import get_all, set_many
from antibrow_controller.stats import (
    format_bytes,
    pie_svg,
    summarize_proxy_traffic,
)


ROUTING_LOG = [
    # dos conexiones al mismo host bajo proxy
    {"host": "destino.com", "decision": "proxy", "bytes_up": 900,
     "bytes_down": 40_000},
    {"host": "destino.com", "decision": "proxy", "bytes_up": 300,
     "bytes_down": 12_000},
    # trafico directo: JAMAS toco el upstream, no cuenta
    {"host": "cdn-otro.net", "decision": "direct", "bytes_up": 500,
     "bytes_down": 999_999},
    # segundo host bajo proxy
    {"host": "ads.destino.com", "decision": "proxy", "bytes_up": 100,
     "bytes_down": 2_000},
    # conexion viva sin bytes aun: ignorada
    {"host": "destino.com", "decision": "proxy", "bytes_up": 0,
     "bytes_down": 0},
]


def test_summarize_solo_cuenta_decision_proxy():
    hosts = summarize_proxy_traffic(ROUTING_LOG)
    assert hosts == {
        "destino.com": 900 + 40_000 + 300 + 12_000,   # 53_200
        "ads.destino.com": 100 + 2_000,                # 2_100
    }
    # el directo con 1MB no aparece ni suma
    assert "cdn-otro.net" not in hosts


def test_summarize_vacio_o_none():
    assert summarize_proxy_traffic([]) == {}
    assert summarize_proxy_traffic(None) == {}


def test_format_bytes():
    assert format_bytes(0) == "0 B"
    assert format_bytes(53_200) == "51.95 KB"   # 53200/1024 exacto
    assert format_bytes(5 * 1048576) == "5.00 MB"
    assert format_bytes(2_100_000_000_000) == "1.91 TB"


def test_views_per_gb_rendimiento_del_proxy():
    from antibrow_controller.stats import views_per_gb

    # sin trafico o sin vistas: no hay promedio
    assert views_per_gb(0, 50) is None
    assert views_per_gb(500_000, 0) is None

    # 100 MB consumidos para 50 vistas validas -> 50 * (1GB/100MB) = 512
    gb = 1024 ** 3
    assert views_per_gb(100 * 1048576, 50) == pytest.approx(512.0)
    # 1 GB exacto con 40 vistas -> 40 vistas por GB
    assert views_per_gb(gb, 40) == pytest.approx(40.0)


def test_pie_svg_sano_con_datos_y_sin_datos():
    svg = pie_svg({"us": 70, "mx": 30}, title="vistas")
    assert svg.startswith("<svg")
    assert "us" in svg and "mx" in svg and "70.0%" in svg
    assert "stroke-dasharray" in svg  # arcos reales, no placeholder
    empty = pie_svg({})
    assert empty.startswith("<svg") and "sin datos" in empty
    assert "</svg>" in empty


def test_settings_get_all_defaults_y_set_many(tmp_db):
    snap = get_all()
    assert snap["checker_proxies"] == []
    assert snap["checker_max_failures"] == 5
    assert snap["max_threads"] == 32

    set_many({"checker_proxies": ["http://u:p@g1:8000", "http://u:p@g2:8000"],
              "checker_max_failures": 3, "max_threads": 8})
    snap = get_all()
    assert snap["checker_proxies"] == ["http://u:p@g1:8000",
                                       "http://u:p@g2:8000"]
    assert snap["checker_max_failures"] == 3
    assert snap["max_threads"] == 8

    # basura numerica cae al default, no revienta
    set_many({"checker_max_failures": "no-es-numero"})
    assert get_all()["checker_max_failures"] == 5
