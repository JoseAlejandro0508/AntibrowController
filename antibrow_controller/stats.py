"""Estadisticas: trafico bajo proxy, pasteles SVG y velocidades.

Todo server-side y sin dependencias:
- ``summarize_proxy_traffic`` — del routing_log del forwarder del
  nucleo a un dict {host: bytes}. Cada entry tiene la decision
  ("proxy"|"direct"): solo la decision "proxy" cuenta (esa es la
  garantia de cero bytes del forwarder — lo directo nunca toco el
  upstream).
- ``pie_svg`` — pastel en SVG puro: la UI lo refresca con un <img>
  cache-bust, sin JS de charts ni node_modules.
- ``format_bytes`` — legible para humanos.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .db import db


# ----------------------------------------------------------------------
# trafico
# ----------------------------------------------------------------------
def summarize_proxy_traffic(routing_log: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """routing_log -> {host: bytes bajo proxy}.

    Los entries viven desde que NACE la conexion y los bytes finales
    se asignan al morir: llamar DESPUES de cerrar la sesion.
    """
    hosts: Dict[str, int] = {}
    for entry in routing_log or ():
        if entry.get("decision") != "proxy":
            continue
        total = int(entry.get("bytes_up") or 0) + int(entry.get("bytes_down") or 0)
        if total <= 0:
            continue
        host = str(entry.get("host") or "?")
        hosts[host] = hosts.get(host, 0) + total
    return hosts


def format_bytes(value: float) -> str:
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return "{0:.0f} {1}".format(value, unit)
            return "{0:.2f} {1}".format(value, unit)
        value /= 1024.0
    return "{0:.2f} TB".format(value)


# ----------------------------------------------------------------------
# pastel SVG (server-side, cero deps)
# ----------------------------------------------------------------------
_PALETTE = (
    "oklch(0.68 0.155 258)", "oklch(0.76 0.155 155)", "oklch(0.8 0.135 80)",
    "oklch(0.68 0.185 25)", "oklch(0.72 0.13 310)", "oklch(0.75 0.12 195)",
    "oklch(0.78 0.15 45)", "oklch(0.7 0.14 340)", "oklch(0.74 0.14 130)",
    "oklch(0.66 0.02 258)",
)


def pie_svg(data: Dict[str, float], *, size: int = 220,
            title: str = "", unit: str = "count") -> str:
    """Donut SVG con leyenda al lado. data: {etiqueta: valor}.

    unit: "count" (el centro muestra el total entero) o "bytes"
    (el centro muestra el total en formato legible).
    """
    total = sum(max(0.0, float(v)) for v in data.values())
    width = size + 250  # espacio para la leyenda
    height = max(size, 30 + 26 * len(data))

    if total <= 0:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"'
            ' viewBox="0 0 {w} {h}"><circle cx="{c}" cy="{c}" r="{r}"'
            ' fill="none" stroke="oklch(0.29 0.02 258)" stroke-width="34"/>'
            '<text x="{c}" y="{c}" fill="oklch(0.5 0.013 258)" font-size="13"'
            ' text-anchor="middle" font-family="sans-serif">sin datos</text>'
            '</svg>'.format(w=width, h=height, c=size // 2, r=size // 2 - 20))

    radius = size / 2 - 18
    center = size / 2
    stroke = 34
    circumference = 2 * math.pi * radius

    # arcos como segmentos de un circulo (stroke-dasharray en un path)
    arcs: List[str] = []
    legend: List[str] = []
    offset = 0.0
    for index, (label, raw) in enumerate(sorted(
            data.items(), key=lambda kv: -float(kv[1]))):
        fraction = max(0.0, float(raw)) / total
        seg_len = fraction * circumference
        color = _PALETTE[index % len(_PALETTE)]
        arcs.append(
            '<circle r="{r}" cx="{c}" cy="{c}" fill="none" stroke="{color}"'
            ' stroke-width="{sw}" stroke-dasharray="{a:.2f} {gap:.2f}"'
            ' stroke-dashoffset="{off:.2f}" transform="rotate(-90 {c} {c})"/>'
            .format(r=radius, c=center, color=color, sw=stroke,
                    a=seg_len, gap=circumference - seg_len, off=-offset))
        legend.append(
            '<rect x="{x}" y="{y}" width="12" height="12" rx="3" fill="{color}"/>'
            '<text x="{tx}" y="{ty2}" fill="oklch(0.93 0.008 258)"'
            ' font-size="13" font-family="sans-serif">{label} — {pct:.1f}%</text>'.format(
                x=size + 26, y=14 + index * 26 + 4, color=color,
                tx=size + 46, ty2=14 + index * 26 + 15,
                label=_escape(label), pct=fraction * 100))
        offset += seg_len

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"'
        ' viewBox="0 0 {w} {h}">'
        '<text x="{c}" y="{cy}" fill="oklch(0.93 0.008 258)" font-size="15"'
        ' font-weight="700" text-anchor="middle"'
        ' font-family="sans-serif">{total}</text>'
        '<text x="{c}" y="{cy2}" fill="oklch(0.5 0.013 258)" font-size="11"'
        ' text-anchor="middle" font-family="sans-serif">{title}</text>'
        '{arcs}{legend}</svg>'.format(
            w=width, h=height, c=center, cy=center - 4, cy2=center + 14,
            total=(format_bytes(total) if unit == "bytes"
                   else "{0:.0f}".format(total)),
            title=_escape(title), arcs="".join(arcs),
            legend="".join(legend)))


def _escape(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ----------------------------------------------------------------------
# consultas (SQLite) — reutilizadas por la web y la API
# ----------------------------------------------------------------------
def views_by_country(config_id: int) -> Dict[str, float]:
    """Vistas por pais de UNA config (todos sus jobs)."""
    with db() as conn:
        rows = conn.execute(
            "SELECT country, COUNT(*) c FROM view_log WHERE config_id = ?"
            " GROUP BY country ORDER BY c DESC", (config_id,)).fetchall()
    return {row["country"]: row["c"] for row in rows}


def traffic_by_host(config_id: Optional[int] = None,
                    limit: int = 25) -> List[Tuple[str, int]]:
    """Hosts bajo proxy con su trafico (global o de una config)."""
    query = ("SELECT host, SUM(bytes) b FROM traffic_log"
             "{where} GROUP BY host ORDER BY b DESC LIMIT ?")
    params: list = []
    where = ""
    if config_id is not None:
        where = " WHERE config_id = ?"
        params.append(config_id)
    with db() as conn:
        rows = conn.execute(
            query.format(where=where), params + [limit]).fetchall()
    return [(row["host"], row["b"]) for row in rows]


def traffic_total(config_id: Optional[int] = None) -> int:
    query = "SELECT COALESCE(SUM(bytes), 0) b FROM traffic_log{where}"
    params: list = []
    where = ""
    if config_id is not None:
        where = " WHERE config_id = ?"
        params.append(config_id)
    with db() as conn:
        row = conn.execute(query.format(where=where), params).fetchone()
    return int(row["b"])


GB = 1024 ** 3


def views_per_gb(traffic_bytes: float, views: float) -> Optional[float]:
    """Rendimiento del proxy: cuantas vistas VALIDAS da 1 GB.

    Ninguna de las dos cifras puede ser cero: sin trafico o sin vistas
    no hay promedio que valga (devuelve None y la UI muestra em-dash).
    """
    traffic = float(traffic_bytes or 0)
    valid = float(views or 0)
    if traffic <= 0 or valid <= 0:
        return None
    return valid / (traffic / GB)


def velocity(config_id: int) -> Dict[str, float]:
    """Velocidad de vistas: ventana reciente + promedio historico.
    * avg_min: promedio historico por minuto desde la primera vista
    * proj_hour / proj_day: proyecciones desde el promedio historico
    """
    import time as _time
    cutoff_1m = _time.strftime(
        "%Y-%m-%d %H:%M:%S", _time.localtime(_time.time() - 60))
    with db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) c FROM view_log WHERE config_id = ?"
            " AND created >= ?", (config_id, cutoff_1m)).fetchone()
        first = conn.execute(
            "SELECT MIN(created) first, COUNT(*) total FROM view_log"
            " WHERE config_id = ?", (config_id,)).fetchone()
    recent = row["c"]
    total = first["total"]
    avg_min = 0.0
    if total and first["first"]:
        import datetime as _dt
        start = _dt.datetime.fromisoformat(str(first["first"]))
        minutes = max(1.0, (_dt.datetime.now() - start).total_seconds() / 60)
        avg_min = total / minutes
    return {
        "now_1m": recent,
        "avg_min": round(avg_min, 3),
        "proj_hour": round(avg_min * 60, 1),
        "proj_day": round(avg_min * 1440, 1),
    }


__all__ = [
    "summarize_proxy_traffic", "format_bytes", "pie_svg",
    "views_by_country", "traffic_by_host", "traffic_total", "velocity",
    "views_per_gb",
]
