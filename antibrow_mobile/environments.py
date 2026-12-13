"""
antibrow_mobile.environments — eleccion probabilistica del entorno de llegada.
==============================================================================

Un visitante real que llega a un enlace de Facebook no siempre llega igual:
el 100% viene "desde Facebook", pero la mitad browser-app y la otra mitad
browser-web. Esta capa hace eso mismo, SIN aleatoriedad dentro de cada
entorno — la variedad vive en la ELECCION, no en la identidad:

    facebook_app      el in-app de la app de Android: Android System
                      WebView con tags FB_IAB/FB4A/FBAV en el UA.
    chrome_facebook   Chrome movil normal que clickeo el enlace desde el
                      sitio movil de Facebook (lm.facebook.com es el shim
                      de links de m.facebook.com).

API:

    MobileAntiBrow(
        referer="lm.facebook.com",
        env_probabilities={"facebook_app": 60, "chrome_facebook": 40},
    )
    browser = mobile.new_session()        # sortea el entorno por sesion
    browser.identity["environment"]       # lo que salio

Sin ``env_probabilities`` el ua_mode del constructor queda como siempre
(compatibilidad hacia atras). ``new_session(environment=...)`` fuerza un
entorno puntual sin tocar la ruleta. Los pesos se normalizan: {"a": 60,
"b": 40} y {"a": 6, "b": 4} son la misma distribucion.

El entorno se congela con la persona (arquitectura de personas congeladas
del SDK): relanzar un perfil NO re-sortea — el entorno se DERIVA del UA
congelado en persona.json (FB_IAB en el UA -> facebook_app). El mismo
humano puede llegar manana desde otro lado, pero el dispositivo no
cambia de ser webview a ser browser.

Coherencia facebook_app (nivel CDP, por pagina):
    El kernel reporta los brands de UA-CH con su identidad propia
    ("Google Chrome"); un Android System WebView REAL reporta
    "Android WebView" (WICG ua-client-hints #280; guia de emulacion
    WebView de BotBrowser). ``AppCoherence`` fija esa superficie por
    pagina via ``Emulation.setUserAgentOverride`` — medido contra el
    kernel real: RESPETA el override y no re-afirma por navegacion.

    1. aprende la metadata viva del kernel (GREASE y versiones
       incluidas — nunca se inventan) desde una pagina ya viva del
       contexto: la pagina inicial la tiene; el about:blank de las
       paginas nuevas no,
    2. reemplaza UNICAMENTE la marca "Google Chrome" por
       "Android WebView" (mayor y fullVersionList) y aplica el override
       a cada pagina AL ABRIRSE — la request del documento sale con la
       marca correcta, antes del primer goto,
    3. reenvia el mismo UA congelado de la persona — navigator.userAgent
       no cambia ni un byte,
    4. sin pagina viva al attach, reintenta al primer
       domcontentloaded de cada pagina: el beacon de /statistics
       dispara ~3s DESPUES del DOM, cubierto igual,
    5. inyecta headers de app (X-Requested-With: com.facebook.katana)
       via Network.setExtraHTTPHeaders — precedido de Network.enable
       porque los extra headers solo aplican con el dominio activo
       (medido: sin enable no llegan al wire).

    Es el mismo mecanismo que usa Playwright para UA por contexto —
    controla navigator.userAgentData Y los headers Sec-CH-UA a la vez.

    Fuera del alcance (documentado, no parcheado): ``window.chrome`` —
    si el WebView real lo expone o no no esta verificado; tocarlo sin
    ground truth crearia el tell inverso.
"""

from __future__ import annotations

import random
import time
from typing import Any, Dict, List, Optional

ENV_FACEBOOK_APP = "facebook_app"
ENV_CHROME_FACEBOOK = "chrome_facebook"

#: entorno -> ua_mode que lo materializa
ENVIRONMENTS: Dict[str, Dict[str, str]] = {
    ENV_FACEBOOK_APP: {"ua_mode": "webview"},
    ENV_CHROME_FACEBOOK: {"ua_mode": "browser"},
}

_FB_TAG = "[FB_IAB"
_APP_BRAND = "Android WebView"
_BROWSER_BRAND = "Google Chrome"


