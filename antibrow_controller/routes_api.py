"""Blueprint API (JSON + SVG): lo que consume el JS de la UI en vivo.

Polling incremental: ``GET /api/job/<id>/events?after=N`` devuelve solo
los eventos posteriores al cursor — el panel va armando el log sin
recargar y sin websocket (Flask dev + threads + SSE es un calvario de
buffering; polling de 1.5s es indistinguible para este caso y no se
rompe nunca).

Los pasteles son SVG server-side: ``/api/config/<id>/pie.svg`` — la UI
los pinta con <img> y los refresca cache-busteando el src, cero JS de
charts.
"""

from __future__ import annotations

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    g,
    jsonify,
    request,
)

from .auth import login_required
from .db import db
from .routes_web import get_config
from . import stats as stats_mod

bp = Blueprint("api", __name__)


def _own_job(job_id: int):
    with db() as conn:
        job = conn.execute(
            "SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
    if job is None or job["author_id"] != g.user["id"]:
        abort(404)
    return job


@bp.get("/job/<int:job_id>")
@login_required
def job_status(job_id: int):
    _own_job(job_id)
    return jsonify(current_app.runner.job_stats(job_id))


@bp.get("/job/<int:job_id>/events")
@login_required
def job_events(job_id: int):
    _own_job(job_id)
    after = request.args.get("after", 0, type=int) or 0
    with db() as conn:
        rows = conn.execute(
            "SELECT id, worker, ts, level, kind, detail, url, ip, country,"
            " profile, environment, model FROM event"
            " WHERE job_id = ? AND id > ? ORDER BY id LIMIT 300",
            (job_id, after)).fetchall()
    events = [
        {
            "id": row["id"],
            "worker": row["worker"],
            "ts": row["ts"],
            "level": row["level"],
            "kind": row["kind"],
            "detail": row["detail"],
            "url": row["url"],
            "ip": row["ip"],
            "country": row["country"],
            "profile": row["profile"],
            "environment": row["environment"],
            "model": row["model"],
        }
        for row in rows
    ]
    stats = current_app.runner.job_stats(job_id)
    return jsonify({"events": events, "cursor": after,
                    "status": stats["status"], "running": stats["running"],
                    "views": stats["views"], "skipped": stats["skipped"],
                    "errors": stats["errors"],
                    "traffic_bytes": stats["traffic_bytes"],
                    "workers_alive": stats["workers_alive"]})


@bp.get("/job/<int:job_id>/views")
@login_required
def job_views(job_id: int):
    _own_job(job_id)
    with db() as conn:
        rows = conn.execute(
            "SELECT domain, ip, country, ua, profile, environment, created"
            " FROM view_log WHERE job_id = ?"
            " ORDER BY id DESC LIMIT 100", (job_id,)).fetchall()
    return jsonify({"views": [dict(row) for row in rows]})


# ----------------------------------------------------------------------
# estadisticas por config (JSON para refresco en vivo + pasteles SVG)
# ----------------------------------------------------------------------
@bp.get("/config/<int:config_id>/stats")
@login_required
def config_stats_json(config_id: int):
    get_config(config_id, g.user["id"])
    return jsonify({
        "countries": stats_mod.views_by_country(config_id),
        "hosts": [
            {"host": host, "bytes": byte_count}
            for host, byte_count in stats_mod.traffic_by_host(config_id)],
        "traffic_total": stats_mod.traffic_total(config_id),
        "velocity": stats_mod.velocity(config_id),
        "views_per_gb": stats_mod.views_per_gb(
            stats_mod.traffic_total(config_id),
            sum(stats_mod.views_by_country(config_id).values())),
        "running": current_app.runner.live_job(config_id) is not None,
    })


@bp.get("/config/<int:config_id>/pie.svg")
@login_required
def config_pie_svg(config_id: int):
    """Pastel de la config: ?mode=traffic cambia paises por trafico."""
    get_config(config_id, g.user["id"])
    if request.args.get("mode") == "traffic":
        hosts = stats_mod.traffic_by_host(config_id, limit=10)
        data = {host: float(byte_count) for host, byte_count in hosts}
        svg = stats_mod.pie_svg(data, title="tráfico", unit="bytes")
    else:
        svg = stats_mod.pie_svg(
            stats_mod.views_by_country(config_id), title="vistas")
    return Response(svg, mimetype="image/svg+xml")


@bp.get("/stats/pie.svg")
@login_required
def global_pie_svg():
    """Pastel global del usuario: ?mode=traffic para hosts."""
    uid = g.user["id"]
    if request.args.get("mode") == "traffic":
        with db() as conn:
            rows = conn.execute(
                "SELECT t.host, SUM(t.bytes) b FROM traffic_log t"
                " JOIN config cf ON cf.id = t.config_id"
                " WHERE cf.author_id = ? GROUP BY t.host"
                " ORDER BY b DESC LIMIT 10", (uid,)).fetchall()
        data = {row["host"]: float(row["b"]) for row in rows}
        svg = stats_mod.pie_svg(data, title="tráfico", unit="bytes")
    else:
        with db() as conn:
            rows = conn.execute(
                "SELECT v.country, COUNT(*) c FROM view_log v"
                " JOIN config cf ON cf.id = v.config_id"
                " WHERE cf.author_id = ? GROUP BY v.country"
                " ORDER BY c DESC", (uid,)).fetchall()
        svg = stats_mod.pie_svg(
            {row["country"]: row["c"] for row in rows}, title="vistas")
    return Response(svg, mimetype="image/svg+xml")
