"""antibrow_mobile.firewall — guard, matching y captura (nivel browser).

UN solo ``route("**/*")`` por sesion, con orden documentado:

    1. registrar    -> handle.traffic (method, URL completa, headers...)
    2. blocked      -> route.abort() PRE-red (cero trafico, cero proxy)
    3. on_request   -> interceptor propio del caller; devuelve True si
                       manejo la ruta (abort/modify/fulfill)
    4. continue      -> al destino que decida el forwarder

Sin MITM: la intercepcion vive DENTRO del navegador, pre-cifrado de
salida — URL completa de HTTPS incluida, TLS genuino de Chromium
intacto. El modelo de selenium-wire (CA propia + desencriptado)
destruiria la mitad del valor de este kernel: por eso NO se copia.

``referer`` (opcional): simula DESDE DONDE llega el visitante. El
wrapper de ``page.goto`` inyecta ``goto(referer=...)`` en cada llegada
(CDP Page.navigate — el unico camino que Chromium respeta: header del
wire + document.referrer del renderer; el override por
route.continue_ headers fue MEDIDO y no llega al server). Clicks y
cadenas internas de la pagina quedan naturales.

Responses via eventos del contexto (todas las paginas y popups); bodies
de response se buscan lazy al ``dump()`` (streamed/opacos quedan sin
body, sin excepcion). WebSocket via ``page.on("websocket")``.
"""

from __future__ import annotations

import base64 as _b64
import json
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, Iterable, Optional


def match_domain(host: str, allow_domains: Iterable[str]) -> bool:
    """Substring: el dominio aparece en cualquier parte del host.

    Un host que CONTENGA el string del dominio va por el upstream —
    incluye subdominios y TLDs alternativos, y tambien hosts creados
    para colar el substring (``notifresh.com.evil.net`` matchea
    ``notifresh.com``): la allowlist decide ROUTING (que sale por el
    proxy pagado), no es un filtro de seguridad. Es la semantica
    elegida por diseno en esta libreria.
    """
    host = (host or "").lower().rstrip(".")
    for domain in allow_domains or ():
        d = str(domain).lower().rstrip(".")
        if not d:
            continue
        if d in host:
            return True
    return False


def match_blocked(url: str, blocked_patterns: Iterable[str]) -> Optional[str]:
    """Primer pattern (substring, case-insensitive) contenido en la URL."""
    hay = (url or "").lower()
    for pattern in blocked_patterns or ():
        p = str(pattern).lower()
        if p and p in hay:
            return str(pattern)
    return None


