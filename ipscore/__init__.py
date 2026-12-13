"""ipscore -- scraper de ipscore.me con proxys rotativos.

Uso rapido:

    from ipscore import IPChecker, StaticProxyProvider

    provider = StaticProxyProvider([
        "http://usuario:clave@gate1.vendor.com:8000",
        "http://usuario:clave@gate2.vendor.com:8000",
    ])
    checker = IPChecker(proxy_provider=provider)
    resultado = checker.check_ip("206.1.83.199")
    print(resultado.risk_score)   # 0-100 (100 = mucho riesgo)
    print(resultado.to_json())    # todo el detalle
"""

from __future__ import annotations

from typing import Any

from .checker import IPChecker
from .exceptions import (
    BlockedError,
    FetchError,
    InvalidIPError,
    IPCheckerError,
    NoProxyAvailableError,
    ParseError,
    RateLimitedError,
)
from .models import IPCheckResult, ISPInfo, Location, RiskFlag, RiskSource, Security
from .proxies import FailureReporter, ProxyInfo, ProxyProvider, StaticProxyProvider

__version__ = "0.1.0"

__all__ = [
    "IPChecker",
    "IPCheckResult",
    "ISPInfo",
    "Location",
    "RiskFlag",
    "RiskSource",
    "Security",
    "ProxyInfo",
    "ProxyProvider",
    "FailureReporter",
    "StaticProxyProvider",
    "IPCheckerError",
    "InvalidIPError",
    "FetchError",
    "BlockedError",
    "RateLimitedError",
    "NoProxyAvailableError",
    "ParseError",
    "check_ip",
    "__version__",
]


def check_ip(
    ip: str,
    proxy_provider: ProxyProvider | None = None,
    **options: Any,
) -> IPCheckResult:
    """Atajo para chequear una sola IP.

    Si vas a chequear muchas IPs, instancia `IPChecker` una sola vez y
    reutilizalo: reusa la conexion HTTP y el estado de rotacion de proxys.
    """
    return IPChecker(proxy_provider=proxy_provider, **options).check_ip(ip)
