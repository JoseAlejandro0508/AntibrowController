"""Blueprint web: dashboard, CRUD de configs, launch/stop y vista de job."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Dict

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .auth import login_required
from .db import db
from .mapping import csv_list, parse_countries, script_path
from .rotors import is_http_url
from . import settings as global_settings
from . import session_pool
from . import stats as stats_mod

bp = Blueprint("web", __name__)


# ----------------------------------------------------------------------
# helpers de acceso
# ----------------------------------------------------------------------
def get_config(config_id: int, author_id: int) -> Any:
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM config WHERE id = ?", (config_id,)).fetchone()
    if row is None or row["author_id"] != author_id:
        abort(404, "config inexistente o ajena")
    return row


def latest_jobs(author_id: int) -> Dict[int, Dict[str, Any]]:
    """Ultimo job de cada config del usuario (para el dashboard)."""
    with db() as conn:
        rows = conn.execute(
            "SELECT j.* FROM job j JOIN ("
            "  SELECT config_id, MAX(id) AS maxid FROM job"
            "  WHERE author_id = ? GROUP BY config_id"
            ") last ON j.id = last.maxid", (author_id,)).fetchall()
    return {row["config_id"]: dict(row) for row in rows}


# ----------------------------------------------------------------------
# form -> columnas (compartido por create/update)
# ----------------------------------------------------------------------
def config_from_form() -> Dict[str, Any]:
    urls = [u.strip() for u in request.form.get("urls", "").splitlines() if u.strip()]
    invalid = [u for u in urls if not is_http_url(u)]
    if not urls:
        flash("Carga al menos una URL http(s) destino.")
        return {}
    if invalid:
        flash("URL invalida: {0}".format(", ".join(invalid)))
        return {}

    env_fb = _number("env_facebook_app", 85.0, lo=0)
    env_chrome = _number("env_chrome_facebook", 15.0, lo=0)
    if env_fb + env_chrome <= 0:
        flash("Los pesos de entorno no pueden ser ambos cero.")
        return {}
    referer_mode = request.form.get("referer_mode", "auto")
    if referer_mode not in ("auto", "custom", "none"):
        referer_mode = "auto"

    providers_json = _providers_from_form()
    if providers_json is None:
        return {}  # el error ya se flasheó

    columns = {
        "name": request.form.get("name", "").strip() or "sin-nombre",
        "urls": json.dumps(urls),
        "views": int(_number("views", 10, lo=1, integer=True)),
        "threads": int(_number("threads", 1, lo=1, hi=32, integer=True)),
        "time_sleep": _number("time_sleep", 30, lo=1),
        "time_jitter": _number("time_jitter", 20, lo=0),
        "pause": _number("pause", 10, lo=0),
        "proxy_template": request.form.get("proxy_template", "").strip(),
        "proxy_user": request.form.get("proxy_user", "").strip(),
        "proxy_pass": request.form.get("proxy_pass", "").strip(),
        "proxy_host": request.form.get("proxy_host", "").strip(),
        "countries": json.dumps(parse_countries(
            request.form.get("countries", ""), request.form.get("country_weights", ""))),
        "proxy_providers": providers_json,
        "provider_switch_after": int(_number(
            "provider_switch_after", 0, lo=0, hi=10 ** 6, integer=True)),
        "env_probabilities": json.dumps(
            {"facebook_app": env_fb, "chrome_facebook": env_chrome}),
        "referer_mode": referer_mode,
        "custom_referer": request.form.get("custom_referer", "").strip(),
        "headless": 1 if request.form.get("headless") else 0,
        "real_fingerprint": 1 if request.form.get("real_fingerprint") else 0,
        "geo_probe": 1 if request.form.get("geo_probe") else 0,
        "allow_domains": json.dumps(csv_list(request.form.get("allow_domains", ""))),
        "blocked_patterns": json.dumps(csv_list(request.form.get("blocked_patterns", ""))),
        "sfp_enabled": 1 if request.form.get("sfp_enabled") else 0,
        "sfp_domains": json.dumps(csv_list(request.form.get("sfp_domains", ""))),
        "pool_enabled": 1 if request.form.get("pool_enabled") else 0,
        "pool_threads": int(_number("pool_threads", 2, lo=1, hi=16, integer=True)),
        "pool_consume": 1 if request.form.get("pool_consume") else 0,
        "ip_endpoint": request.form.get("ip_endpoint", "").strip()
        or "https://api.ipify.org/?format=json",
        "scripts_pre": json.dumps(csv_list(request.form.get("scripts_pre", ""))),
        "scripts_post": json.dumps(csv_list(request.form.get("scripts_post", ""))),
        "scroll_target": request.form.get("scroll_target", "").strip(),
        "inject_fbclid": 1 if request.form.get("inject_fbclid") else 0,
        "click_targets": json.dumps(csv_list(request.form.get("click_targets", ""))),
        "ads_click": 1 if request.form.get("ads_click") else 0,
        "ads_host_attr": request.form.get("ads_host_attr", "").strip(),
        "ads_selector": request.form.get("ads_selector", "").strip(),
        "click_prob": _number("click_prob", 0, lo=0, hi=100),
        "ip_reuse_days": int(_number("ip_reuse_days", 2, lo=0, integer=True)),
        "keep_profiles": 1 if request.form.get("keep_profiles") else 0,
        "ip_check_enabled": 1 if request.form.get("ip_check_enabled") else 0,
        "ip_check_max_score": _number("ip_check_max_score", 30, lo=0, hi=100),
        "scheduled_at": (request.form.get("scheduled_at", "") or "").strip(),
    }
    if not columns["proxy_template"]:
        flash("La plantilla de proxy es obligatoria (usa {country}/{session} para que el nucleo rote).")
        return {}
    # guard anti-horneado: el dashboard de NodeMaven genera usernames con
    # -country-gb-... ya horneados; sumarle la plantilla con {country}
    # manda DOS country al gateway (medido: HTTP 406, auth rechazada)
    if "{country}" in columns["proxy_template"] and "-country-" in columns["proxy_user"]:
        flash("Tu proxy user ya trae -country- horneado y la plantilla agrega"
              " {country}: el gateway recibiria parametros contradictorios"
              " (HTTP 406). Poné SOLO el username base en el campo user y"
              " deja que la plantilla agrege -country-.")
        return {}
    # validacion cruzada: {country} sin paises = launch muerto
    if "{country}" in columns["proxy_template"] and not json.loads(columns["countries"]):
        flash("La plantilla usa {country}: defini paises con pesos en la seccion Proxy.")
        return {}
    return columns


def _number(key: str, default: float, lo: float = 0, hi: float = 10 ** 9,
            integer: bool = False) -> float:
    raw = request.form.get(key, "").strip() or str(default)
    try:
        value = float(raw)
    except ValueError:
        value = float(default)
    value = max(lo, min(hi, value))
    return int(value) if integer else value


def _providers_from_form() -> str | None:
    """providers_json -> JSON canónico de proveedores extra.

    None = invalido (ya se flasheó el error — el save se frena). La
    fila 1 son los campos clásicos, NO va acá.
    """
    raw = (request.form.get("providers_json", "") or "").strip()
    if not raw:
        return "[]"
    try:
        items = json.loads(raw)
    except ValueError:
        flash("Proveedores adicionales: JSON invalido.")
        return None
    if not isinstance(items, list):
        flash("Proveedores adicionales: se espera una lista.")
        return None
    clean = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("template", "")).strip():
            flash("Cada proveedor adicional necesita su plantilla.")
            return None
        if "{country}" in str(item.get("template", "")) and \
                "-country-" in str(item.get("user", "")):
            flash("Un proveedor adicional trae -country- horneado en el user"
                  " y {country} en la plantilla: quitá uno de los dos.")
            return None
        clean.append({
            "template": str(item.get("template", "")).strip(),
            "user": str(item.get("user", "")).strip(),
            "pass": str(item.get("pass", "")).strip(),
            "host": str(item.get("host", "")).strip(),
        })
    return json.dumps(clean)


def available_scripts() -> list:
    return sorted(p.stem for p in script_path(".").parent.glob("*.js"))


# ----------------------------------------------------------------------
# defaults del form (row -> formato form, o valores de alta)
# ----------------------------------------------------------------------
def form_defaults(row: Any = None) -> Dict[str, Any]:
    def text(key: str, default: str = "") -> str:
        return (row[key] if row is not None else default) or default

    def num(key: str, default: Any) -> Any:
        return row[key] if row is not None else default

    def as_csv(key: str) -> str:
        return ", ".join(json.loads(text(key, "[]") or "[]"))

    countries = json.loads(text("countries", "{}") or "{}")
    weights = ", ".join(
        "{0}:{1:g}".format(code, weight) for code, weight in countries.items())

    env = json.loads(text("env_probabilities",
                          '{"facebook_app": 85, "chrome_facebook": 15}'))
    urls = "\n".join(json.loads(text("urls", "[]") or "[]"))

    return {
        "name": text("name", ""),
        "urls": urls,
        "views": num("views", 10),
        "threads": num("threads", 1),
        "time_sleep": num("time_sleep", 30),
        "time_jitter": num("time_jitter", 20),
        "pause": num("pause", 10),
        "proxy_template": text(
            "proxy_template",
            "http://{user}-country-{country}-session-{session}:{pass}@{host}"),
        "proxy_user": text("proxy_user", ""),
        "proxy_pass": text("proxy_pass", ""),
        "proxy_host": text("proxy_host", ""),
        "countries": ", ".join(countries.keys()),
        "country_weights": weights,
        "providers_extra": json.loads(text("proxy_providers", "[]") or "[]"),
        "provider_switch_after": num("provider_switch_after", 0),
        "env_facebook_app": env.get("facebook_app", 85),
        "env_chrome_facebook": env.get("chrome_facebook", 15),
        "referer_mode": text("referer_mode", "auto"),
        "custom_referer": text("custom_referer", ""),
        "headless": bool(num("headless", 0)),
        "real_fingerprint": bool(num("real_fingerprint", 0)),
        "geo_probe": bool(num("geo_probe", 1)),
        "allow_domains": as_csv("allow_domains"),
        "blocked_patterns": as_csv("blocked_patterns"),
        "sfp_enabled": bool(num("sfp_enabled", 0)),
        "sfp_domains": as_csv("sfp_domains"),
        "pool_enabled": bool(num("pool_enabled", 0)),
        "pool_threads": num("pool_threads", 2),
        "pool_consume": bool(num("pool_consume", 0)),
        "ip_endpoint": text("ip_endpoint", "https://api.ipify.org/?format=json"),
        "ip_check_enabled": bool(num("ip_check_enabled", 0)),
        "ip_check_max_score": num("ip_check_max_score", 30),
        "scheduled_at": text("scheduled_at", ""),
        "scripts_pre": as_csv("scripts_pre"),
        "scripts_post": as_csv("scripts_post"),
        "scroll_target": text("scroll_target", ""),
        "inject_fbclid": bool(num("inject_fbclid", 1)),
        "click_targets": as_csv("click_targets"),
        "ads_click": bool(num("ads_click", 0)),
        "ads_host_attr": text("ads_host_attr", ""),
        "ads_selector": text("ads_selector", ""),
        "click_prob": num("click_prob", 0),
        "ip_reuse_days": num("ip_reuse_days", 2),
        "keep_profiles": bool(num("keep_profiles", 0)),
    }


# ----------------------------------------------------------------------
# rutas
# ----------------------------------------------------------------------
@bp.route("/")
@login_required
def dashboard():
    uid = g.user["id"]
    with db() as conn:
        configs = conn.execute(
            "SELECT * FROM config WHERE author_id = ? ORDER BY created DESC",
            (uid,)).fetchall()
        totals = conn.execute(
            "SELECT"
            " (SELECT COUNT(*) FROM view_log v JOIN config c ON c.id=v.config_id"
            "  WHERE c.author_id = ?) AS views,"
            " (SELECT COALESCE(SUM(t.bytes),0) FROM traffic_log t"
            "  JOIN config c ON c.id=t.config_id WHERE c.author_id = ?) AS bytes",
            (uid, uid)).fetchone()
    jobs = latest_jobs(uid)
    live = {cid: current_app.runner.live_job(cid) for cid in jobs}
    return render_template("dashboard.html", configs=configs, jobs=jobs,
                           live=live, totals=dict(totals))


@bp.route("/config/new", methods=("GET", "POST"))
@login_required
def config_new():
    if request.method == "POST":
        columns = config_from_form()
        if columns:
            try:
                with db() as conn:
                    conn.execute(
                        "INSERT INTO config (author_id, {0}) VALUES (?, {1})".format(
                            ", ".join(columns), ", ".join("?" for _ in columns)),
                        [g.user["id"]] + list(columns.values()))
            except sqlite3.IntegrityError:
                flash("Ya tenes una config con ese nombre.")
            else:
                return redirect(url_for("web.dashboard"))
    return render_template("config_form.html", d=form_defaults(None),
                           scripts=available_scripts())


@bp.route("/config/<int:config_id>/edit", methods=("GET", "POST"))
@login_required
def config_edit(config_id: int):
    row = get_config(config_id, g.user["id"])
    if current_app.runner.live_job(config_id) is not None:
        flash("Detené el job activo antes de editar esta config.")
        return redirect(url_for("web.dashboard"))
    if request.method == "POST":
        columns = config_from_form()
        if columns:
            try:
                with db() as conn:
                    sets = ", ".join("{0} = ?".format(k) for k in columns)
                    conn.execute(
                        "UPDATE config SET updated = CURRENT_TIMESTAMP,"
                        " {0} WHERE id = ?".format(sets),
                        list(columns.values()) + [config_id])
            except sqlite3.IntegrityError:
                flash("Ya tenes una config con ese nombre.")
            else:
                return redirect(url_for("web.dashboard"))
    return render_template("config_form.html", d=form_defaults(row),
                           scripts=available_scripts())


@bp.route("/config/<int:config_id>/delete", methods=("POST",))
@login_required
def config_delete(config_id: int):
    get_config(config_id, g.user["id"])
    with db() as conn:
        conn.execute("DELETE FROM config WHERE id = ?", (config_id,))
    return redirect(url_for("web.dashboard"))


@bp.route("/config/<int:config_id>/duplicate", methods=("POST",))
@login_required
def config_duplicate(config_id: int):
    row = get_config(config_id, g.user["id"])
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO config (author_id, name, {0}) SELECT ?, ?, {0} FROM config"
            " WHERE id = ?".format(
                ", ".join(col for col in row.keys()
                          if col not in ("id", "author_id", "name",
                                         "created", "updated"))),
            [g.user["id"],
             "{0}-copia-{1}".format(row["name"], int(time.time())),
             config_id])
    return redirect(url_for("web.dashboard"))


@bp.route("/config/<int:config_id>/launch", methods=("POST",))
@login_required
def config_launch(config_id: int):
    row = get_config(config_id, g.user["id"])
    try:
        job_id = current_app.runner.launch(row)
    except RuntimeError as exc:
        flash(str(exc))
        return redirect(url_for("web.dashboard"))
    return redirect(url_for("web.job_view", job_id=job_id))


@bp.route("/job/<int:job_id>/stop", methods=("POST",))
@login_required
def job_stop(job_id: int):
    with db() as conn:
        job = conn.execute(
            "SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
    if job is None or job["author_id"] != g.user["id"]:
        abort(404)
    current_app.runner.stop(job_id)
    return redirect(url_for("web.job_view", job_id=job_id))


@bp.route("/job/<int:job_id>")
@login_required
def job_view(job_id: int):
    with db() as conn:
        job = conn.execute(
            "SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
    if job is None or job["author_id"] != g.user["id"]:
        abort(404)
    row = get_config(job["config_id"], g.user["id"])
    stats = current_app.runner.job_stats(job_id)
    return render_template("job.html", job=job, config=row, stats=stats)


# ----------------------------------------------------------------------
# configuracion global (proxy del checker, caps, defaults)
# ----------------------------------------------------------------------
@bp.route("/settings", methods=("GET", "POST"))
@login_required
def settings_page():
    if request.method == "POST":
        values = {
            "checker_proxies": csv_list(request.form.get("checker_proxies", "")),
            "checker_max_failures": int(_number(
                "checker_max_failures", 5, lo=1, hi=1000, integer=True)),
            "checker_rotate_after": int(_number(
                "checker_rotate_after", 3, lo=1, hi=100, integer=True)),
            "pool_target_size": int(_number(
                "pool_target_size", 30, lo=5, hi=1000, integer=True)),
            "max_threads": int(_number(
                "max_threads", 32, lo=1, hi=256, integer=True)),
            "ip_endpoint": request.form.get("ip_endpoint", "").strip()
            or "https://api.ipify.org/?format=json",
            "provider_ttls": request.form.get("provider_ttls", "").strip(),
        }
        global_settings.set_many(
            {k: (", ".join(v) if isinstance(v, list) else v)
             for k, v in values.items()})
        flash("Ajustes guardados.")
        return redirect(url_for("web.settings_page"))
    return render_template("settings.html",
                           raw=global_settings.raw_for_form(),
                           parsed=global_settings.get_all())


# ----------------------------------------------------------------------
# estadisticas
# ----------------------------------------------------------------------
@bp.route("/stats")
@login_required
def stats_global():
    uid = g.user["id"]
    with db() as conn:
        rows = conn.execute(
            "SELECT v.country, COUNT(*) c FROM view_log v"
            " JOIN config cf ON cf.id = v.config_id"
            " WHERE cf.author_id = ? GROUP BY v.country ORDER BY c DESC",
            (uid,)).fetchall()
        countries = {row["country"]: row["c"] for row in rows}
        host_rows = conn.execute(
            "SELECT t.host, SUM(t.bytes) b FROM traffic_log t"
            " JOIN config cf ON cf.id = t.config_id"
            " WHERE cf.author_id = ? GROUP BY t.host ORDER BY b DESC"
            " LIMIT 30", (uid,)).fetchall()
        hosts = [(row["host"], row["b"]) for row in host_rows]
        total = conn.execute(
            "SELECT COALESCE(SUM(t.bytes), 0) b FROM traffic_log t"
            " JOIN config cf ON cf.id = t.config_id"
            " WHERE cf.author_id = ?", (uid,)).fetchone()["b"]
    return render_template("stats_global.html", countries=countries,
                           hosts=hosts, total=total)


@bp.route("/config/<int:config_id>/stats")
@login_required
def config_stats(config_id: int):
    row = get_config(config_id, g.user["id"])
    countries = stats_mod.views_by_country(config_id)
    total = stats_mod.traffic_total(config_id)
    return render_template(
        "stats_config.html", config=row,
        countries=countries,
        hosts=stats_mod.traffic_by_host(config_id),
        total=total,
        velocity=stats_mod.velocity(config_id),
        per_gb=stats_mod.views_per_gb(total, sum(countries.values())),
        live=current_app.runner.live_job(config_id))


@bp.route("/config/<int:config_id>/pool")
@login_required
def config_pool(config_id: int):
    """La cola del banco EN VIVO: sesiones validas disponibles."""
    row = get_config(config_id, g.user["id"])
    return render_template("pool.html", config=row,
                           snap=session_pool.snapshot(config_id),
                           live=current_app.runner.live_job(config_id))


@bp.route("/config/<int:config_id>/unschedule", methods=("POST",))
@login_required
def config_unschedule(config_id: int):
    get_config(config_id, g.user["id"])
    with db() as conn:
        conn.execute(
            "UPDATE config SET scheduled_at = '' WHERE id = ?", (config_id,))
    flash("Programa cancelado.")
    return redirect(url_for("web.dashboard"))
