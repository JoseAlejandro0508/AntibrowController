"""Parsing del HTML server-renderizado de ipscore.me/check/<ip>.

Funciones PURAS: HTML adentro, modelos afuera. Cero red, cero estado.
Asi el parsing se testea offline con fixtures (HTML real capturado) y el
checker queda trivial de razonar.

Notas de donde sale cada dato:
- Score y nivel de riesgo:   .ip-header-right .ip-risk-score / .risk-badge
- ISP / ASN / subnet:       .dash-card "ISP Information" -> .dash-row
- Ubicacion:                details.ip-expand "Location Details"
- Flags (proxy/tor/abuse):  .ip-flag-card
- Desglose por fuente:      JS inline `riskSources = [{label,score,color}...]`
- Coordenadas:              JS inline `var lat = ...; var lng = ...;`
- Network/Overall Score:    JS inline `var ns = ...;`
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from bs4 import BeautifulSoup, FeatureNotFound

from .exceptions import ParseError
from .models import (
    IPCheckResult,
    ISPInfo,
    Location,
    RiskFlag,
    RiskSource,
    Security,
)

_FLAG_LABELS = {
    "Proxy / VPN": "proxy_vpn",
    "Tor Network": "tor",
    "Abuse / Blacklist": "abuse_blacklist",
}

_RE_RISK_SOURCES = re.compile(
    r'\{\s*label\s*:\s*"([^"]+)"\s*,\s*score\s*:\s*(\d+)\s*,\s*color\s*:\s*"([^"]+)"\s*\}'
)
_RE_LAT = re.compile(r"var\s+lat\s*=\s*(-?\d+(?:\.\d+)?)\s*;")
_RE_LNG = re.compile(r"var\s+lng\s*=\s*(-?\d+(?:\.\d+)?)\s*;")
_RE_NETWORK_SCORE = re.compile(r"var\s+ns\s*=\s*(\d+)\s*;")
_RE_BLACKLISTS = re.compile(r"listed on (\d+) blacklist", re.IGNORECASE)
_RE_COUNTRY = re.compile(r"^\[([A-Z]{2})\]\s*(.*)$")
_RE_COORDS_ROW = re.compile(r"(-?\d+(?:\.\d+)?)°[EW]\s*,\s*(-?\d+(?:\.\d+)?)°[NS]")
# Simbolos/emojis que el sitio mete en labels y flags (checkmarks, ⊗, 🌐...)
_RE_SYMBOLS = re.compile(r"[\u2100-\u2BFF\U0001F000-\U0001FAFF\uFE0F]")
_RE_INT = re.compile(r"\d+")


def parse_check_page(html: str, *, ip: str, source_url: str | None = None) -> IPCheckResult:
    """Parsea la pagina de check de una IP.

    Levanta ParseError si el layout cambio tanto que no encontramos el
    score (el dato minimo e irrenunciable).
    """
    soup = _make_soup(html)

    score_el = soup.select_one(".ip-header-right .ip-risk-score") or soup.select_one(
        ".ip-risk-score"
    )
    if score_el is None or not _RE_INT.search(score_el.get_text()):
        raise ParseError(
            "No se encontro el score de riesgo (.ip-risk-score). "
            "Cambio el layout de ipscore.me o la pagina no es un check valido."
        )
    risk_score = int(_RE_INT.search(score_el.get_text()).group())

    badge_el = soup.select_one(".ip-header-right .risk-badge")
    risk_level = badge_el.get_text(strip=True) if badge_el else None

    score_classes = score_el.get("class") or []
    risk_classification = next(
        (cls.removeprefix("risk-") for cls in score_classes if cls.startswith("risk-")),
        None,
    )

    risk_sources = [
        RiskSource(source=label, score=int(score), color=color)
        for label, score, color in _RE_RISK_SOURCES.findall(html)
    ]

    network_score_match = _RE_NETWORK_SCORE.search(html)
    network_score = int(network_score_match.group(1)) if network_score_match else None

    flags = _parse_flags(soup)

    isp_rows = _card_rows(soup, "ISP Information")
    isp = ISPInfo(
        isp=isp_rows.get("ISP"),
        organization=isp_rows.get("Organization"),
        asn=isp_rows.get("ASN"),
        connection_type=isp_rows.get("Connection Type"),
        hostname=isp_rows.get("Hostname"),
        subnet=isp_rows.get("Subnet"),
        ip_version=isp_rows.get("IP Version"),
        type=isp_rows.get("Type"),
    )

    location = _parse_location(html, _location_rows(soup))

    security_rows = _security_rows(soup)
    reputation_raw = security_rows.get("Reputation Score")
    reputation_match = _RE_INT.search(reputation_raw) if reputation_raw else None
    security = Security(
        dnssec=security_rows.get("DNSSEC"),
        ssl_support=security_rows.get("SSL Support"),
        reputation_score=int(reputation_match.group()) if reputation_match else None,
    )

    summary = [li.get_text(strip=True) for li in soup.select(".summary-item")]
    blacklists_count = None
    for item in summary:
        match = _RE_BLACKLISTS.search(item)
        if match:
            blacklists_count = int(match.group(1))
            break

    stats = _stats(soup)
    meta: dict[str, Any] = {
        "source_url": source_url,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "analysis_time": stats.get("Analysis Time"),
        "databases_checked": _to_int(stats.get("Databases Checked")),
        "services_tested": _to_int(stats.get("Services Tested")),
        "last_updated": stats.get("Last Updated"),
        "performance": _performance(soup),
    }

    return IPCheckResult(
        ip=ip,
        risk_score=risk_score,
        risk_level=risk_level,
        risk_classification=risk_classification,
        flags=flags,
        risk_sources=risk_sources,
        blacklists_count=blacklists_count,
        summary=summary,
        isp=isp,
        location=location,
        security=security,
        network_score=network_score,
        meta=meta,
    )


# --------------------------------------------------------------------------
# Helpers: cada uno extrae una seccion especifica del layout actual.
# Si ipscore.me cambia de diseno, estos helpers son los unicos que se tocan.
# --------------------------------------------------------------------------


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except FeatureNotFound:
        return BeautifulSoup(html, "html.parser")


def _row_texts(container) -> dict[str, str]:
    """{"Label": "Value"} por cada .dash-row; el valor es el ultimo span."""
    rows: dict[str, str] = {}
    for row in container.select(".dash-row"):
        spans = row.find_all("span", recursive=False)
        if len(spans) >= 2:
            rows[spans[0].get_text(strip=True)] = spans[-1].get_text(strip=True)
    return rows


def _card_rows(soup, title: str) -> dict[str, str]:
    """Las filas del .dash-card cuyo encabezado h3 dice `title`."""
    for card in soup.select(".dash-card"):
        header = card.select_one(".dash-card-header h3")
        if header and header.get_text(strip=True) == title:
            return _row_texts(card)
    return {}


def _location_rows(soup) -> dict[str, str]:
    for details in soup.select("details.ip-expand"):
        summary = details.select_one("summary")
        if summary and summary.get_text(strip=True).startswith("Location Details"):
            return _row_texts(details)
    return {}


def _security_rows(soup) -> dict[str, str]:
    rows: dict[str, str] = {}
    for row in soup.select(".security-row"):
        spans = row.find_all("span", recursive=False)
        if len(spans) == 2:
            rows[spans[0].get_text(strip=True)] = spans[1].get_text(strip=True)
    return rows


def _parse_flags(soup) -> dict[str, RiskFlag]:
    flags: dict[str, RiskFlag] = {}
    for card in soup.select(".ip-flag-card"):
        label_el = card.select_one(".ip-flag-label")
        value_el = card.select_one(".ip-flag-value")
        if label_el is None or value_el is None:
            continue
        classes = value_el.get("class") or []
        detected = any(
            cls.startswith("ip-flag-") and cls not in ("ip-flag-value", "ip-flag-ok")
            for cls in classes
        )
        raw = _RE_SYMBOLS.sub("", value_el.get_text(strip=True)).strip()
        key = _FLAG_LABELS.get(label_el.get_text(strip=True))
        if key:
            flags[key] = RiskFlag(detected=detected, raw=raw)
    return flags


def _parse_location(html: str, rows: dict[str, str]) -> Location:
    country_raw = rows.get("Country")
    country_code: str | None = None
    country = country_raw
    if country_raw:
        match = _RE_COUNTRY.match(country_raw)
        if match:
            country_code, country = match.group(1), match.group(2)

    latitude: float | None = None
    longitude: float | None = None
    lat_match = _RE_LAT.search(html)
    lng_match = _RE_LNG.search(html)
    if lat_match and lng_match:
        latitude = float(lat_match.group(1))
        longitude = float(lng_match.group(1))
        if latitude == 0.0 and longitude == 0.0:
            # El sitio usa 0,0 como "sin ubicacion" (su propio JS lo hace)
            latitude = longitude = None
    else:
        coords_raw = rows.get("Coordinates")
        if coords_raw:
            match = _RE_COORDS_ROW.search(coords_raw)
            if match:
                longitude = float(match.group(1))
                latitude = float(match.group(2))

    return Location(
        city=rows.get("City"),
        country=country,
        country_code=country_code,
        latitude=latitude,
        longitude=longitude,
        timezone=rows.get("Timezone"),
        accuracy=rows.get("Accuracy"),
        gdpr_applicable=rows.get("GDPR Applicable"),
        sanctioned_country=rows.get("Sanctioned Country"),
        privacy_rating=rows.get("Privacy Rating"),
    )


def _stats(soup) -> dict[str, str]:
    stats: dict[str, str] = {}
    for stat in soup.select(".ip-stat"):
        value_el = stat.select_one(".ip-stat-value")
        label_el = stat.select_one(".ip-stat-label")
        if value_el and label_el:
            stats[label_el.get_text(strip=True)] = value_el.get_text(strip=True)
    return stats


def _performance(soup) -> dict[str, str]:
    performance: dict[str, str] = {}
    for row in soup.select(".perf-row"):
        label_el = row.select_one(".perf-label")
        time_el = row.select_one(".perf-time")
        if label_el and time_el:
            label = _RE_SYMBOLS.sub("", label_el.get_text(" ", strip=True)).strip()
            performance[label] = time_el.get_text(strip=True)
    return performance


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    match = _RE_INT.search(value)
    return int(match.group()) if match else None
