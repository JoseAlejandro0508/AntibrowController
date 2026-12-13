"""Proxys rotativos: el puerto (Protocol) y sus adaptadores.

El contrato del puerto es `ProxyProvider`: cualquier objeto que implemente
`next_proxy() -> ProxyInfo | None` sirve -- no hace falta heredar de nada
(tipado estructural). Si ademas implementa `report_failure()`, el checker
le avisa cuando un proxy falla para que pueda marcarlo/enfriarlo.

La libreria trae `StaticProxyProvider` (lista fija con round-robin/random y
cooldown). Para un vendor con API dinamica de proxys, implementas el mismo
contrato -- mirá el README, seccion "Proveedor custom".
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Literal, Protocol, Sequence, runtime_checkable
from urllib.parse import urlparse

__all__ = ["ProxyInfo", "ProxyProvider", "FailureReporter", "StaticProxyProvider"]

_ALLOWED_SCHEMES = ("http", "https", "socks5", "socks5h")


@dataclass(frozen=True)
class ProxyInfo:
    """Un proxy listo para usar, con credenciales incluidas si las tiene.

    Formatos validos:
        http://usuario:clave@host:puerto
        https://host:puerto
        socks5://host:puerto    (requiere `pip install "requests[socks]"`)
    """

    url: str

    def as_requests_proxies(self) -> dict[str, str]:
        """El formato que espera `requests.Session.get(proxies=...)`."""
        return {"http": self.url, "https": self.url}


@runtime_checkable
class ProxyProvider(Protocol):
    """Puerto: entrega el proximo proxy (o None si no hay disponible)."""

    def next_proxy(self) -> ProxyInfo | None: ...


@runtime_checkable
class FailureReporter(Protocol):
    """Puerto OPCIONAL: avisame cuando un proxy fallo.

    El checker lo consulta con isinstance(provider, FailureReporter); un
    proveedor custom que no lo implemente sigue siendo 100% valido.
    """

    def report_failure(self, proxy: ProxyInfo) -> None: ...


class StaticProxyProvider:
    """Adaptador simple: rota sobre una lista fija de proxys.

    - rotation="round-robin": p1, p2, p3, p1, p2, ... (determinista)
    - rotation="random":      elige al azar entre los disponibles

    Cuando el checker reporta un fallo, el proxy entra en cooldown durante
    `cooldown_seconds` y no se vuelve a entregar hasta que expire. Si todos
    estan en cooldown, `next_proxy()` devuelve None (y el checker levanta
    NoProxyAvailableError, o cae a conexion directa si configuraste
    allow_direct_fallback=True).
    """

    def __init__(
        self,
        proxies: Sequence[str],
        rotation: Literal["round-robin", "random"] = "round-robin",
        cooldown_seconds: float = 60.0,
    ) -> None:
        if not proxies:
            raise ValueError(
                "StaticProxyProvider necesita al menos un proxy. "
                "Si queres conexion directa, no pases provider y usa "
                "IPChecker(allow_direct_fallback=True)."
            )
        if rotation not in ("round-robin", "random"):
            raise ValueError(
                f"rotation invalida: {rotation!r} (usa 'round-robin' o 'random')"
            )
        self._proxies = [ProxyInfo(url=self._validate(url)) for url in proxies]
        self._rotation = rotation
        self._cooldown_seconds = cooldown_seconds
        self._cursor = 0
        self._failed_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def next_proxy(self) -> ProxyInfo | None:
        with self._lock:
            if self._rotation == "random":
                available = [
                    proxy for proxy in self._proxies if not self._is_cooling_down(proxy)
                ]
                return random.choice(available) if available else None

            total = len(self._proxies)
            for _ in range(total):
                proxy = self._proxies[self._cursor % total]
                self._cursor += 1
                if not self._is_cooling_down(proxy):
                    return proxy
            return None

    def report_failure(self, proxy: ProxyInfo) -> None:
        """Marca el proxy como fallido: entra en cooldown."""
        with self._lock:
            self._failed_at[proxy.url] = time.monotonic()

    def _is_cooling_down(self, proxy: ProxyInfo) -> bool:
        failed_at = self._failed_at.get(proxy.url)
        if failed_at is None:
            return False
        return (time.monotonic() - failed_at) < self._cooldown_seconds

    @staticmethod
    def _validate(url: str) -> str:
        candidate = url.strip()
        parsed = urlparse(candidate)
        if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.netloc:
            raise ValueError(
                f"Proxy invalido: {url!r}. Formato esperado: "
                f"esquema://[usuario:clave@]host:puerto "
                f"(esquemas: {', '.join(_ALLOWED_SCHEMES)})."
            )
        return candidate
