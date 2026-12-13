"""
antibrow_mobile.engine — una identidad movil coherente por sesion.
==================================================================

``MobileAntiBrow`` es toda la API que necesitas:

    from antibrow_mobile import MobileAntiBrow

    mobile = MobileAntiBrow(
        proxy="http://user:pass@host:port",
        ua_mode="webview",          # o "browser"
        headless=True,
    )

    browser = mobile.new_session()     # identidad nueva, lista para usar
    page = browser.new_page()
    page.goto("https://example.com")
    print(browser.identity["model"])   # el dispositivo que el sitio ve
    browser.close()

``new_session()`` hace la cadena completa:

    1. dispositivo aleatorio del corpus auditado (o el que pases)
    2. perfil UNICO por identidad (nunca se comparte entre sesiones)
    3. persona congelada por el canal oficial del SDK
       (``generate_persona(device=fila)`` -> ``persona.json``)
    4. ``launch()`` con tu proxy: el geoip del SDK alinea timezone,
       idiomas y WebRTC con la IP de salida — nosotros NO tocamos eso,
       es la unica fuente de verdad de la coherencia geografica
    5. devuelve el handle antibrow (delega en el BrowserContext de
       Playwright: new_page, pages, evaluate, close, cdp_url...)

Con ``real_fingerprint=True`` (plan pago) los pasos 1-3 cambian: el
dispositivo NO sale del corpus local — lo dibuja el server al lanzar
(``fetch_real_device``), la persona se congela ahi y el identity se
completa DESPUES del launch leyendo ``handle.persona``.

Capa de red (opcional): ``allow_domains`` enruta esos dominios (y sus
subdominios) por tu proxy y TODO lo demas sale directo;
``blocked_patterns`` aborta pre-red con URL completa; ``capture``
registra cada request/response en ``handle.traffic``. Un forwarder
local decide el ruteo — el upstream solo ve allowlist (cero bytes para
lo demas) y las credenciales viven en el forwarder, no en el cmdline
del kernel.

``referer`` (opcional): simula desde donde llega el visitante. Cada
``page.goto`` pasa a ser una llegada desde esa fuente (``CDP
Page.navigate`` — Referer del wire + document.referrer coherentes);
el referer propio del caller gana y las cadenas internas de la pagina
quedan naturales.

IP estable por sesion (opcional): la URL del proxy puede llevar los
placeholders ``{session}`` (tag aleatorio por sesion — la IP queda
pineada y NO rota dentro del navegador) y ``{country}`` (pais de la
exit: default del constructor o por sesion). La sintaxis la escribis
VOS para TU proveedor — la libreria solo sustituye strings y no
conoce a DataImpulse ni a nadie: cambiar de proveedor = editar el
.env, cero cambios de codigo.

El handle lleva el contexto pegado:

    browser.identity      dict con model, android, gpu, pantalla, warnings
    browser.profile_name  el nombre del perfil (relanzable)
    browser.device        el FakeDevice que genero la identidad

Relanzar la MISMA identidad (cookies y persona intactas):

    browser = mobile.new_session(profile=browser.profile_name)

Sin API key, ``new_session`` falla en el paso 4 con un mensaje claro —
los pasos 1-3 no tocan la red de licencias (ver ``prepare_session``).

Dependencias: ``antibrow`` (PyPI) + stdlib. Nada mas. La libreria no
sabe nada del entorno donde corre.
"""

from __future__ import annotations

import random
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union
from urllib.parse import urlsplit

from .devices import FakeDevice, _conf_rank
from .environments import (
    ENV_CHROME_FACEBOOK,
    ENV_FACEBOOK_APP,
    ENVIRONMENTS,
    AppCoherence,
    environment_of_ua,
    roll_environment,
    validate_env_probabilities,
)

try:
    from antibrow.persona import load_or_generate_persona
    from antibrow import kernel as _kernel
    from antibrow.config import default_cache_dir
    _SDK_OK = True
except ImportError as exc:  # pragma: no cover
    _SDK_OK = False
    _SDK_IMPORT_ERROR = exc


_FB_REFERRER = "https://lm.facebook.com/"


