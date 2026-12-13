"""Modelos de datos: lo que devuelve un check de IP.

Dataclasses del stdlib (cero dependencias extra): `to_dict()` usa `asdict`
recursivamente y `to_json()` serializa directo. Si mas adelante queres
exponerlos via FastAPI, envolverlos en Pydantic es trivial.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RiskFlag:
    """Flag binario de riesgo, ej. deteccion de proxy/VPN.

    `raw` guarda el texto exacto que muestra el sitio ("Detected",
    "Not Tor", ...) para no perder informacion.
    """

    detected: bool
    raw: str


@dataclass
class RiskSource:
    """Puntaje de riesgo reportado por una fuente individual (IPQS, AbuseIPDB, ...)."""

    source: str
    score: int
    color: str


@dataclass
class ISPInfo:
    isp: str | None
    organization: str | None
    asn: str | None
    connection_type: str | None
    hostname: str | None
    subnet: str | None
    ip_version: str | None
    type: str | None


@dataclass
class Location:
    city: str | None
    country: str | None
    country_code: str | None
    latitude: float | None
    longitude: float | None
    timezone: str | None
    accuracy: str | None
    # El sitio muestra "GDPR Applicable" y "Sanctioned Country" como
    # checkmarks segun su propio criterio visual. Guardamos el valor crudo
    # ("checkmark") para no inventar una semantica que el sitio no declara
    # explicitamente.
    gdpr_applicable: str | None
    sanctioned_country: str | None
    privacy_rating: str | None


@dataclass
class Security:
    dnssec: str | None
    ssl_support: str | None
    reputation_score: int | None


@dataclass
class IPCheckResult:
    """Resultado completo del analisis de una IP en ipscore.me.

    OJO con `blacklists_count`: verificado contra el HTML crudo que el
    propio sitio lo renderiza de forma incoherente (IPs limpias con score 0
    aparecen "listed on 4/11 blacklist(s)" y una VPN critica en 1). NO es un
    bug de este parser -- es data rota del sitio. Senales confiables:
    risk_score, risk_sources (IPQS/AbuseIPDB/...), flags e isp.type
    ("Residential IP" vs "Proxy IP").
    """

    ip: str
    risk_score: int
    risk_level: str | None
    risk_classification: str | None
    flags: dict[str, RiskFlag]
    risk_sources: list[RiskSource]
    blacklists_count: int | None
    summary: list[str]
    isp: ISPInfo
    location: Location
    security: Security
    network_score: int | None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Todo el resultado como dict anidado (listo para jsonify)."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serializacion JSON completa del resultado."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, default=str)
