"""Puerto al checker de IPs (libreria ipscore de ../IpCheckerApi) + cache.

Flujo, decidido con el usuario:

    IP de la sesion
      |
      v
    +-- ip_cache con risk=1?  --> RIESGO conocido: skip SIN consultar
    |                            (gratis: "riesgo siempre va a ser riesgo")
    +-- consultar ipscore -----> score 0-100
      |        |
      |        +-- score <= umbral del perfil --> OK, flujo normal
      |        |       (guardada con risk=0: se re-comprueba mas adelante
      |        |        porque el score cambia con el tiempo)
      |        +-- score > umbral --> RIESGO: se guarda con risk=1 y esa
      |                                IP jamas vuelve a consultarse
      v
    checker caido/bloqueado --> unknown: la vista sigue sin score
                                (fail-open: un 429 de ipscore.me no te
                                frena el bot entero)

``evaluate()`` es pura dado un ``lookup``: los tests corren sin red.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from .db import db


def verdict(score: float, max_score: float) -> str:
    """score <= umbral -> ok (mas bajo que el limite del perfil)."""
    return "ok" if score <= max_score else "risk"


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

    with db() as conn:
        conn.execute(
            "INSERT INTO ip_cache (ip, score, risk, level, hits)"
            " VALUES (?, ?, ?, ?, 1)"
            " ON CONFLICT(ip) DO UPDATE SET"
            "   score = excluded.score, risk = excluded.risk,"
            "   level = excluded.level, hits = ip_cache.hits + 1,"
            "   checked_at = CURRENT_TIMESTAMP",
            (ip, score, risk, level))

    return {"verdict": verdict(score, max_score), "score": score,
            "cached": False, "level": level, "error": None}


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
                    "level": str(result.risk_level or "")}
        except Exception as exc:  # IPCheckerError base + red: fail-open
            return {"error": "{0}: {1}".format(type(exc).__name__, exc)}

    return lookup


__all__ = ["verdict", "evaluate", "make_lookup"]
