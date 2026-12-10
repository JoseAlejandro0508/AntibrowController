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
from typing import Any, Dict, List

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


def resolve_proxy(template: str, user: str, pass_: str, host: str) -> str:
    """Sustituye placeholders del proveedor; {country}/{session} intactos."""
    out = template.strip()
    out = out.replace("{user}", user or "").replace("{pass}", pass_ or "")
    out = out.replace("{host}", host or "").replace("{ip}", host or "")
    return out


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


def behaviour(row: Any) -> Dict[str, Any]:
    """Fila de config -> parametros de comportamiento del worker."""
    urls = [u for u in json.loads(row["urls"]) if is_http_url(u)]
    if not urls:
        raise ValueError("config sin URLs validas")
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
        "ip_check_proxies": json.loads(row["ip_check_proxies"] or "[]"),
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