class MobileAntiBrow:
    """Sesiones de navegador movil con identidad coherente sobre antibrow.

    Args:
        proxy: URL del proxy (``http(s)://user:pass@host:port`` o
            ``socks5://...``). La zona horaria, los idiomas y el WebRTC
            siguen a la IP de salida de ESTE proxy (geoip del SDK).
            Sin proxy, la sesion sale por tu IP real — util para tests
            locales, incoherente para una identidad de otro pais.
        ua_mode: ``"browser"`` (UA reducido de Chrome, modelo en Client
            Hints) o ``"webview"`` (UA de WebView de la app de Facebook
            con build real + tag FBAV; solo si el (modelo, android) tiene
            build conocido — si no, cae a browser). Con
            ``env_probabilities`` activa queda obsoleto: el modo lo
            decide el entorno sorteado por sesion.
        env_probabilities: ruleta de entornos de llegada por sesion —
            dict {entorno: peso} con los entornos ``"facebook_app"`` (el
            in-app de la app de Android: Android System WebView, brands
            ``"Android WebView"`` y headers de la app) y
            ``"chrome_facebook"`` (Chrome movil normal que clickeo el
            enlace desde el sitio movil de Facebook — lm.facebook.com es
            el shim de links de m.facebook.com). Pesos relativos: se
            normalizan (``{"facebook_app": 60, "chrome_facebook": 40}``
            es lo mismo que ``{...: 6, ...: 4}``). Cada ``new_session``
            sortea y el resultado queda en
            ``identity["environment"]``; ``new_session(environment=...)``
            fuerza uno puntual. El entorno se congela con la persona:
            relanzar un perfil NO re-sortea (viaja congelado en el UA
            de persona.json). Con ``real_fingerprint`` el facebook_app
            degrada a chrome_facebook (el corpus server no conoce
            builds). La coherencia del facebook_app es total: los
            brands UA-CH que el kernel reporta como ``"Google Chrome"``
            se reescriben a ``"Android WebView"`` via CDP en cada
            pagina (ver ``environments.AppCoherence``).
        app_headers: headers que el WebView real de la app manda en cada
            request — solo aplican al entorno facebook_app. ``None``
            (default) = ``{"X-Requested-With": "com.facebook.katana"}``;
            dict vacio = ninguno; dict propio = reemplaza el default.
        headless: la ventana se mueve off-screen (Windows), el
            fingerprint NO cambia (no usa ``--headless=new``).
        focus_window: ``False`` abre la ventana detras de lo que estes
            haciendo.
        api_key: API key de antibrow (plan pago). ``None`` = resolucion
            del SDK (``ANTIBROW_API_KEY`` -> ``~/.antibrow/license.key``).
            La key viaja al launch y NUNCA se persiste ni se expone en
            identity/stats.
        real_fingerprint: ``True`` = identidades desde la libreria de
            dispositivos REALES del server (``fetch_real_device``), plan
            pago, solo al CREAR perfil; la persona se congela server-side
            y el identity se completa tras el launch (``handle.persona``).
            Con ``ua_mode="webview"`` cae a browser (el corpus no conoce
            builds de modelos server). ``False`` (default) = corpus
            auditado local, como siempre.
        allow_domains: dominios que van POR el proxy — match por
            substring: cualquier host que CONTENGA el string va por el
            upstream (subdominios, TLDs alternativos y hosts colados
            incluidos — decide routing, no filtra contenido); todo lo
            demas sale DIRECTO. Requiere proxy; sin el, el ruteo queda
            inactivo (solo guard/captura).
        blocked_patterns: strings; una request cuya URL contenga
            cualquiera de ellos se ABORTA antes de salir a la red (cero
            trafico). Ganan sobre allow_domains y sobre on_request.
        capture: ``False`` (off) | ``"headers"`` | ``"full"`` (agrega
            bodies). Todo queda en ``handle.traffic`` y
            ``handle.recorder.dump(path)`` lo escribe a JSONL.
        on_request: interceptor propio (nivel selenium-wire, sin MITM):
            recibe ``(route, request)``; devolve ``True`` si manejaste
            la ruta (abort/modify/fulfill), ``None`` para continuar.
        traffic_maxlen: registros retenidos en ``handle.traffic``.
        geo_probe: ``True`` (default) deja pasar el probe de geoip del
            SDK por el upstream — reloj y WebRTC alineados a la exit
            del proxy (los unicos bytes no-allowlist). ``False``: cero
            absoluto, pero WebRTC queda disable y reloj del host.
        referer: simula DESDE DONDE llega el visitante — dominio
            (``"facebook.com"``) o URL completa. Cada ``page.goto``
            pasa a ser una llegada desde esa fuente (``Referer`` del
            wire + ``document.referrer`` coherentes, via
            ``CDP Page.navigate``); si pasas tu propio
            ``goto(..., referer=...)``, el tuyo gana. Las cadenas
            internas de la pagina quedan naturales. Con
            ``ua_mode="webview"`` y un referer ajeno a facebook se
            agrega warning de coherencia (el UA dice FBAV in-app).
        country: pais de la exit (ISO, como tu proveedor lo espere).
            Default usado cuando tu ``proxy`` trae ``{country}``;
            ``new_session(country=...)`` lo pisa por sesion. Ignorado
            sin proxy o si tu proxy no trae ``{country}`` (warning).
        stall_timeout: el forwarder cierra tuneles que subieron bytes
            y jamas recibieron respuesta tras N segundos (default 90).
            Razon de ser: Chromium permite 6 conexiones por host y un
            tunel atascado ocupa ese slot para siempre — seis en un
            host y toda request nueva a ese host (incluida una
            recarga del documento) queda en cola eterna. Con el
            reaper la request falla limpia, el slot se libera y la
            pagina se auto-recupera. ``0`` lo apaga.
        cache_dir: donde viven kernels y perfiles. ``None`` = default del
            SDK (``~/.anti-detect-browser``, compartido con la app de
            escritorio y el SDK Node).
        sessions_dir: subdirectorio propio de esta libreria dentro del
            cache. Las sesiones no se mezclan con tus perfiles manuales
            y ``prune()`` las barre sin tocar nada mas.
        kernel_version: mayor de kernel para sesiones nuevas (``None`` =
            el mas nuevo disponible tras refrescar el catalogo; el piso
            android es 151).
        min_conf: ``"high"`` solo dispositivos verificados byte a byte;
            ``"medium"`` (default) suma los derivados-plausibles. Ambos
            pasan las mismas reglas de coherencia del auditor.
        prefix: prefijo de los nombres de perfil.
        timeout: segundos esperando el arranque del navegador.
    """

    def __init__(
        self,
        proxy: Optional[str] = None,
        *,
        ua_mode: str = "browser",
        env_probabilities: Optional[Dict[str, float]] = None,
        app_headers: Optional[Dict[str, str]] = None,
        headless: bool = True,
        focus_window: bool = False,
        api_key: Optional[str] = None,
        real_fingerprint: bool = False,
        allow_domains: Optional[List[str]] = None,
        blocked_patterns: Optional[List[str]] = None,
        capture: Union[bool, str] = False,
        on_request: Optional[Callable[..., Any]] = None,
        traffic_maxlen: int = 1000,
        geo_probe: bool = True,
        referer: Optional[str] = None,
        country: Optional[str] = None,
        stall_timeout: float = 90.0,
        cache_dir: Optional[Union[str, Path]] = None,
        sessions_dir: str = "antibrow-mobile",
        kernel_version: Optional[str] = None,
        min_conf: str = "medium",
        prefix: str = "mob",
        timeout: float = 120.0,
    ) -> None:
        if not _SDK_OK:
            raise RuntimeError(
                "antibrow no esta instalado: {0!r}".format(_SDK_IMPORT_ERROR))
        if ua_mode not in ("browser", "webview"):
            raise ValueError('ua_mode debe ser "browser" o "webview"')
        self.proxy = proxy
        self.ua_mode = ua_mode
        # ruleta de entornos: valida Y normaliza (ver environments.py).
        # None = estatico como siempre (ua_mode manda, sin re-sorteo).
        self.env_probabilities = validate_env_probabilities(env_probabilities)
        # headers de app para facebook_app: None = default del entorno FB,
        # dict vacio = ninguno, dict propio = reemplaza.
        if app_headers is None:
            self.app_headers = {"X-Requested-With": "com.facebook.katana"}
        else:
            self.app_headers = dict(app_headers)
        self.headless = headless
        self.focus_window = focus_window
        self.api_key = api_key
        self.real_fingerprint = bool(real_fingerprint)
        if capture is True:
            capture = "headers"
        elif not capture:
            capture = None
        elif capture not in ("headers", "full"):
            raise ValueError('capture debe ser False, "headers" o "full"')
        self.capture = capture
        self.allow_domains = [str(d) for d in (allow_domains or ())]
        self.blocked_patterns = [str(p) for p in (blocked_patterns or ())]
        self.on_request = on_request
        self.traffic_maxlen = int(traffic_maxlen) or 1000
        self.geo_probe = bool(geo_probe)
        # reaper de tuneles atascados (ver forwarder): 0 lo apaga
        self.stall_timeout = max(0.0, float(stall_timeout or 0.0))
        self.referer = None
        if referer:
            raw = str(referer).strip()
            if "://" not in raw:
                raw = "https://" + raw
            if not urlsplit(raw).hostname:
                raise ValueError(
                    "referer invalido: {0!r} — pasá dominio o URL".format(referer))
            self.referer = raw
        self.firewall = bool(self.allow_domains) and bool(proxy)
        self.guard = (bool(self.blocked_patterns) or self.capture is not None
                      or on_request is not None)
        self.country = str(country).strip().lower() if country else None
        # plantilla: el conocimiento del proveedor vive en la URL del
        # usuario, no aca — solo sustituimos strings neutrales
        self._proxy_template = bool(proxy) and (
            "{session}" in proxy or "{country}" in proxy)
        if self.firewall:
            # fail-fast: la plantilla se valida YA con dummies; el
            # upstream REAL se resuelve POR SESION en new_session
            from antibrow.proxy import parse_proxy
            probe = str(proxy)
            if self._proxy_template:
                probe = (probe.replace("{session}", "probe")
                              .replace("{country}", self.country or "probe"))
            spec = parse_proxy(probe)
            if spec.scheme not in ("http", "socks5", "socks"):
                raise ValueError(
                    "firewall: upstream {0!r} no soportado — usar http:// "
                    "o socks5://".format(spec.scheme))
        self.timeout = timeout
        self.min_conf = min_conf
        self.prefix = prefix
        self.cache_dir = Path(cache_dir) if cache_dir else Path(default_cache_dir())
        self.sessions_root = self.cache_dir / sessions_dir
        self._kernel = kernel_version or self._resolve_kernel()
        self._sessions: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # kernel
    # ------------------------------------------------------------------
    def _resolve_kernel(self) -> str:
        """El kernel mas nuevo disponible, validado contra el piso android.

        ``default_kernel_version()`` en proceso fresco lee un catalogo
        cacheado y puede devolver un major viejo; ``launch()`` real hace
        refresh antes, asi que hacemos lo mismo (best-effort, sin red se
        queda con lo cacheado).
        """
        try:
            _kernel.refresh_kernel_versions(str(self.cache_dir))
        except Exception:
            pass
        version = _kernel.default_kernel_version()
        major = _kernel.normalize_kernel_version(
            getattr(version, "version", None) or str(version))
        floor = getattr(_kernel, "ANDROID_MIN_KERNEL_VERSION", 151)
        if not _kernel.kernel_supports_android(major):
            raise RuntimeError(
                "kernel {0} no soporta android (necesita {1}+). "
                "Corre: python -m antibrow install".format(major, floor))
        return major

    def _chrome_major(self) -> int:
        from antibrow.persona import chrome_major_of
        return chrome_major_of(self._kernel)

    # ------------------------------------------------------------------
    # perfiles
    # ------------------------------------------------------------------
    def _profile_path(self, name: str) -> Path:
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-").lower()
        return self.sessions_root / slug

    def _new_profile_name(self, device: FakeDevice) -> str:
        model_slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", device.model).lower()
        return "{0}-{1}-a{2}-{3}".format(
            self.prefix, model_slug, device.android_ver, uuid.uuid4().hex[:6])

    def _rf_profile_name(self) -> str:
        """Nombre modo server: sin slug de modelo (se conoce post-launch)."""
        return "{0}-real-{1}".format(self.prefix, uuid.uuid4().hex[:6])

    def _roll_device(self, ua_mode: Optional[str] = None) -> FakeDevice:
        """Dispositivo aleatorio del corpus; webview exige build real."""
        mode = ua_mode or self.ua_mode
        rng = random.Random()
        for _ in range(64):
            dev = FakeDevice(rng=rng, min_conf=self.min_conf)
            if mode == "webview" and not dev.build:
                continue  # este (modelo, os) no tiene build: no vale webview
            dev.GenerateDevice(
                "US",  # neutral; el pais REAL lo resuelve el geoip del proxy
                _FB_REFERRER if mode == "webview" else "",
                chrome_major=self._chrome_major())
            return dev
        # corpus sin builds para el major elegido: cae a browser
        dev = FakeDevice(rng=rng, min_conf=self.min_conf)
        dev.GenerateDevice("US", "", chrome_major=self._chrome_major())
        return dev

    # ------------------------------------------------------------------
    # API principal
    # ------------------------------------------------------------------
    def prepare_session(
        self,
        device: Optional[FakeDevice] = None,
        profile: Optional[str] = None,
        label: Optional[str] = None,
        ua_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Identidad lista para lanzar — SIN red de licencias.

        Crea el perfil, congela la persona y devuelve el resumen. Util
        para preparar una flota offline y lanzar mas tarde, o para
        inspeccionar la identidad antes de gastar un slot de navegador.

        En modo ``real_fingerprint`` no congela nada: el dispositivo lo
        dibuja el server al lanzar, y el identity llega pendiente (se
        completa en ``new_session`` leyendo ``handle.persona``).

        ``ua_mode`` (opcional) pisa el modo del constructor para ESTA
        identidad — lo usa la ruleta de entornos: el entorno
        facebook_app materializa webview y chrome_facebook browser.
        """
        mode = ua_mode or self.ua_mode
        reused = bool(profile) and (self._profile_path(profile) / "persona.json").exists()
        if self.real_fingerprint:
            return self._prepare_rf_session(device=device, profile=profile, reused=reused)
        dev = device if device is not None else self._roll_device(ua_mode=mode)
        name = profile or self._new_profile_name(dev)
        directory = self._profile_path(name)

        row = dev.to_device_row()
        persona = load_or_generate_persona(
            directory, self._kernel, device=row, device_type="android")
        if persona.device_type != "android":
            raise RuntimeError("persona no android: abortando")

        identity: Dict[str, Any] = {
            "profile": name,
            "profile_dir": str(directory),
            "reused": reused,
            "model": dev.model,
            "name": dev.device["name"],
            "brand": dev.device["brand"],
            "soc": dev.soc,
            "gpu": dev.device["gpu_model"],
            "android": dev.android_ver,
            "build": dev.build,
            "screen": [dev.width, dev.height],
            "dpr": dev.dpr,
            "deviceMemory": min(dev.memory, 8),
            "cores": dev.cores,
            "ua": persona.ua,
            "uaMode": dev.ua_mode,
            "conf": dev.device["conf"],
            "warnings": [],
        }
        if reused:
            identity["warnings"].append(
                "perfil existente: la persona previa gana — el device que "
                "pasaste NO se aplica (las personas se congelan al crear)")
        if not self.proxy:
            identity["warnings"].append(
                "sin proxy: la sesion sale por tu IP real — el geoip del "
                "SDK alineara el reloj con TU ubicacion, no con la del "
                "dispositivo")
        if mode == "webview" and identity["uaMode"] != "webview":
            identity["warnings"].append(
                "webview pedido pero sin build real para (modelo, android): "
                "cayo a browser en vez de inventar un build")
        if self.referer and mode == "webview":
            host = urlsplit(self.referer).hostname or ""
            if "facebook.com" not in host:
                identity["warnings"].append(
                    "webview + referer ajeno a facebook.com: historia "
                    "incoherente — el UA dice FBAV in-app pero el referer "
                    "dice {0}".format(host))
        self._sessions[name] = identity
        return identity

    def _prepare_rf_session(
        self,
        device: Optional[FakeDevice],
        profile: Optional[str],
        reused: bool,
    ) -> Dict[str, Any]:
        """Identidad server-side (``real_fingerprint``): sin corpus, sin
        congelado local — la persona la dibuja el SDK en el primer launch
        y el identity se completa ahi (ver ``new_session``).
        """
        name = profile or self._rf_profile_name()
        directory = self._profile_path(name)
        directory.mkdir(parents=True, exist_ok=True)
        identity: Dict[str, Any] = {
            "profile": name,
            "profile_dir": str(directory),
            "reused": reused,
            "model": None, "name": None, "brand": None, "soc": None,
            "gpu": None, "android": None, "build": None,
            "screen": None, "dpr": None,
            "deviceMemory": None, "cores": None,
            "ua": None, "uaMode": "browser",
            "conf": None, "warnings": [],
        }
        if reused:
            identity["warnings"].append(
                "perfil existente: real_fingerprint no aplica — la persona "
                "se congelo al crear y esa gana")
        else:
            identity["warnings"].append(
                "identidad server: el dispositivo se conoce al lanzar "
                "(prepare_session no congela nada en este modo)")
        if device is not None:
            identity["warnings"].append(
                "fuente server: device ignorado en modo "
                "real_fingerprint")
        if self.ua_mode == "webview":
            identity["warnings"].append(
                "webview pedido con real_fingerprint: el corpus no conoce "
                "builds de los modelos server — cayo a browser en vez de "
                "inventar uno")
        if not self.proxy:
            identity["warnings"].append(
                "sin proxy: la sesion sale por tu IP real — el geoip del "
                "SDK alineara el reloj con TU ubicacion, no con la del "
                "dispositivo")
        self._sessions[name] = identity
        return identity

    def _pick_environment(
        self, environment: Optional[str] = None,
    ) -> tuple:
        """Entorno de ESTA sesion: explicito > ruleta > estatico.

        Devuelve ``(entorno, ua_mode, rf_downgraded)``. La ruleta solo
        existe si se configuro ``env_probabilities``; sin ella el modo
        estatico del constructor etiqueta el entorno equivalente. En
        ``real_fingerprint`` el facebook_app degrada a chrome_facebook
        (el corpus server no conoce builds para webview).
        """
        if environment is not None:
            if environment not in ENVIRONMENTS:
                raise ValueError(
                    "entorno {0!r} desconocido — validos: {1}".format(
                        environment, sorted(ENVIRONMENTS)))
            env = environment
        elif self.env_probabilities:
            env = roll_environment(self.env_probabilities)
        elif self.ua_mode == "webview":
            env = ENV_FACEBOOK_APP
        else:
            env = ENV_CHROME_FACEBOOK
        env_mode = ENVIRONMENTS[env]["ua_mode"]
        rf_downgraded = False
        if self.real_fingerprint and env == ENV_FACEBOOK_APP:
            # el corpus server no conoce builds de modelos: webview no se
            # puede materializar — la historia degrada a la coherente.
            rf_downgraded = True
            env = ENV_CHROME_FACEBOOK
            env_mode = "browser"
        return env, env_mode, rf_downgraded

    def new_session(
        self,
        device: Optional[FakeDevice] = None,
        profile: Optional[str] = None,
        label: Optional[str] = None,
        country: Optional[str] = None,
        session_id: Optional[str] = None,
        environment: Optional[str] = None,
    ):
        """Lanza una sesion y devuelve el handle antibrow listo para usar.

        El handle delega en el BrowserContext de Playwright (``new_page``,
        ``pages``, ``evaluate``, ``close``, ``cdp_url``, ...) y lleva el
        contexto pegado: ``handle.identity``, ``handle.profile_name``.

        Con ``profile=<nombre>`` relanzas ESA identidad (misma persona,
        mismas cookies). Sin ``profile`` crea una nueva con dispositivo
        aleatorio del corpus.

        Args:
            country: pais de la exit de ESTA sesion (solo aplica si tu
                proxy trae ``{country}``; default: el del constructor).
            session_id: tag sticky explicito — para relanzar la misma
                identidad con la MISMA IP de salida. Default: aleatorio
                por sesion (la IP queda pineada, sin rotacion interna).
            environment: fuerza el entorno de llegada de ESTA sesion
                (``"facebook_app"`` o ``"chrome_facebook"``) sin tirar
                la ruleta de ``env_probabilities``. En perfiles
                reutilizados manda la persona congelada (warning si
                difiere). El entorno elegido queda en
                ``identity["environment"]``.
        """
        from antibrow import launch as _sdk_launch
        from antibrow.errors import LicenseError

        # proxy de ESTA sesion: se resuelve ANTES de crear nada en disco
        # (la plantilla y sus placeholders no conocen proveedor alguno)
        session_proxy = self.proxy
        sid = None
        resolved_country = (str(country).strip().lower() if country
                            else self.country)
        if session_proxy:
            if "{country}" in session_proxy and not resolved_country:
                raise ValueError(
                    "tu proxy trae {country} pero no hay pais: pasa "
                    "country= al constructor (default) o a "
                    "new_session(country=...)")
            if "{session}" in session_proxy:
                sid = (re.sub(r"\s+", "-", str(session_id).strip())
                       if session_id else uuid.uuid4().hex[:12])
                session_proxy = session_proxy.replace("{session}", sid)
            if "{country}" in session_proxy:
                session_proxy = session_proxy.replace(
                    "{country}", resolved_country)

        # entorno de llegada de ESTA sesion
        env, env_mode, rf_downgraded = self._pick_environment(environment)
        identity = self.prepare_session(
            device=device, profile=profile, label=label, ua_mode=env_mode)
        directory = Path(identity["profile_dir"])
        if rf_downgraded:
            identity["warnings"].append(
                "facebook_app con real_fingerprint: sin builds server, "
                "cayo a chrome_facebook (la historia queda coherente)")
        # verdad fisica post-persona: el label sigue al UA que el sitio
        # va a ver (un webview sin build cae a browser y el entorno se
        # autocorrige a chrome_facebook). En perfiles reutilizados la
        # persona congelada manda — no se re-sortea.
        frozen_env = environment_of_ua(identity["ua"])
        if identity["reused"] and frozen_env != env and environment is not None:
            identity["warnings"].append(
                "environment={0!r} pedido pero la persona congelada es "
                "{1} — la persona gana (crea un perfil nuevo para ese "
                "entorno)".format(environment, frozen_env))
        env = frozen_env
        identity["environment"] = env
        if self.allow_domains and not self.proxy:
            identity["warnings"].append(
                "allow_domains sin proxy: ruteo inactivo — solo "
                "guard/captura aplican")
        if country and not self.proxy:
            identity["warnings"].append(
                "country sin proxy: ignorado — no hay exit que pinear")
        elif country and "{country}" not in (self.proxy or ""):
            identity["warnings"].append(
                "country pasado pero el proxy no trae {country}: el pais "
                "queda como lo fije tu plantilla")
        if sid:
            identity["proxy_session"] = sid
        if resolved_country and self._proxy_template:
            identity["proxy_country"] = resolved_country
        forwarder = None
        if self.firewall:
            from .forwarder import SplitForwarder
            from antibrow.proxy import parse_proxy
            upstream = parse_proxy(session_proxy)
            if upstream.scheme not in ("http", "socks5", "socks"):
                raise ValueError(
                    "firewall: upstream {0!r} no soportado — usar http:// "
                    "o socks5://".format(upstream.scheme))
            allow_hosts = set(self.allow_domains)
            if self.geo_probe:
                try:
                    from antibrow.geoip import geo_targets
                    allow_hosts |= {t.host for t in geo_targets()}
                except Exception:
                    pass  # sin hosts del probe: el geoip saldria directo
            forwarder = SplitForwarder(
                upstream, allow_hosts, stall_timeout=self.stall_timeout)
            forwarder.start()
        launch_kwargs: Dict[str, Any] = dict(
            profile=identity["profile"],
            profile_dir=str(directory),
            proxy=forwarder.url if forwarder is not None else session_proxy,
            headless=self.headless,
            focus_window=self.focus_window,
            # geoip a traves del forwarder: el probe sube al upstream por
            # la allowlist interna (reloj/WebRTC alineados a la exit).
            geoip=(self.geo_probe if forwarder is not None else True),
            label=label or identity["profile"],
            sync=False,   # las sesiones de esta lib son locales
            timeout=self.timeout,
            api_key=self.api_key,
        )
        if self.real_fingerprint:
            # Solo al crear: si el perfil ya tiene persona, el SDK ignora
            # el flag (persona congelada al crear) y esto es un no-op.
            launch_kwargs["real_fingerprint"] = True
            launch_kwargs["device_type"] = "android"
        try:
            handle = _sdk_launch(**launch_kwargs)
        except LicenseError:
            if forwarder is not None:
                forwarder.stop()
            raise RuntimeError(
                "Sin ANTIBROW_API_KEY el kernel no arranca. "
                "python -m antibrow login (o exporta la variable, o pasa "
                "api_key= al constructor). "
                "La identidad {0} ya quedo creada: relanza "
                "con new_session(profile={0!r}) cuando tengas la key.".format(
                    identity["profile"]))
        except BaseException:
            if forwarder is not None:
                forwarder.stop()
            raise
        handle.identity = identity
        handle.profile_name = identity["profile"]
        handle.device = device
        if self.real_fingerprint:
            self._fill_identity_from_persona(identity, handle.persona)
        if self.guard or self.referer is not None:
            from .firewall import TrafficRecorder
            recorder = TrafficRecorder(
                capture=self.capture,
                blocked_patterns=self.blocked_patterns,
                on_request=self.on_request,
                maxlen=self.traffic_maxlen,
                referer=self.referer)
            try:
                recorder.attach(handle)
            except Exception as exc:
                identity["warnings"].append(
                    "captura/guard no instalado: {0}".format(exc))
            else:
                handle.traffic = recorder.traffic
                handle.recorder = recorder
        if env == ENV_FACEBOOK_APP:
            # coherencia webview nivel CDP: brands "Android WebView" y
            # headers de app en cada pagina (popups incluidos) — ver
            # environments.AppCoherence para el porque de cada pieza.
            coherence = AppCoherence(
                ua=identity["ua"], app_headers=self.app_headers)
            try:
                coherence.attach(handle)
                handle.app_coherence = coherence
            except Exception as exc:
                identity["warnings"].append(
                    "coherencia webview no instalada: {0}".format(exc))
        if forwarder is not None:
            handle.routing_log = forwarder.routing_log
            handle.forwarder = forwarder
            _original_close = handle.close

            def _close_with_network(*_args, **_kwargs):
                try:
                    _original_close(*_args, **_kwargs)
                finally:
                    forwarder.stop()

            handle.close = _close_with_network
        return handle

    def _fill_identity_from_persona(
        self, identity: Dict[str, Any], persona: Any
    ) -> None:
        """Modo server: completa el identity desde la persona congelada.

        Los campos de corpus (name/brand/soc/build/conf) no existen en
        una identidad server — quedan en ``None``.
        """
        identity["ua"] = persona.ua
        identity["model"] = getattr(persona, "android_model", None)
        identity["gpu"] = persona.gpu_renderer
        identity["screen"] = [persona.screen_w, persona.screen_h]
        identity["dpr"] = persona.device_pixel_ratio
        if persona.device_memory:
            identity["deviceMemory"] = min(persona.device_memory, 8)
        if persona.hardware_concurrency:
            identity["cores"] = persona.hardware_concurrency
        match = re.search(r"Android (\d+)", persona.ua or "")
        identity["android"] = int(match.group(1)) if match else None

    # ------------------------------------------------------------------
    # mantenimiento
    # ------------------------------------------------------------------
    def sessions_on_disk(self) -> List[Path]:
        """Perfiles de esta libreria presentes en disco."""
        if not self.sessions_root.exists():
            return []
        return sorted(p for p in self.sessions_root.iterdir() if p.is_dir())

    def prune(self, older_than_days: int = 7) -> int:
        """Borra perfiles viejos de ESTA libreria (nada mas).

        Los perfiles persisten para ser relanzables; nada se borra solo.
        Correlo solo con las sesiones cerradas: un directorio abierto no
        se toca, pero borras su almacenamiento si la sesion viva.
        """
        cutoff = time.time() - older_than_days * 86400
        removed = 0
        for path in self.sessions_on_disk():
            try:
                if path.stat().st_mtime < cutoff:
                    shutil.rmtree(path)
                    removed += 1
            except OSError:
                pass
        return removed

    def stats(self) -> Dict[str, Any]:
        from .devices import space_summary
        info: Dict[str, Any] = {
            "kernel": self._kernel,
            "proxy": "set" if self.proxy else "REAL IP (sin proxy)",
            "sticky": self._proxy_template,
            "country": self.country or "-",
            "ua_mode": self.ua_mode,
            "environments": (
                dict(self.env_probabilities) if self.env_probabilities
                else {(ENV_FACEBOOK_APP if self.ua_mode == "webview"
                       else ENV_CHROME_FACEBOOK): 1.0}),
            "min_conf": self.min_conf,
            "api_key": "explicit" if self.api_key else "env/license.key",
            "real_fingerprint": self.real_fingerprint,
            "routing": ("split-forwarder" if self.firewall else
                        "inactivo (sin proxy)" if self.allow_domains else
                        "passthrough"),
            "allow_domains": len(self.allow_domains),
            "blocked_patterns": len(self.blocked_patterns),
            "capture": self.capture or "off",
            "referer": self.referer or "off",
            "sessions_on_disk": len(self.sessions_on_disk()),
            "corpus": space_summary(),
        }
        try:
            from antibrow.license import get_license_token
            info["plan_concurrency"] = get_license_token(self.api_key, None).mi
        except Exception:
            pass  # sin licencia resuelta se omite el campo, no se rompe
        return info


__all__ = ["MobileAntiBrow", "FakeDevice"]
