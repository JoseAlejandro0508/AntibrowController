"""Excepciones especificas de la libreria ipscore.

Jerarquia simple y con intencion: todo lo que lance la libreria hereda de
IPCheckerError, para que el consumidor pueda atrapar TODO con una sola
clase, o afinar por tipo de fallo.
"""


class IPCheckerError(Exception):
    """Error base de la libreria. Toda excepcion propia hereda de aca."""


class InvalidIPError(IPCheckerError):
    """La IP recibida no es una direccion IPv4/IPv6 valida."""


class NoProxyAvailableError(IPCheckerError):
    """El proveedor de proxys no tiene proxys disponibles en este momento.

    Tipico: todos los proxys estan en cooldown porque fallaron, o no se
    configuro ningun proveedor y no se habilito allow_direct_fallback.
    """


class FetchError(IPCheckerError):
    """Fallo a nivel HTTP/red al pedirle la pagina a ipscore.me."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class BlockedError(FetchError):
    """ipscore.me / Cloudflare bloqueo la solicitud (403, 503 o challenge).

    El checker rota automaticamente al siguiente proxy cuando pasa esto.
    """


class RateLimitedError(FetchError):
    """429: se supero el limite de solicitudes desde la IP de salida.

    Justamente el motivo de existir de los proxys rotativos.
    """

    def __init__(self, message: str, retry_after: str | None = None) -> None:
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


class ParseError(IPCheckerError):
    """El HTML no tiene la estructura esperada (cambio el layout del sitio?)."""
