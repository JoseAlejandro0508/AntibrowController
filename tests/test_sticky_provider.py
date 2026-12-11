"""StickyRotationProvider: la semantica del usuario contra el contrato
de ipscore — mantener el que funciona, rotar tras N fallos seguidos."""

from __future__ import annotations

import pytest

from antibrow_controller.ipcheck import StickyRotationProvider

URLS = [
    "http://u:p@gw.dataimpulse.com:823;sessid.{session}",
    "http://u2:p2@gate.nodemaven.com:8080-sid-chk-{session}",
]


def test_el_tag_se_sustituye_y_se_mantiene_mientras_funciona():
    provider = StickyRotationProvider(URLS, rotate_after=3)
    first = provider.next_proxy()
    assert "sessid." in first.url
    assert "{session}" not in first.url  # tag sustituido
    # mientras NO fallen: la entrada NO cambia (sticky)
    provider.report_success()
    second = provider.next_proxy()
    assert second.url == first.url
    assert provider.rotations == 0


def test_uno_o_dos_fallos_no_rotan_el_exito_resetea():
    provider = StickyRotationProvider(URLS, rotate_after=3)
    base = provider.current_url
    provider.report_failure(None)
    provider.report_failure(None)
    assert provider.rotations == 0      # 2 < 3: aguanta
    assert provider.current_url == base
    provider.report_success()          # el fetch volvio a responder
    provider.report_failure(None)
    provider.report_failure(None)
    assert provider.rotations == 0      # el reset por exito conto de cero


def test_tres_fallos_consecutivos_rotan_tag_y_url():
    provider = StickyRotationProvider(URLS, rotate_after=3)
    first = provider.next_proxy().url
    provider.report_failure(None)
    provider.report_failure(None)
    provider.report_failure(None)
    assert provider.rotations == 1
    second = provider.next_proxy().url
    # round-robin: ahora es la URL base 2, con SU tag nuevo
    assert "nodemaven" in second
    assert second != first


def test_rotacion_vuelve_al_principio_y_el_contador_se_limpia():
    provider = StickyRotationProvider(URLS, rotate_after=1)
    provider.report_failure(None)      # umbral 1: rota ya
    assert provider.rotations == 1
    provider.report_failure(None)       # rota otra vez (round-robin)
    provider.report_failure(None)
    assert provider.rotations == 3      # vuelve a la base y sigue
    # tras rotar el contador quedo en 0: un exito mantengo la actual
    provider.report_success()
    assert provider.next_proxy().url == provider.current_url


def test_sin_urls_levienta_claro():
    with pytest.raises(ValueError):
        StickyRotationProvider([], rotate_after=3)


def test_urls_sin_session_quedan_rotativas_puras_tal_cual():
    provider = StickyRotationProvider(["http://u:p@g:1"], rotate_after=5)
    proxy = provider.next_proxy()
    assert proxy.url == "http://u:p@g:1"  # sin marcador: intacta


def test_al_rotar_se_invoca_el_swap_de_session():
    """El hallazgo del usuario: DataImpulse rota por CONEXION, no por
    request — el tunel CONNECT vive en el pool de la session mientras
    nadie la cierre. Al rotar hay que MATAR la session para que la
    entrada SIN {session} tambien renueve su IP."""
    calls = []
    provider = StickyRotationProvider(["http://u:p@g:1"], rotate_after=2)
    provider.set_on_rotate(lambda: calls.append("swap"))
    provider.report_failure(None)
    assert calls == []              # 1 fallo: todavia no rota
    provider.report_failure(None)   # 2: umbral -> rota -> swap
    assert calls == ["swap"]
    assert provider.rotations == 1


def test_swap_que_explota_no_frena_la_rotacion():
    # best-effort: la rotacion (tag/URL) SIEMPRE ocurre
    def boom():
        raise RuntimeError("pool cerrado a medias")

    provider = StickyRotationProvider(
        ["http://u:p@g:1", "http://u:p2@g:2"], rotate_after=1)
    provider.set_on_rotate(boom)
    provider.report_failure(None)
    assert provider.rotations == 1
    assert "g:2" in provider.next_proxy().url  # roto igual


def test_concurrencia_filler_worker_sin_carrera():
    """fillers + worker llaman concurrente: el contador y la rotacion
    viven bajo lock — la semantica no se corrompe."""
    import threading

    provider = StickyRotationProvider(URLS, rotate_after=10)
    seen = []

    def hammer():
        for _ in range(200):
            proxy = provider.next_proxy()
            seen.append(proxy.url)
            if len(seen) % 2 == 0:
                provider.report_failure(None)
            else:
                provider.report_success()

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # sin carreras: o rotaron o no, pero el estado quedo consistente
    assert len(seen) == 800
    assert provider.rotations <= 80  # como mucho 800/10, jamas mas