def validate_env_probabilities(
    probabilities: Optional[Dict[str, float]],
) -> Optional[Dict[str, float]]:
    """Normaliza los pesos o devuelve None si no se configuro nada.

    Reglas: solo entornos conocidos, pesos estrictamente positivos y al
    menos dos entornos (una ruleta de un solo valor no agrega nada — usa
    ``ua_mode``). Devuelve copia normalizada a suma 1.
    """
    if probabilities is None:
        return None
    if not isinstance(probabilities, dict):
        raise ValueError("env_probabilities debe ser dict {entorno: peso}")
    unknown = set(probabilities) - set(ENVIRONMENTS)
    if unknown:
        raise ValueError(
            "entornos desconocidos {0} — validos: {1}".format(
                sorted(unknown), sorted(ENVIRONMENTS)))
    weights = {}
    for name, weight in probabilities.items():
        try:
            value = float(weight)
        except (TypeError, ValueError):
            raise ValueError(
                "peso de {0!r} no numerico: {1!r}".format(name, weight))
        if value <= 0:
            raise ValueError(
                "peso de {0!r} debe ser > 0 (no se simula un entorno con "
                "probabilidad 0: excluyilo del dict)".format(name))
        weights[name] = value
    if len(weights) < 2:
        raise ValueError(
            "env_probabilities necesita al menos dos entornos con peso — "
            "para un entorno fijo usa ua_mode del constructor")
    total = sum(weights.values())
    return {name: value / total for name, value in weights.items()}


def roll_environment(
    probabilities: Dict[str, float],
    rng: Optional[random.Random] = None,
) -> str:
    """Sortea un entorno contra los pesos acumulados (ya normalizados)."""
    picker = rng if rng is not None else random
    shot = picker.random()
    cumulative = 0.0
    for name, weight in probabilities.items():
        cumulative += weight
        if shot < cumulative:
            return name
    # floating point: la suma normalizada es 1 con epsilon — cae en el ultimo
    return next(reversed(probabilities))


def environment_of_ua(ua: Optional[str]) -> str:
    """Deriva el entorno del UA congelado de la persona.

    Regla fisica: el UA del webview lleva el tag FB_IAB que la lib agrego
    al crear la persona; si esta, la identidad nacio facebook_app.
    """
    return ENV_FACEBOOK_APP if _FB_TAG in (ua or "") else ENV_CHROME_FACEBOOK


def swap_webview_brands(brands: Optional[List[dict]]) -> Optional[List[dict]]:
    """Google Chrome -> Android WebView; GREASE y Chromium intactos."""
    if not brands:
        return None
    out: List[dict] = []
    for entry in brands:
        copy = dict(entry)
        if copy.get("brand") == _BROWSER_BRAND:
            copy["brand"] = _APP_BRAND
        out.append(copy)
    return out


