"""antibrow_controller — panel web + orquestador sobre antibrow_mobile.

    python run.py            -> http://127.0.0.1:5000

La app se arma en factory (patron oficial del tutorial Flask): cada
blueprint se registra aca, la DB se crea con init-db y el runner se
instala como atributo ``app.runner`` (una sola instancia por proceso).
"""

from __future__ import annotations

from flask import Flask

from .config import SECRET_KEY
from .db import init_db


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="../templates",
        static_folder="../static",
    )
    app.config["SECRET_KEY"] = SECRET_KEY

    init_db()

    from . import auth
    app.register_blueprint(auth.bp)

    from . import routes_web
    app.register_blueprint(routes_web.bp)

    from . import routes_api
    app.register_blueprint(routes_api.bp, url_prefix="/api")

    from .runner import JobRunner
    app.runner = JobRunner()
    app.runner.cleanup_interrupted()

    import json as _json
    app.jinja_env.filters["from_json"] = lambda raw: _json.loads(raw or "null")

    return app
