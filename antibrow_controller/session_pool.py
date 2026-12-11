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


def take_session(config_id: int, provider: str, country: str,
                 ttl_minutes: int) -> Optional[Dict[str, Any]]:
    """FIFO: la sesion mas VIEJA (queued, en ventana, pais+proveedor).

    Atomico: UPDATE ... RETURNING — concurrent-safe entre workers.
    None = banco vacio para ese (proveedor, pais) dentro de la ventana.
    """
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(time.time() - ttl_minutes * 60))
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
            (config_id, provider, country or "", cutoff)).fetchone()
    if row is None:
        return None
    return {"sid": row["sid"], "ip": row["ip"], "score": row["score"],
            "created": row["created"]}


def put_session(config_id: int, provider: str, country: str,
                sid: str, ip: str, score: float) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO session_pool (config_id, provider, country,"
            " sid, ip, score, status) VALUES (?, ?, ?, ?, ?, ?, 'queued')",
            (config_id, provider, country or "", sid, ip, float(score)))


def ip_is_recent_anywhere(ip: str, window_days: int) -> bool:
    """Anti-repetida al LLENAR: la IP ya esta en el banco o genero
    vista dentro de la ventana (view_log)? Si si -> NO almacenar."""
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(time.time() - window_days * 86400))
    with db() as conn:
        pooled = conn.execute(
            "SELECT 1 FROM session_pool WHERE ip = ? AND created >= ?"
            " LIMIT 1", (ip, cutoff)).fetchone()
        if pooled is not None:
            return True
        viewed = conn.execute(
            "SELECT 1 FROM view_log WHERE ip = ? AND created >= ?"
            " LIMIT 1", (ip, cutoff)).fetchone()
    return viewed is not None


def purge_expired(provider_ttls: Dict[str, int]) -> int:
    """Marca 'expired' las sesiones vencidas (NO se borran jamas)."""
    total = 0
    with db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT provider FROM session_pool"
            " WHERE status = 'queued'").fetchall()
        for row in rows:
            ttl = _ttl_for(provider_ttls, row["provider"])
            cutoff = time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime(time.time() - ttl * 60))
            cursor = conn.execute(
                "UPDATE session_pool SET status = 'expired'"
                " WHERE provider = ? AND status = 'queued' AND created < ?",
                (row["provider"], cutoff))
            total += cursor.rowcount or 0
    return total


def counts(config_id: int) -> Dict[str, Any]:
    """Resumen del banco para la UI del perfil."""
    with db() as conn:
        rows = conn.execute(
            "SELECT provider, country, status, COUNT(*) c"
            " FROM session_pool WHERE config_id = ?"
            " GROUP BY provider, country, status", (config_id,)).fetchall()
    by_status: Dict[str, int] = {}
    by_country: Dict[str, int] = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + row["c"]
        if row["status"] == "queued":
            key = "{0}/{1}".format(row["provider"], row["country"])
            by_country[key] = by_country.get(key, 0) + row["c"]
    return {"by_status": by_status, "queued_by_provider_country": by_country}


def snapshot(config_id: int) -> Dict[str, Any]:
    """Vista viva de la cola para la pagina del pool.

    * queued: las sesiones DISPONIBLES en orden FIFO (la mas vieja
      primero — exactamente como las toma el worker)
    * recent: las ultimas usadas/expiradas (la historia cercana)
    """
    with db() as conn:
        counts_rows = conn.execute(
            "SELECT status, COUNT(*) c FROM session_pool"
            " WHERE config_id = ? GROUP BY status", (config_id,)).fetchall()
        by_status = {row["status"]: row["c"] for row in counts_rows}
        queued = conn.execute(
            "SELECT sid, ip, score, provider, country, created"
            " FROM session_pool WHERE config_id = ? AND status = 'queued'"
            " ORDER BY created ASC LIMIT 60", (config_id,)).fetchall()
        recent = conn.execute(
            "SELECT sid, ip, score, provider, country, status,"
            " used_at, created FROM session_pool"
            " WHERE config_id = ? AND status IN ('used', 'expired')"
            " ORDER BY id DESC LIMIT 25", (config_id,)).fetchall()
    return {
        "by_status": by_status,
        "queued": [dict(row) for row in queued],
        "recent": [dict(row) for row in recent],
    }


def provider_ttls_from_settings() -> Dict[str, int]:
    """Settings -> {host: minutos} con defaults verificados."""
    from . import settings as gs
    raw = gs.get_all().get("provider_ttls")
    out = dict(DEFAULT_PROVIDER_TTLS)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw or "{}")
            if isinstance(parsed, dict):
                for host, minutes in parsed.items():
                    try:
                        out[str(host)] = int(minutes)
                    except (TypeError, ValueError):
                        continue
        except ValueError:
            pass
    elif isinstance(raw, dict):
        for host, minutes in raw.items():
            try:
                out[str(host)] = int(minutes)
            except (TypeError, ValueError):
                continue
    return out


__all__ = [
    "DEFAULT_PROVIDER_TTLS", "take_session", "put_session",
    "ip_is_recent_anywhere", "purge_expired", "counts", "snapshot",
    "provider_ttls_from_settings",
]
