from __future__ import annotations

from flask import Flask

from .clubs import clubs_bp


def register_page_blueprints(app: Flask) -> None:
    # Club action POST handlers at the root — every page lives in the DR2
    # blueprint (app/preview.py); endpoint names are unchanged so the dr2_*
    # templates' url_for('clubs.*') keep working.
    app.register_blueprint(clubs_bp)
