"""Puerto al checker de IPs (libreria ipscore de ../IpCheckerApi) + cache.

Flujo, decidido con el usuario:

    PRE-CHECK (requests, SIN navegador — la IP la pinea el sid del
    proxy, no el navegador):
      probe de IP (~2s) -> gate de score (cache-first) -> si ok:
      el navegador arranca con ``session_id=ese_sid`` y sale por LA
      MISMA IP.

    VERIFICACION POST-LAUNCH (dentro de la sesion real): ambos
    proveedores reemplazan IPs caidas SIN avisar (verificado en sus
    docs) -> el navegador confirma su IP real; si difiere de la
    pre-aprobada, la nueva se EVALUA IN-SITU (nunca una vista navega
    con una IP de estado desconocido).

    +-- ip_cache con risk=1?  --> RIESGO conocido: skip SIN consultar
    |                            (gratis: "riesgo siempre va a ser riesgo")
    +-- consultar ipscore -----> score 0-100 -> guardar TODO el payload
      |        |                 (info reaprovechable, cero re-scrape)
      |        +-- score <= umbral -> OK, flujo normal (se re-comprueba
      |        |                    con el tiempo: el score cambia)
      |        +-- score > umbral -> RIESGO: guardada con risk=1 y esa
      |                                IP jamas vuelve a consultarse
      v
    checker caido/bloqueado -> unknown: FAIL-CLOSED (la vista se
    bloquea; N caidas consecutivas paran TODO el job)

``evaluate()`` es pura dado un ``lookup``: los tests corren sin red.
"""

from __future__ import annotations

import urllib.parse
from typing import Any, Callable, Dict, Optional

import requests as _requests

from .db import db


def verdict(score: float, max_score: float) -> str:
    """score <= umbral -> ok (mas bajo que el limite del perfil)."""
    return "ok" if score <= max_score else "risk"


def extract_ip(payload: str) -> Optional[str]:
    """IP desde el body de un endpoint de IP (ipify y derivados)."""
    import json as _json
    try:
        data = _json.loads(payload)
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict):
        if isinstance(data.get("ip"), str):
            return data["ip"]
        proxy = data.get("proxy")
        if isinstance(proxy, dict) and isinstance(proxy.get("ip"), str):
            return proxy["ip"]
    return None


def probe_exit_ip(proxy_url: str, ip_endpoint: str,
                  timeout: float = 15.0) -> Optional[str]:
    """IP de salida del proxy por requests — SIN navegador (~2s).

    UserInfo con caracteres especiales (; de DataImpulse) va quoted:
    medido en vivo contra ambos gateways (HTTP 200). Falla cualquier
    cosa (auth, red, timeout) -> None: el caller decide fail-closed.
    """
    try:
        parts = urllib.parse.urlsplit(proxy_url)
        quoted = parts._replace(netloc="{0}:{1}@{2}".format(
            urllib.parse.quote(parts.username or "", safe=""),
            urllib.parse.quote(parts.password or "", safe=""),
            parts.netloc.split("@")[-1])).geturl()
        response = _requests.get(
            ip_endpoint, proxies={"http": quoted, "https": quoted},
            timeout=timeout)
        return extract_ip(response.text)
    except Exception:
        return None


def evaluate(ip: str, max_score: float, lookup: Callable[[str], Dict[str, Any]]
             ) -> Dict[str, Any]:
    """Cache-first + consulta + upsert. Devuelve dict de decision.

    Keys del resultado:
      * verdict: "ok" | "risk" | "unknown"
      * score:   el score (cuando se conoce)
      * cached:  True si el riesgo salio de la cache local (sin consulta)
      * level:   risk_level del checker (info reutilizable)
      * error:   motivo cuando verdict == "unknown"
    """
    with db() as conn:
        row = conn.execute(
            "SELECT score, risk, level FROM ip_cache WHERE ip = ?",
            (ip,)).fetchone()
        if row is not None and row["risk"]:
            conn.execute(
                "UPDATE ip_cache SET hits = hits + 1 WHERE ip = ?", (ip,))
            return {"verdict": "risk", "score": row["score"],
                    "cached": True, "level": row["level"], "error": None}

    answer = lookup(ip)
    if "error" in answer:
        return {"verdict": "unknown", "score": None, "cached": False,
                "level": "", "error": answer["error"]}

    score = float(answer["score"])
    level = str(answer.get("level") or "")
    risk = 1 if verdict(score, max_score) == "risk" else 0
    # payload COMPLETO del checker (info reaprovechable: pais, ISP,
    # flags, fuentes — la Ley: sin score no se guarda nada; con score
    # se guarda TODO)
    data = str(answer.get("data") or "")

    with db() as conn:
        conn.execute(
            "INSERT INTO ip_cache (ip, score, risk, level, hits, data)"
            " VALUES (?, ?, ?, ?, 1, ?)"
            " ON CONFLICT(ip) DO UPDATE SET"
            "   score = excluded.score, risk = excluded.risk,"
            "   level = excluded.level, hits = ip_cache.hits + 1,"
            "   data = CASE WHEN excluded.data != ''"
            "        THEN excluded.data ELSE ip_cache.data END,"
            "   checked_at = CURRENT_TIMESTAMP",
            (ip, score, risk, level, data))

    return {"verdict": verdict(score, max_score), "score": score,
            "cached": False, "level": level, "data": data, "error": None}


def make_lookup(proxy_urls: list) -> Callable[[str], Dict[str, Any]]:
    """Arma el callable que consulta ipscore con los proxies GLOBALES.

    ``proxy_urls`` viene de la configuracion global (settings.py) —
    ipscore.me rate-limitea por IP, asi que el checker sale por sus
    PROPIOS proxies, no por los del bot. Vacia -> allow_direct_fallback
    (solo pruebas: la salida directa puede acabar rate-limited).
    Lazy import: la app y las configs funcionan sin ipscore instalado
    hasta que lanzas un job con ip check activo.
    """
    try:
        from ipscore import IPChecker, StaticProxyProvider
    except ImportError as exc:
        raise RuntimeError(
            "ip check activado pero ipscore no esta instalado: "
            "pip install -e ../IpCheckerApi ({0!r})".format(exc)) from exc

    if proxy_urls:
        provider = StaticProxyProvider([str(u) for u in proxy_urls])
        checker = IPChecker(proxy_provider=provider)
    else:
        checker = IPChecker(allow_direct_fallback=True)

    def lookup(ip: str) -> Dict[str, Any]:
        try:
            result = checker.check_ip(ip)
            return {"score": float(result.risk_score),
                    "level": str(result.risk_level or ""),
                    "data": result.to_json()}
        except Exception as exc:  # IPCheckerError base + red: fail-closed
            return {"error": "{0}: {1}".format(type(exc).__name__, exc)}

    return lookup


__all__ = ["verdict", "evaluate", "make_lookup"]
