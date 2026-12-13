"""Orquestador: valida la IP -> pide proxy al proveedor -> request -> parse.

Responsabilidades separadas:
- `parser.py` : HTML -> modelos (puro, testeable offline)
- `proxies.py`: de donde sale el proximo proxy (puerto + adaptadores)
- aca        : politica de reintentos, headers y manejo de errores HTTP

Politica de reintentos: ante cualquier fallo de red/bloqueo/429 se reporta
el proxy caido al proveedor (si implementa FailureReporter) y se reintenta
con el PROXIMO proxy de la rotacion. Un ParseError NO reintenta: si el
layout cambio, falla igual con cualquier proxy, no tiene sentido.
"""

from __future__ import annotations

import ipaddress
import time

import requests

from .exceptions import (
    BlockedError,
    FetchError,
    InvalidIPError,
    IPCheckerError,
    NoProxyAvailableError,
    RateLimitedError,
)
from .models import IPCheckResult
from .parser import parse_check_page
from .proxies import FailureReporter, ProxyInfo, ProxyProvider

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# Marcadores tipicos de una challenge page de Cloudflare
_CHALLENGE_MARKERS = (
    "cf-chl",
    "challenge-platform",
    "Just a moment",
    "cf-browser-verification",
    "Enable JavaScript and cookies to continue",
)


def _is_challenge(html: str) -> bool:
    return any(marker in html for marker in _CHALLENGE_MARKERS)


class IPChecker:
    """Cliente de ipscore.me con proxys rotativos.

    Ejemplo:
        provider = StaticProxyProvider([
            "http://usuario:clave@gate1.vendor.com:8000",
            "http://usuario:clave@gate2.vendor.com:8000",
        ])
        checker = IPChecker(proxy_provider=provider)
        resultado = checker.check_ip("206.1.83.199")
        print(resultado.risk_score)  # 0-100
        print(resultado.to_json())   # todo el detalle

    Sin provider, check_ip exige proxy y levanta NoProxyAvailableError
    (los proxys son parte del requisito: ipscore.me limita por IP). Para
    pruebas locales sin proxy: allow_direct_fallback=True.
    """

    def __init__(
        self,
        proxy_provider: ProxyProvider | None = None,
        *,
        timeout: float = 15.0,
        max_retries: int = 3,
        retry_backoff: float = 2.0,
        allow_direct_fallback: bool = False,
        base_url: str = "https://ipscore.me",
        session: requests.Session | None = None,
    ) -> None:
        if max_retries < 1:
            raise ValueError("max_retries tiene que ser >= 1.")
        self._provider = proxy_provider
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._allow_direct_fallback = allow_direct_fallback
        self._base_url = base_url.rstrip("/")
        self._session = session if session is not None else requests.Session()

    def check_ip(self, ip: str) -> IPCheckResult:
        """Chequea una IP y devuelve todo el analisis como IPCheckResult.

        - InvalidIPError: la IP no es IPv4/IPv6 valida
        - NoProxyAvailableError: sin proveedor/fallback, o todos en cooldown
        - BlockedError / RateLimitedError / FetchError: agoto los reintentos
        - ParseError: el layout del sitio cambio (no se reintenta)
        """
        try:
            address = ipaddress.ip_address(str(ip).strip())
        except ValueError as error:
            raise InvalidIPError(f"'{ip}' no es una direccion IPv4/IPv6 valida.") from error

        target = str(address)  # normalizada (ej: IPv6 comprimida)
        last_error: BaseException | None = None

        for attempt in range(1, self._max_retries + 1):
            proxy = self._next_proxy()
            try:
                return self._check_once(target, proxy)
            except FetchError as error:
                last_error = error
                self._report_failure(proxy)
                if attempt < self._max_retries:
                    self._wait_before_retry(attempt, error)

        raise last_error if last_error is not None else IPCheckerError(
            "check_ip fallo sin causa registrada."
        )

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _check_once(self, ip: str, proxy: ProxyInfo | None) -> IPCheckResult:
        url = f"{self._base_url}/check/{ip}"
        proxies = proxy.as_requests_proxies() if proxy is not None else None
        try:
            response = self._session.get(
                url,
                headers=DEFAULT_HEADERS,
                timeout=self._timeout,
                proxies=proxies,
            )
        except requests.exceptions.InvalidSchema as error:
            raise FetchError(
                f"Esquema de proxy no soportado (SOCKS sin PySocks? instalalo "
                f"con: pip install 'requests[socks]'): {error}"
            ) from error
        except requests.RequestException as error:
            raise FetchError(
                f"Error de red via {self._proxy_label(proxy)}: {error}"
            ) from error

        if response.status_code == 429:
            raise RateLimitedError(
                f"ipscore.me devolvio 429 (limite de solicitudes) via "
                f"{self._proxy_label(proxy)}. Rota de proxy o espera un rato.",
                retry_after=response.headers.get("Retry-After"),
            )
        if response.status_code in (403, 503):
            raise BlockedError(
                f"ipscore.me bloqueo la solicitud (HTTP {response.status_code}) "
                f"via {self._proxy_label(proxy)}. Proba con otro proxy.",
                status_code=response.status_code,
            )
        if response.status_code != 200:
            raise FetchError(
                f"HTTP inesperado {response.status_code} via {self._proxy_label(proxy)}.",
                status_code=response.status_code,
            )
        if _is_challenge(response.text):
            raise BlockedError(
                f"Cloudflare challenge detectado via {self._proxy_label(proxy)}. "
                f"Los proxies datacenter levantan sospecha; proba residenciales.",
            )
        return parse_check_page(response.text, ip=ip, source_url=url)

    def _next_proxy(self) -> ProxyInfo | None:
        if self._provider is None:
            if self._allow_direct_fallback:
                return None
            raise NoProxyAvailableError(
                "No hay proxy provider configurado. Pasa un ProxyProvider "
                "(ej. StaticProxyProvider) o, solo para pruebas locales, "
                "usa IPChecker(allow_direct_fallback=True)."
            )
        proxy = self._provider.next_proxy()
        if proxy is None:
            if self._allow_direct_fallback:
                return None
            raise NoProxyAvailableError(
                "El proveedor no tiene proxys disponibles "
                "(todos en cooldown o lista agotada?)."
            )
        return proxy

    def _report_failure(self, proxy: ProxyInfo | None) -> None:
        if proxy is None or self._provider is None:
            return
        if isinstance(self._provider, FailureReporter):
            self._provider.report_failure(proxy)

    def _wait_before_retry(self, attempt: int, error: FetchError) -> None:
        wait = self._retry_backoff * (2 ** (attempt - 1))
        if isinstance(error, RateLimitedError) and error.retry_after is not None:
            try:
                wait = float(error.retry_after)
            except (TypeError, ValueError):
                pass  # Retry-After no numerico -> backoff exponencial
        time.sleep(min(wait, 60.0))

    @staticmethod
    def _proxy_label(proxy: ProxyInfo | None) -> str:
        return proxy.url if proxy is not None else "conexion directa"
