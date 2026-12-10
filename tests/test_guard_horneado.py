"""Guard anti-horneado NodeMaven: user con -country- + plantilla con
{country} = dos country contradictorios al gateway (HTTP 406 medido)."""

from __future__ import annotations

from conftest import CONFIG_FORM


def test_guard_frena_user_horneado_con_country_dinamico(client):
    """El error REAL del usuario: user con -country-gb-region-...
    horneado del dashboard + plantilla con {country} -> el form frena
    con mensaje claro ANTES de guardar una config rota."""
    form = dict(CONFIG_FORM)
    form["proxy_user"] = "user_gmail_com-country-gb-region-england-type-mobile"
    form["proxy_template"] = (
        "http://{user}-country-{country}-sid-{session}-filter-high:{pass}@{host}")
    r = client.post("/config/new", data=form, follow_redirects=True)
    assert r.status_code == 200
    assert b"horneado" in r.data  # el flash explica el conflicto
    # y NO guardó la config rota
    from antibrow_controller.db import db
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM config").fetchone()["c"] == 0


def test_guard_permite_pais_fijo_horneado_sin_dinamico(client):
    """Pais fijo LEGITIMO: user horneado con -country-gb y plantilla
    SIN {country} -> no hay conflicto, el form lo deja pasar."""
    form = dict(CONFIG_FORM)
    form["proxy_user"] = "user_gmail_com-country-gb-region-england-type-mobile"
    form["proxy_template"] = (
        "http://{user}-sid-{session}-filter-high:{pass}@{host}")
    form["countries"] = ""       # sin ruleta: no hay {country} que llenar
    form["country_weights"] = ""
    r = client.post("/config/new", data=form, follow_redirects=True)
    assert r.status_code == 200
    from antibrow_controller.db import db
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM config").fetchone()["c"] == 1


def test_guard_permite_user_base_con_plantilla_dinamica(client):
    """El caso correcto del fix: username base + {country} en plantilla."""
    r = client.post("/config/new", data=dict(CONFIG_FORM),
                    follow_redirects=True)
    assert r.status_code == 200
    from antibrow_controller.db import db
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM config").fetchone()["c"] == 1
