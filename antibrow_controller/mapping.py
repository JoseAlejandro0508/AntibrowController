"""Fila de config (DB) -> parametros del nucleo antibrow_mobile.

Regla de oro: {user} {pass} {host} son placeholders DEL PROVEEDOR que
vos escribis en la plantilla y el CONTROLLER resuelve con los campos
del form. ``{country}`` y ``{session}`` pasan INTACTOS al nucleo:
los resuelve ``new_session(country=...)`` POR SESION — el controller
no sabe nada de rotacion de IPs.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import SCRIPTS_DIR
from .rotors import domains_of, is_http_url


# ----------------------------------------------------------------------
# helpers de parseo de form -> columnas
# ----------------------------------------------------------------------
def csv_list(raw: str) -> List[str]:
    """CSV -> lista limpia (vacias y repetidas fuera)."""
    out = []
    for chunk in (raw or "").replace("\n", ",").split(","):
        item = chunk.strip()
        if item and item not in out:
            out.append(item)
    return out


def parse_countries(codes_csv: str, weights_raw: str) -> Dict[str, float]:
    """Codigos CSV + pesos -> dict {codigo: peso}.

    weights_raw: "us:70,mx:30" (o vacio -> peso uniforme).
    Un codigo 'all' pasa tal cual (el proveedor decide que significa).
    """
    weights: Dict[str, float] = {}
    override = {}
    for pair in csv_list(weights_raw):
        if ":" in pair:
            code, _, val = pair.partition(":")
            try:
                override[code.strip()] = float(val)
            except ValueError:
                continue
    codes = csv_list(codes_csv)
    for code in codes:
        weights[code] = override.get(code, 100.0 / max(1, len(codes)))
    return weights


def _normalize_proxy_url(resolved: str) -> str:
    """Formato Host:Port de NodeMaven -> URL de protocolo.

    La doc de NodeMaven documenta dos formatos con los mismos 4 valores:
    ``host:port:username:password`` y ``http://username:password@host:port``.
    El nucleo y el controller usan el SEGUNDO; si el usuario pega el
    primero, se convierte aca — idempotente, y si no matchea el patron
    (host con puerto numerico + username + password) se devuelve tal
    cual para que el launch de su error claro de siempre.

    Limitacion documentada: user/pass CON dos puntos internos no se
    cubren (NodeMaven no los usa — sus parametros van con guiones).
    """
    raw = (resolved or "").strip()
    if "://" in raw:
        return raw  # ya es URL
    try:
        username_part, password = raw.rsplit(":", 1)
        host, port, username = username_part.split(":", 2)
    except ValueError:
        return raw  # no son 4 partes: no es formato host:port
    if not (host and port.isdigit() and username):
        return raw  # patron no convencible: que lo valide el launch
    return "http://{0}:{1}@{2}:{3}".format(username, password, host, port)


def resolve_proxy(template: str, user: str, pass_: str, host: str) -> str:
    """Sustituye placeholders del proveedor; {country}/{session} intactos.

    Acepta plantillas en URL (http://...@...) o en formato Host:Port
    de NodeMaven (gate:port:user-...:pass) — este ultimo se normaliza
    a URL al final (idempotente).
    """
    out = template.strip()
    out = out.replace("{user}", user or "").replace("{pass}", pass_ or "")
    out = out.replace("{host}", host or "").replace("{ip}", host or "")
    return _normalize_proxy_url(out)


# ----------------------------------------------------------------------
# fila DB -> kwargs del nucleo
# ----------------------------------------------------------------------
def core_kwargs(row: Any) -> Dict[str, Any]:
    """Fila de config -> kwargs listos para MobileAntiBrow(**kwargs).

    El dominio del ip_endpoint entra a allow_domains SIEMPRE que haya
    ruteo: el check de IP tiene que salir por el proxy, sino mediriamos
    la IP real del host y no la de la sesion (bug silencioso del que no
    se entera nadie hasta que Meta bannea el rango).
    """
    allow = json.loads(row["allow_domains"] or "[]")
    blocked = json.loads(row["blocked_patterns"] or "[]")

    ip_host = urllib.parse.urlsplit(row["ip_endpoint"]).netloc
    proxy = resolve_proxy(row["proxy_template"], row["proxy_user"],
                         row["proxy_pass"], row["proxy_host"])
    if allow and ip_host and ip_host not in allow:
        allow = allow + [ip_host]

    return {
        "proxy": proxy or None,
        "env_probabilities": json.loads(row["env_probabilities"]),
        "referer": None,  # el runner lo pasa por goto (por entorno)
        "headless": bool(row["headless"]),
        "real_fingerprint": bool(row["real_fingerprint"]),
        "geo_probe": bool(row["geo_probe"]),
        "allow_domains": allow,
        "blocked_patterns": blocked,
    }


def make_solo_first_party(parties: List[str]) -> Callable[..., Optional[bool]]:
    """``on_request`` del nucleo: aborta toda request NO first-party.

    Fiel a ``examples/firewallTest.py`` del nucleo (verificado contra
    su codigo, semantica exacta):

    * match de host EXACTO o sufijo con punto (``host == p`` o
      ``host.endswith("." + p)``) — JAMAS substring: un host creado
      para colar (``party.com.evil.net``) NO pasa. Diferencia clave
      con ``allow_domains`` (substring): este guard decide EXISTENCIA
      pre-red, no ruteo.
    * hosts sin hostname (``about:``, ``data:``, ``blob:``) -> ``None``
      (ni tocar).
    * party -> ``None`` (sigue normal; ``blocked_patterns`` ya corrio
      ANTES en el orden del handler del firewall del nucleo).
    * tercero -> ``route.abort("blockedbyclient")`` + ``True``: cero
      bytes, y el ``load`` de la pagina llega determinista (sin
      header-bidding colgado — medido en el nucleo).
    """
    allowed = sorted({str(p).lower().strip() for p in parties
                      if str(p).strip()})

    def on_request(route, request) -> Optional[bool]:
        host = (urllib.parse.urlsplit(request.url).hostname or "").lower()
        if not host:
            return None  # about:, data:, blob: — ni tocar
        if any(host == p or host.endswith("." + p) for p in allowed):
            return None  # first-party: sigue normal
        route.abort("blockedbyclient")  # terceros: fuera, cero trafico
        return True

    return on_request


def behaviour(row: Any) -> Dict[str, Any]:
    """Fila de config -> parametros de comportamiento del worker."""
    urls = [u for u in json.loads(row["urls"]) if is_http_url(u)]
    if not urls:
        raise ValueError("config sin URLs validas")

    # proveedores: JSON de extras + el clasico como item 0 (compat:
    # configs creadas antes del multi-proveedor siguen igual)
    providers = [
        {
            "proxy": resolve_proxy(
                row["proxy_template"], row["proxy_user"],
                row["proxy_pass"], row["proxy_host"]),
            "label": row["proxy_host"] or "proveedor-1",
        }
    ]
    for extra in json.loads(row["proxy_providers"] or "[]"):
        proxy = resolve_proxy(
            extra.get("template", ""), extra.get("user", ""),
            extra.get("pass", ""), extra.get("host", ""))
        if proxy:
            providers.append({
                "proxy": proxy,
                "label": extra.get("host", "") or
                    "proveedor-{0}".format(len(providers) + 1),
            })

    return {
        "urls": urls,
        "views": int(row["views"]),
        "time_sleep": float(row["time_sleep"]),
        "time_jitter": float(row["time_jitter"]),
        "pause": float(row["pause"]),
        "countries": json.loads(row["countries"] or "{}"),
        "referer_mode": row["referer_mode"],
        "custom_referer": row["custom_referer"] or "",
        "ip_endpoint": row["ip_endpoint"],
        "ip_reuse_days": int(row["ip_reuse_days"]),
        "keep_profiles": bool(row["keep_profiles"]),
        # ip check (score de riesgo)
        "ip_check_enabled": bool(row["ip_check_enabled"]),
        "ip_check_max_score": float(row["ip_check_max_score"]),
        # solo first-party (guard del nucleo)
        "sfp_enabled": bool(row["sfp_enabled"]),
        "sfp_domains": json.loads(row["sfp_domains"] or "[]"),
        # multi-proveedor con failover por IPs repetidas
        "providers": providers,
        "provider_switch_after": int(row["provider_switch_after"] or 0),
        # banco de sesiones (pool de checkers)
        "pool_enabled": bool(row["pool_enabled"]),
        "pool_threads": max(1, int(row["pool_threads"] or 2)),
        "pool_consume": bool(row["pool_consume"]),
        "inject_fbclid": bool(row["inject_fbclid"]),
        "scroll_target": (row["scroll_target"] or "").strip(),
        "scripts_pre": json.loads(row["scripts_pre"] or "[]"),
        "scripts_post": json.loads(row["scripts_post"] or "[]"),
        "click_targets": json.loads(row["click_targets"] or "[]"),
        "ads_click": bool(row["ads_click"]),
        "ads_host_attr": (row["ads_host_attr"] or "").strip(),
        "ads_selector": (row["ads_selector"] or "").strip(),
        "click_prob": float(row["click_prob"]),
        "domains": list(dict.fromkeys(domains_of(urls))),
    }


def resolve_session_proxy(template: str, country: Optional[str],
                           sid: str) -> str:
    """Sustituye {country}/{session} de la plantilla RESUELTA.

    Misma semantica que el nucleo (verificado contra engine.py): el
    pre-check de requests arma la URL EXACTA que usara
    ``new_session(country=X, session_id=sid)`` — por eso la IP que el
    probe ve es la misma que el navegador usara (pinneo por sid).
    """
    out = template
    if "{session}" in out:
        out = out.replace("{session}", sid)
    if "{country}" in out and country:
        out = out.replace("{country}", str(country))
    return out


def script_path(name: str) -> Path:
    """Nombre -> ruta del .js (sin recursion ni rutas absolutas)."""
    safe = Path(name).name
    return SCRIPTS_DIR / "{0}.js".format(safe)


def read_script(name: str) -> str:
    path = script_path(name)
    return path.read_text(encoding="utf-8")


__all__ = [
    "csv_list",
    "parse_countries",
    "resolve_proxy",
    "core_kwargs",
    "behaviour",
    "script_path",
    "read_script",
]
