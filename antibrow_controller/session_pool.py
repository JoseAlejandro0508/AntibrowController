"""Banco de sesiones pre-aprobadas (modelo unificado del usuario).

UNA cola por (perfil, proveedor activo, pais): el pool de checkers
llena, los workers consumen FIFO por antiguedad — primero las mas
viejas para aprovecharlas antes de que venza la ventana del
proveedor. Las vencidas se marcan ``expired`` y NUNCA se borran: la
sesion muere, el conocimiento de su IP (ip_cache) queda para siempre.

``take_session`` es ATOMICO (UPDATE...RETURNING): dos workers que
piden a la vez jamas reciben la misma sesion — SQLite serializa los
writes.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone, timedelta
from .db import db

DEFAULT_PROVIDER_TTLS = {
    # ventanas por defecto (minutos) — verificadas contra las docs:
    # nodemaven: sticky hasta 24h ("held until it drops or 24 hours")
    # dataimpulse: sessid ~30 min (media documentada)
    "gate.nodemaven.com:8080": 1440,
    "gw.dataimpulse.com:823": 30,
}


def _ttl_for(provider_ttls: Dict[str, int], provider_label: str) -> int:
    return int(provider_ttls.get(provider_label, 30))


def utc_cutoff(minutes: float = 0.0, days: float = 0.0,
               seconds: float = 0.0) -> str:
    """Cutoff en STRING UTC — la moneda de SQLite CURRENT_TIMESTAMP.

    El bug medido: SQLite guarda created en UTC y los cutoffs se
    armaron en HORA LOCAL -> toda ventana quedaba desplazada el
    offset de la zona (en UTC-5: 5 horas de mas). Un solo helper para
    que compare string-vs-string del mismo reloj, SIEMPRE.
    """
    delta = timedelta(minutes=minutes, days=days, seconds=seconds)
    return (datetime.now(timezone.utc) - delta).strftime(
        "%Y-%m-%d %H:%M:%S")


def take_session(
    config_id: int, provider: str, country: str, ttl_minutes: int
) -> Optional[Dict[str, Any]]:
    """FIFO: la sesion mas VIEJA (queued, en ventana, pais+proveedor).

    Atomico: UPDATE ... RETURNING — concurrent-safe entre workers.
    None = banco vacio para ese (proveedor, pais) dentro de la ventana.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=ttl_minutes)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    with db() as conn:
        row = conn.execute(
            "UPDATE session_pool SET status = 'used',"
            " used_at = CURRENT_TIMESTAMP"
            " WHERE id = ("
            "   SELECT id FROM session_pool"
            "   WHERE config_id = ? AND provider = ? AND country = ?"
            "     AND status = 'queued' AND created >= ?"
            "   ORDER BY created ASC LIMIT 1)"
            " RETURNING sid, ip, score, created",
            (config_id, provider, country or "", cutoff),
        ).fetchone()
    if row is None:
        return None
    return {
        "sid": row["sid"],
        "ip": row["ip"],
        "score": row["score"],
        "created": row["created"],
    }


def put_session(
    config_id: int,
    provider: str,
    country: str,
    sid: str,
    ip: str,
    score: float,
    ttl_minutes: int = 30,
) -> str:
    """Encola (sid, ip, score). RENACER (diseño del usuario):

    * ya existe fila de esa (config, ip) NO USADA y VENCIDA de la
      ventana del proveedor -> UPDATE de esa fila: sid nuevo,
      created = now, status = 'queued' — el banco queda compacto
      (una fila por IP viva) y sin conflicto con la ventana de
      búsqueda. Cero INSERT basura.
    * ya existe fila NO usada DENTRO de la ventana -> nada (ya está
      en cola: evita duplicados por carrera entre fillers).
    * fila USED jamás se toca: la vista histórica es intocable (Ley
      de no pérdida) — si la IP re-entra (fuera de la ventana de
      vistas), lo hace en fila nueva.

    Devuelve 'reborn' | 'created' | 'ignored'.
    """
    cutoff = utc_cutoff(minutes=ttl_minutes)
    with db() as conn:
        row = conn.execute(
            "UPDATE session_pool SET sid = ?, provider = ?, country = ?,"
            " score = ?, status = 'queued', used_at = NULL,"
            " created = CURRENT_TIMESTAMP"
            " WHERE id = ("
            "   SELECT id FROM session_pool"
            "   WHERE config_id = ? AND ip = ?"
            "     AND status IN ('queued', 'expired')"
            "     AND created < ?"
            "   ORDER BY id ASC LIMIT 1)"
            " RETURNING id",
            (sid, provider, country or "", float(score), config_id, ip, cutoff),
        ).fetchone()
        if row is not None:
            return "reborn"
        # fila no-usada DENTRO de la ventana: ya vive en la cola — no
        # duplicar (carrera entre fillers)
        alive = conn.execute(
            "SELECT 1 FROM session_pool WHERE config_id = ? AND ip = ?"
            " AND status IN ('queued', 'expired') AND created >= ?"
            " LIMIT 1",
            (config_id, ip, cutoff),
        ).fetchone()
        if alive is not None:
            return "ignored"
        conn.execute(
            "INSERT INTO session_pool (config_id, provider, country,"
            " sid, ip, score, status) VALUES (?, ?, ?, ?, ?, ?, 'queued')",
            (config_id, provider, country or "", sid, ip, float(score)),
        )
        return "created"


