"""Blueprint API (JSON): lo que consume el JS de la UI en vivo.

Polling incremental: ``GET /api/job/<id>/events?after=N`` devuelve solo
los eventos posteriores al cursor — el panel va armando el log sin
recargar y sin websocket (Flask dev + threads + SSE es un calvario de
buffering; polling de 1.5s es indistinguible para este caso y no se
rompe nunca).
"""

from __future__ import annotations

from flask import Blueprint, abort, current_app, g, jsonify, request

from .auth import login_required
from .db import db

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