class AppCoherence:
    """Fija la superficie UA-CH del entorno facebook_app, por pagina.

    Medido contra el kernel real (temp/opencode/probe_webview_cdp*.py):

    - el kernel RESPETA ``Emulation.setUserAgentOverride`` con brands
      swappeados y NO re-afirma los suyos por navegacion: el override
      sobrevive navs del mismo target, y ``navigator.userAgent`` no
      cambia ni un byte si se reenvia el UA congelado de la persona;
    - el override aplicado en el about:blank de una pagina nueva CUBRE
      la request del documento de la primera navegacion — pero el
      evento "page" de Playwright es RACY para eso (dispara despues de
      que el caller ya largó el goto, medido): por eso ``new_page`` se
      envuelve y el override aterriza ANTES de devolver la pagina;
    - ``navigator.userAgentData`` es NULL en el about:blank pero VIVO
      en la pagina inicial del contexto: la metadata (GREASE y
      versiones del kernel, nunca inventados) se aprende UNA vez de ahi;
      sin pagina viva, se aprende al primer ``domcontentloaded``;
    - ``Network.setExtraHTTPHeaders`` NO sobrevive el salto
      about:blank -> primera nav (medido: la request del documento sale
      sin el header), PERO aplicado post-navegacion cubre todo lo que
      sigue y SOBREVIVE las navs siguientes del mismo target. Por eso
      los headers de app se re-aplican al primer ``domcontentloaded``:
      el beacon de /statistics dispara ~3s DESPUES del DOM, cubierto;
      requiere ``Network.enable`` previo (sin el, nunca llega al wire).
      Coste documentado: los subrecursos emitidos entre el inicio del
      documento y el DOM no llevan el header. La via route.continue_
      cubriria hasta esa request pero pisaria el route del guard
      (conflicto de stack) — no se usa.
    - CONTRAMEDIDA DE CAPTURA (medido: probe_capture_ab2,
      probe_noproxy_pending, probe_vanilla_pending): el route de
      Playwright pierde los fetch keepalive cuando el override
      convive con el forwarder/proxy (con conexion directa el
      override solo captura normal — la ceguera es de la
      COMBINACION). El dominio Network de esta misma sesion los ve:
      cada ``requestWillBeSent`` (postData y headers completos)
      queda en ``network_records`` — aunque el reparto de eventos de
      keepalive entre sesiones es no deterministico (medido: el lens
      los vio en unas corridas, los eventos del contexto en otras):
      capturar con OR de lenses, nunca confiar en uno solo.
    - EL PENDING ETERNO ES ARTEFACTO DEL GUARD, NO DEL KEEPALIVE
      (correccion tras el control vanilla del usuario): SIN route de
      intercepcion, el beacon COMPLETA y el contexto lo reporta
      ``requestfinished``; con el route del recorder activo la
      finalizacion del keepalive se pierde y queda pending eterno en
      DevTools/los eventos — el wire completa igual en ambos casos
      (socket). Un movil real sin nuestro guard mostraria el beacon
      COMPLETO en su netpanel: el pending es la firma de NUESTRO
      harness en el panel, no del dispositivo simulado.
    """

    def __init__(
        self,
        ua: str,
        app_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.ua = str(ua)
        self.app_headers = dict(app_headers or {})
        self.applied: List[Any] = []
        self.network_records: List[Dict[str, Any]] = []
        self._seen_requests: set = set()
        self._template: Optional[Dict[str, Any]] = None
        self._sessions: List[Any] = []  # viven lo que vive cada pagina
        self.errors: List[str] = []

    # ------------------------------------------------------------------
    # lens DevTools: capturar lo que el route no ve (keepalive included)
    # ------------------------------------------------------------------
    def _on_request_event(self, event: Dict[str, Any]) -> None:
        """Network.requestWillBeSent: la pestaña network de DevTools.

        Con el override activo el route de Playwright NO ve los fetch
        keepalive (medido, probe_capture_ab2) — pero el dominio Network
        SI los ve, y el evento trae postData + headers completos. Se
        guardan aparte (``network_records``): el consumer decide como
        mergear. Best-effort: la captura nunca rompe la sesion.
        """
        try:
            request = event.get("request") or {}
            url = request.get("url") or ""
            if not url:
                return
            rid = event.get("requestId")
            key = (rid, url)
            if key in self._seen_requests:
                return  # redirects re-emiten con el mismo requestId
            self._seen_requests.add(key)
            self.network_records.append({
                "ts": time.time(),
                "kind": "network-event",
                "method": request.get("method"),
                "url": url,
                "headers": dict(request.get("headers") or {}),
                "body": request.get("postData"),
                "requestId": rid,
            })
        except Exception:  # noqa: BLE001 — best-effort
            pass

    # ------------------------------------------------------------------
    # enganche: aprender del kernel, envolver new_page, cubrir vivas
    # ------------------------------------------------------------------
    def attach(self, handle: Any) -> None:
        # metadata del kernel desde una pagina ya viva (la inicial del
        # contexto la tiene: el about:blank de paginas NUEVAS no).
        for page in getattr(handle, "pages", ()) or ():
            try:
                template = self._read_template(page)
            except Exception:  # noqa: BLE001 — probamos la siguiente
                continue
            if template:
                self._template = template
                break
        if self._template is None:
            self.errors.append(
                "sin pagina viva para leer la metadata del kernel — "
                "se aprende al primer domcontentloaded de cada pagina")
        # el evento "page" es RACY para la primera nav (el goto del
        # caller puede ganarle): new_page envuelto aplica el override
        # ANTES de devolver la pagina — deterministico. El evento queda
        # como cobertura de popups, que nadie abre por new_page.
        original = getattr(handle, "new_page", None)
        if callable(original) and not getattr(
                handle, "_coherence_wrapped_new_page", False):
            handle._coherence_wrapped_new_page = True

            def new_page_coherent(*args: Any, **kwargs: Any):
                page = original(*args, **kwargs)
                self._on_page(page)
                return page

            handle.new_page = new_page_coherent
        handle.on("page", self._on_page)
        # las paginas ya abiertas tambien reciben el override
        for page in getattr(handle, "pages", ()) or ():
            self._on_page(page)

    # ------------------------------------------------------------------
    # lectura de la metadata viva: GREASE y versiones del KERNEL
    # ------------------------------------------------------------------
    def _read_template(self, page: Any) -> Optional[Dict[str, Any]]:
        low = page.evaluate(
            "() => (navigator.userAgentData && "
            "navigator.userAgentData.brands) || null")
        if not low:
            return None
        full = page.evaluate(
            "() => navigator.userAgentData.getHighEntropyValues("
            "['fullVersionList','platform','platformVersion',"
            "'architecture','model','mobile','formFactors'])")
        full_versions = swap_webview_brands(full.get("fullVersionList")) \
            or swap_webview_brands(low)
        meta: Dict[str, Any] = {
            "brands": swap_webview_brands(low),
            "fullVersionList": full_versions,
            # Chromium moderno deduplica brands desde brandsList cuando
            # esta; kernels viejos leen brands/fullVersionList. Mandamos
            # las tres formas: la que el kernel no conoce las ignora.
            "brandsList": [full_versions] if full_versions else None,
            "platform": full.get("platform", "Android"),
            "platformVersion": full.get("platformVersion", ""),
            "architecture": full.get("architecture", ""),
            "model": full.get("model", ""),
            "mobile": bool(full.get("mobile", True)),
        }
        if full.get("formFactors"):
            meta["formFactors"] = full["formFactors"]
        return {key: value for key, value in meta.items()
                if value is not None}

    # ------------------------------------------------------------------
    # por pagina: override ya si hay template, headers al primer DOM
    # ------------------------------------------------------------------
    def _on_page(self, page: Any) -> None:
        try:
            self._handle_page(page)
        except Exception as exc:  # noqa: BLE001 — best-effort por pagina
            self.errors.append(
                "coherencia webview no aplicada a una pagina: "
                "{0}: {1}".format(type(exc).__name__, exc))

    def _handle_page(self, page: Any) -> None:
        meta = self._template or self._read_template(page)
        if meta is None:
            if self._template is None:
                # about:blank virgen: la metadata del kernel aparece tras
                # navegar — override y headers van al primer DOM entero.
                page.once("domcontentloaded", lambda: self._on_dom(page))
                return
        else:
            self._apply(page, meta)
        if self.app_headers:
            # los extra headers NO sobreviven el about:blank -> primera
            # nav (medido): re-aplicar al DOM cubre el beacon (+3s post
            # DOM) y todo lo que sigue — incluidas las navs siguientes.
            page.once("domcontentloaded", lambda: self._on_dom(page))

    def _on_dom(self, page: Any) -> None:
        try:
            meta = self._template or self._read_template(page)
            if meta is not None:
                if self._template is None:
                    self._template = meta  # aprendida — proximas directas
                self._apply(page, meta)
        except Exception as exc:  # noqa: BLE001
            self.errors.append(
                "reintento domcontentloaded fallo: "
                "{0}: {1}".format(type(exc).__name__, exc))

    # ------------------------------------------------------------------
    # el override en si (idempotente: re-aplicar reafirma el estado)
    # ------------------------------------------------------------------
    def _apply(self, page: Any, meta: Dict[str, Any]) -> None:
        cdp = page.context.new_cdp_session(page)
        # La sesion vive mientras viva la pagina (Playwright la dispone
        # al cerrarse): el estado de emulacion queda anclado a ella.
        self._sessions.append(cdp)
        # Lens DevTools: con el override activo el route pierde los
        # keepalive (medido); el dominio Network los ve SIEMPRE. El
        # listener va antes del enable para no perder ni un evento.
        cdp.on("Network.requestWillBeSent", self._on_request_event)
        cdp.send("Network.enable")
        cdp.send("Emulation.setUserAgentOverride", {
            "userAgent": self.ua,
            "userAgentMetadata": meta,
        })
        if self.app_headers:
            cdp.send("Network.setExtraHTTPHeaders", {
                "headers": self.app_headers})
        if page not in self.applied:
            self.applied.append(page)


__all__ = [
    "ENV_FACEBOOK_APP",
    "ENV_CHROME_FACEBOOK",
    "ENVIRONMENTS",
    "AppCoherence",
    "environment_of_ua",
    "roll_environment",
    "swap_webview_brands",
    "validate_env_probabilities",
]