def ip_is_recent_anywhere(ip: str, window_days: int, ttl_minutes: int = 30) -> bool:
    """Anti-repetida al LLENAR — DOS ventanas, DOS sentidos (diseño del
    usuario ratificado):

    * filas del pool NO USADAS: cuentan solo dentro de la VENTANA DEL
      PROVEEDOR (``ttl_minutes``) — una vencida no frena: RENACE por
      update en vez de duplicarse;
    * filas USED y vistas registradas: la ventana de IP única
      (``window_days``) — la IP que generó vista no vuelve a entrar
      hasta vencerla.
    """
    pool_cutoff = utc_cutoff(minutes=ttl_minutes)
    view_cutoff = utc_cutoff(days=window_days)
    with db() as conn:
        # pool no-usada dentro de la ventana del proveedor
        pooled = conn.execute(
            "SELECT 1 FROM session_pool WHERE ip = ?"
            " AND status IN ('queued', 'expired') AND created >= ?"
            " LIMIT 1",
            (ip, pool_cutoff),
        ).fetchone()
        if pooled is not None:
            return True
        # generó vista dentro de la ventana de IP única
        viewed = conn.execute(
            "SELECT 1 FROM view_log WHERE ip = ? AND created >= ?" " LIMIT 1",
            (ip, view_cutoff),
        ).fetchone()
        if viewed is not None:
            return True
        # usada del pool: la vista está en view_log — misma ventana
        used = conn.execute(
            "SELECT 1 FROM session_pool WHERE ip = ? AND status = 'used'"
            " AND used_at >= ? LIMIT 1",
            (ip, view_cutoff),
        ).fetchone()
    return used is not None


def purge_expired(provider_ttls: Dict[str, int]) -> int:
    """Marca 'expired' las sesiones vencidas (NO se borran jamas)."""
    total = 0
    with db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT provider FROM session_pool" " WHERE status = 'queued'"
        ).fetchall()
        for row in rows:
            ttl = _ttl_for(provider_ttls, row["provider"])
            cutoff = utc_cutoff(minutes=ttl)
            cursor = conn.execute(
                "UPDATE session_pool SET status = 'expired'"
                " WHERE provider = ? AND status = 'queued' AND created < ?",
                (row["provider"], cutoff),
            )
            total += cursor.rowcount or 0
    return total


def counts(config_id: int) -> Dict[str, Any]:
    """Resumen del banco para la UI del perfil."""
    with db() as conn:
        rows = conn.execute(
            "SELECT provider, country, status, COUNT(*) c"
            " FROM session_pool WHERE config_id = ?"
            " GROUP BY provider, country, status",
            (config_id,),
        ).fetchall()
    by_status: Dict[str, int] = {}
    by_country: Dict[str, int] = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + row["c"]
        if row["status"] == "queued":
            key = "{0}/{1}".format(row["provider"], row["country"])
            by_country[key] = by_country.get(key, 0) + row["c"]
    return {"by_status": by_status, "queued_by_provider_country": by_country}


def take_any_session(
    config_id: int, provider: str, ttl_minutes: int
) -> Optional[Dict[str, Any]]:
    """RESCATE: la sesión más vieja de CUALQUIER país (FIFO global).

    La usa el worker cuando el país sorteado no tiene stock: algo es
    mejor que dejar la sesión morir envejeciendo — y el país de la
    FILA manda (el sid fue probeado con SU país: otro país con ese
    sid le daría otra IP al gateway).
    """
    cutoff = utc_cutoff(minutes=ttl_minutes)
    with db() as conn:
        row = conn.execute(
            "UPDATE session_pool SET status = 'used',"
            " used_at = CURRENT_TIMESTAMP"
            " WHERE id = ("
            "   SELECT id FROM session_pool"
            "   WHERE config_id = ? AND provider = ?"
            "     AND status = 'queued' AND created >= ?"
            "   ORDER BY created ASC LIMIT 1)"
            " RETURNING sid, ip, score, country, created",
            (config_id, provider, cutoff),
        ).fetchone()
    if row is None:
        return None
    return {
        "sid": row["sid"],
        "ip": row["ip"],
        "score": row["score"],
        "country": row["country"] or "",
        "created": row["created"],
    }


