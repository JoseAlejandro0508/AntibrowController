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

import threading
import urllib.parse
import uuid
from typing import Any, Callable, Dict, List, Optional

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


class StickyRotationProvider:
    """Contrato ProxyProvider de ipscore con la semantica del usuario:

    MANTENER el proxy/session que funciona y rotar SOLO tras X fallos
    CONSECUTIVOS. El rotativo puro hace de cada fetch una ruleta ante
    Cloudflare (medido: 31 pool_unknown en un job); el sticky la
    convierte en UN sorteo por vida de la IP pineada — y la lib ipscore
    reusa la conexion HTTP, asi que la IP estable ve una sesion
    coherente, no un desconocido por request.

    * URLs con ``{session}`` -> sticky: el tag lo genera y refresca el
      provider al rotar (DataImpulse ``;sessid.{session}``, NodeMaven
      ``-sid-chk-{session}``); sin ``{session}`` -> esa entrada queda
      rotativa pura como siempre.
    * ``rotate_after`` fallos CONSECUTIVOS (un fetch que responde —
      score ok O risk — resetea): rotacion QUIRURGICA = nuevo tag (IP
      pineada nueva) + siguiente URL base (round-robin). Cero
      congelamiento: el proximo fetch ya sale por la entrada nueva —
      NoProxyAvailableError desaparece de raiz.
    """

    def __init__(self, urls: List[str], rotate_after: int = 3):
        cleaned = [str(u).strip() for u in urls if str(u).strip()]
        if not cleaned:
            raise ValueError("sin proxies del checker — configurálos en Ajustes")
        self._urls = cleaned
        self._rotate_after = max(1, int(rotate_after))
        self._index = 0
        self._tag = uuid.uuid4().hex[:8]
        self._failures = 0
        self.rotations = 0
        self._lock = threading.Lock()  # fillers + worker concurrente
        # al rotar se invoca SI esta seteado (make_lookup inyecta el
        # swap de la session HTTP: ver comentario de la clase)
        self._on_rotate: Optional[Callable[[], None]] = None

    def set_on_rotate(self, callback: Callable[[], None]) -> None:
        """Inyecta el swap de session HTTP al rotar (lo arma make_lookup).

        Por que hace falta (hallazgo del usuario, verificado contra
        checker.py): el IPChecker reusa UNA requests.Session para todos
        los fetches — con proxy HTTP el tunel CONNECT queda cacheado en
        el pool con SU IP de salida; mientras viva, TODOS los fetches
        salen por esa misma IP (DataImpulse rota por CONEXION, no por
        request). Para entradas SIN {session}, rotar el tag no cambia
        la URL -> urllib3 reusa el mismo tunel -> la misma IP
        desafiada. Cerrar la session al rotar fuerza el tunel nuevo.
        """
        self._on_rotate = callback

    # -- contrato ProxyProvider (Protocol estructural de ipscore) --
    def next_proxy(self):
        from ipscore import ProxyInfo  # lazy: ipscore es dependencia opcional
        with self._lock:
            return ProxyInfo(url=self._resolved())

    # -- contrato FailureReporter (opcional del Protocol) --
    def report_failure(self, proxy) -> None:
        with self._lock:
            self._failures += 1
            rotate_now = self._failures >= self._rotate_after
            if rotate_now:
                # rotacion bajo lock (estado consistente)...
                self._failures = 0
                self._tag = uuid.uuid4().hex[:8]
                self._index = (self._index + 1) % len(self._urls)
                self.rotations += 1
        if rotate_now and self._on_rotate is not None:
            # ...y el callback FUERA del lock: el logger de make_lookup
            # lee current_url (mismo lock) — adentro seria deadlock
            try:
                self._on_rotate()
            except Exception:
                pass  # el swap de session es best-effort: la rotacion sigue

    def report_success(self) -> None:
        """El fetch RESPONDIO (ok o risk): la entrada actual sirve."""
        with self._lock:
            self._failures = 0

    def _resolved(self) -> str:
        return self._urls[self._index].replace("{session}", self._tag)

    @property
    def current_url(self) -> str:
        with self._lock:
            return self._resolved()


def make_lookup(proxy_urls: list, rotate_after: int = 3,
                on_rotation: Optional[Callable[[str, str], None]] = None
                ) -> Callable[[str], Dict[str, Any]]:
    """Arma el callable que consulta ipscore con el provider del usuario.

    ``proxy_urls`` viene de la configuracion global (settings.py) —
    ipscore.me rate-limitea por IP, asi que el checker sale por SUS
    propios proxies, no por los del bot. Semantica StickyRotationProvider:
    mantiene la entrada que funciona, rota tras ``rotate_after`` fallos
    consecutivos (setting global ``checker_rotate_after``).
    ``on_rotation(new_url, why)`` — callback OPCIONAL que se invoca tras
    cada rotacion (lo usa launch para el evento checker_rotate del log).
    Vacia -> allow_direct_fallback (solo pruebas).
    Lazy import: la app y las configs funcionan sin ipscore instalado
    hasta que lanzas un job con ip check activo.
    """
    try:
        from ipscore import IPChecker, StaticProxyProvider
    except ImportError as exc:
        raise RuntimeError(
            "ip check activado pero no se pudo importar ipscore "
            "(paquete merged en la raiz del repo): {0!r}".format(exc)) from exc

    if proxy_urls:
        provider = StickyRotationProvider(proxy_urls,
                                          rotate_after=rotate_after)
        # session INYECTADA (el constructor del checker la acepta): el
        # swap al rotar la cierra y la renueva — sin esto, las entradas
        # SIN {session} reusan el tunel viejo con la misma IP desafiada
        session = _requests.Session()
        checker = IPChecker(proxy_provider=provider, session=session)

        def _swap_session() -> None:
            session.close()  # mata el pool: el proximo tunel = IP nueva
            checker._session = _requests.Session()
            if on_rotation is not None:
                # current_url lee el lock del provider — seguro: este
                # callback corre FUERA de el (ver report_failure)
                on_rotation(provider.current_url,
                            "fallo el fetch {0} veces seguidas".format(
                                provider._rotate_after))

        provider.set_on_rotate(_swap_session)
    else:
        checker = IPChecker(allow_direct_fallback=True)
        provider = None

    def lookup(ip: str) -> Dict[str, Any]:
        try:
            result = checker.check_ip(ip)
            if provider is not None:
                provider.report_success()  # respondio: mantener la entrada
            return {"score": float(result.risk_score),
                    "level": str(result.risk_level or ""),
                    "data": result.to_json()}
        except Exception as exc:  # IPCheckerError base + red: fail-closed
            return {"error": "{0}: {1}".format(type(exc).__name__, exc)}

    return lookup


__all__ = ["verdict", "evaluate", "make_lookup"]