class TrafficRecorder:
    """Captura estilo selenium-wire, sin MITM. Se engancha al handle."""

    def __init__(
        self,
        capture: Optional[str] = "headers",
        blocked_patterns: Optional[Iterable[str]] = None,
        on_request: Optional[Callable[..., Any]] = None,
        maxlen: int = 1000,
        referer: Optional[str] = None,
    ) -> None:
        self.capture = capture  # None | "headers" | "full"
        self.blocked_patterns = list(blocked_patterns or ())
        self.on_request = on_request
        self.maxlen = int(maxlen) or 1000
        self.referer = referer
        self._intercept = False
        self.traffic: Deque[Dict[str, Any]] = deque(maxlen=self.maxlen)
        self._by_request: Dict[Any, Dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # enganche
    # ------------------------------------------------------------------
    def attach(self, handle) -> None:
        # la intercepcion de ruta solo si hay algo que hacer ahi;
        # el referer vive en el wrapper de goto (cero overhead de guard)
        self._intercept = (
            bool(self.blocked_patterns)
            or self.capture is not None
            or self.on_request is not None
        )
        if self._intercept:
            handle.route("**/*", self.handle_route)
            handle.on("response", self._on_response)
            handle.on("requestfailed", self._on_requestfailed)
        handle.on("page", self._on_page)
        for page in getattr(handle, "pages", ()):
            self._hook_page(page)

    def _on_page(self, page) -> None:
        self._hook_page(page)

    def _hook_page(self, page) -> None:
        if self.referer is not None:
            self._wrap_goto(page)
        try:
            page.on("websocket", self._on_websocket)
        except Exception:
            pass

    def _wrap_goto(self, page) -> None:
        """Cada ``page.goto`` = una llegada desde la fuente simulada.

        ``CDP Page.navigate(referrer=...)`` — lo que usa Playwright con
        ``goto(referer=...)`` — es el UNICO mecanismo que Chromium
        respeta: define el Referer del wire Y el ``document.referrer``
        del renderer. El override por ``route.continue_(headers=)``
        fue MEDIDO y no llega al server (el stack de red reafirma su
        propio referer despues del Fetch.continueRequest).
        """
        if getattr(page, "_referer_wrapped", False):
            return
        try:
            original = page.goto

            def goto_with_referer(url, **kwargs):
                if self.referer and not kwargs.get("referer"):
                    kwargs["referer"] = self.referer
                return original(url, **kwargs)

            page.goto = goto_with_referer
            page._referer_wrapped = True
        except Exception:
            pass  # page rara: el referer queda en manos del caller

    def _on_websocket(self, ws) -> None:
        rec = {
            "ts": time.time(),
            "kind": "websocket",
            "url": ws.url,
            "frames_sent": 0,
            "frames_received": 0,
            "outcome": "open",
        }
        self._push(rec)
        try:
            ws.on(
                "framesent",
                lambda *_a: rec.__setitem__("frames_sent", rec["frames_sent"] + 1),
            )
            ws.on(
                "framereceived",
                lambda *_a: rec.__setitem__(
                    "frames_received", rec["frames_received"] + 1
                ),
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # el UNICO handler de ruta: registrar -> blocked -> custom -> continue
    # ------------------------------------------------------------------
    def handle_route(self, route, request) -> None:
        try:
            headers = dict(request.headers)
        except Exception:
            headers = {}
        body = None
        if self.capture == "full":
            try:
                body = request.post_data
            except Exception:
                body = None
        rec: Dict[str, Any] = {
            "ts": time.time(),
            "kind": "request",
            "method": request.method,
            "url": request.url,
            "resource_type": getattr(request, "resource_type", None),
            "headers": headers,
            "body": body,
            "outcome": None,
            "status": None,
            "response_headers": None,
        }
        self._push(rec, request)
        # 2. blocked gana sobre todo, pre-red
        pattern = match_blocked(request.url, self.blocked_patterns)
        if pattern is not None:
            rec["outcome"] = "blocked"
            rec["blocked_by"] = pattern
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
            return
        # 3. interceptor propio del caller
        if self.on_request is not None:
            try:
                handled = self.on_request(route, request)
            except Exception as exc:
                rec["custom_error"] = "{0}: {1}".format(type(exc).__name__, exc)
                handled = None
            if handled is True:
                rec["outcome"] = "custom"
                return
        # 4. continuar
        try:
            route.continue_()
            if rec["outcome"] is None:
                rec["outcome"] = "continued"
        except Exception:
            pass

    # ------------------------------------------------------------------
    # lado response
    # ------------------------------------------------------------------
    def _on_response(self, response) -> None:
        rec = self._by_request.get(response.request)
        if rec is None:
            return
        try:
            rec["status"] = response.status
            rec["response_headers"] = dict(response.headers)
        except Exception:
            pass
        rec["_response"] = response  # body lazy al dump

    def _on_requestfailed(self, request) -> None:
        rec = self._by_request.get(request)
        if rec is None:
            return
        # blocked/custom son ABORTS NUESTROS: el outcome ya cuenta la
        # historia y requestfailed llega DESPUES como eco del abort —
        # no lo pisa (medido en vivo: los aborts aparecian "failed").
        if rec.get("outcome") in ("blocked", "custom"):
            return
        rec["outcome"] = "failed"
        try:
            rec["failure"] = str(request.failure)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # almacen
    # ------------------------------------------------------------------
    def _push(self, rec: Dict[str, Any], request: Any = None) -> None:
        while len(self.traffic) >= self.maxlen:
            evicted = self.traffic.popleft()
            key = evicted.pop("_req_key", None)
            if key is not None:
                self._by_request.pop(key, None)
        if request is not None:
            rec["_req_key"] = request
            self._by_request[request] = rec
        self.traffic.append(rec)

    def dump(self, path) -> int:
        """JSONL con todo lo retenido; bodies de response lazy best-effort.

        Snapshot ANTES de tocar el browser: ``response.body()`` cede el
        hilo al dispatcher de Playwright, que puede seguir agregando
        registros a ``self.traffic`` — iterar el deque vivo mientras
        tanto revienta (``deque mutated during iteration``, medido en
        sesion real). La copia no cede el hilo: snapshot atomico.
        """
        snapshot = [(dict(rec), rec.get("_response")) for rec in self.traffic]
        lines = 0
        with open(path, "w", encoding="utf-8") as fh:
            for copy, response in snapshot:
                out = {k: v for k, v in copy.items() if not k.startswith("_")}
                if (
                    self.capture == "full"
                    and response is not None
                    and out.get("kind") == "request"
                    and "response_body" not in out
                ):
                    try:
                        out["response_body"] = response.body().decode("utf-8")
                    except Exception:
                        try:
                            out["response_body_b64"] = _b64.b64encode(
                                response.body()
                            ).decode("ascii")
                        except Exception:
                            pass
                fh.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
                lines += 1
        return lines


__all__ = ["match_domain", "match_blocked", "TrafficRecorder"]