def deficit_by_country(
    provider: str,
    weights: Dict[str, float],
    target_total: int,
    ttl_minutes: int,
    config_id: int,
) -> Dict[str, int]:
    """Déficit por país: lo que FALTA, no lo que abunda (llenado
    adaptativo — el desbalance medido: co:80 vs us:8 contra 20%).

    target_pais = max(1, peso_normalizado × target_total)
    deficit = max(0, target - inventario(queued, en ventana))
    El filler sortea ponderado por DÉFICIT: el país hambriento se
    llena primero; el saturado deja de acumular (y el filler descansa
    cuando todo está cubierto — cero probes quemados en vano).
    """
    total_weight = sum(max(0.0, float(w)) for w in weights.values()) or 1.0
    cutoff = utc_cutoff(minutes=ttl_minutes)
    with db() as conn:
        rows = conn.execute(
            "SELECT country, COUNT(*) c FROM session_pool"
            " WHERE config_id = ? AND provider = ?"
            "   AND status = 'queued' AND created >= ?"
            " GROUP BY country",
            (config_id, provider, cutoff),
        ).fetchall()
    inventory = {(row["country"] or ""): row["c"] for row in rows}
    deficits: Dict[str, int] = {}
    for country, weight in weights.items():
        share = max(0.0, float(weight)) / total_weight
        target = max(1, int(round(share * target_total)))
        deficits[country] = max(0, target - inventory.get(country, 0))
    return deficits


def snapshot(config_id: int) -> Dict[str, Any]:
    """Vista viva de la cola para la pagina del pool.

    * queued: las sesiones DISPONIBLES en orden FIFO (la mas vieja
      primero — exactamente como las toma el worker)
    * recent: las ultimas usadas/expiradas (la historia cercana)
    """
    with db() as conn:
        counts_rows = conn.execute(
            "SELECT status, COUNT(*) c FROM session_pool"
            " WHERE config_id = ? GROUP BY status",
            (config_id,),
        ).fetchall()
        by_status = {row["status"]: row["c"] for row in counts_rows}
        queued = conn.execute(
            "SELECT sid, ip, score, provider, country, created"
            " FROM session_pool WHERE config_id = ? AND status = 'queued'"
            " ORDER BY created ASC LIMIT 60",
            (config_id,),
        ).fetchall()
        recent = conn.execute(
            "SELECT sid, ip, score, provider, country, status,"
            " used_at, created FROM session_pool"
            " WHERE config_id = ? AND status IN ('used', 'expired')"
            " ORDER BY id DESC LIMIT 25",
            (config_id,),
        ).fetchall()
    return {
        "by_status": by_status,
        "queued": [dict(row) for row in queued],
        "recent": [dict(row) for row in recent],
    }


def provider_ttls_from_settings() -> Dict[str, int]:
    """Settings -> {host: minutos} con defaults verificados.

    El settings guarda CSV ``host:minutos`` (formato del formulario
    de Ajustes: ``gate.nodemaven.com:8080:1440, gw.dataimpulse.com:823:30``)
    — hosts con puerto incluido: el split es por el ULTIMO dos puntos.
    """
    from . import settings as gs

    raw = gs.get_all().get("provider_ttls")
    out = dict(DEFAULT_PROVIDER_TTLS)
    if isinstance(raw, str):
        for item in raw.split(","):
            item = item.strip()
            if not item or ":" not in item:
                continue
            host, _, minutes = item.rpartition(":")
            host = host.strip()
            try:
                minutes = int(minutes)
            except ValueError:
                continue
            if host and minutes > 0:
                out[host] = minutes
    elif isinstance(raw, dict):
        for host, minutes in raw.items():
            try:
                out[str(host)] = int(minutes)
            except (TypeError, ValueError):
                continue
    return out


__all__ = [
    "DEFAULT_PROVIDER_TTLS",
    "take_session",
    "take_any_session",
    "deficit_by_country",
    "put_session",
    "ip_is_recent_anywhere",
    "purge_expired",
    "counts",
    "snapshot",
    "provider_ttls_from_settings",
]
