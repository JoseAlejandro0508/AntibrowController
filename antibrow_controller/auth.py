"""Auth: registro/login con HASH de werkzeug.

El ejemplo guardaba la password EN CLARO en la tabla user. Eso no se
discute: se cambia. ``check_password_hash`` y punto.
"""

from __future__ import annotations

import functools
import sqlite3

from flask import (
    Blueprint,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from .db import db

bp = Blueprint("auth", __name__)


@bp.before_app_request
def load_logged_in_user() -> None:
    user_id = session.get("user_id")
    g.user = None
    g.active_jobs = 0
    if user_id is not None:
        with db() as conn:
            g.user = conn.execute(
                "SELECT * FROM user WHERE id = ?", (user_id,)).fetchone()
            row = conn.execute(
                "SELECT COUNT(*) c FROM job WHERE author_id = ?"
                " AND status IN ('running', 'stopping')", (user_id,)).fetchone()
        g.active_jobs = row["c"] if row else 0


def login_required(view):
    """Decorator: sin sesion -> al login (patron del tutorial Flask)."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)
    return wrapped


@bp.route("/register", methods=("GET", "POST"))
def register():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        error = None
        if not username:
            error = "Usuario requerido."
        elif not password:
            error = "Password requerida."
        if error is None:
            try:
                with db() as conn:
                    conn.execute(
                        "INSERT INTO user (username, password_hash)"
                        " VALUES (?, ?)",
                        (username, generate_password_hash(password)))
            except sqlite3.IntegrityError:
                error = "El usuario {0} ya existe.".format(username)
            else:
                return redirect(url_for("auth.login"))
        flash(error)
    return render_template("auth/register.html")


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        with db() as conn:
            user = conn.execute(
                "SELECT * FROM user WHERE username = ?", (username,)).fetchone()
        error = None
        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Usuario o password incorrectos."
        if error is None:
            session.clear()
            session["user_id"] = user["id"]
            return redirect(url_for("web.dashboard"))
        flash(error)
    return render_template("auth/login.html")


@bp.route("/logout")
def logout():
    from flask import session
    session.clear()
    return redirect(url_for("auth.login"))
