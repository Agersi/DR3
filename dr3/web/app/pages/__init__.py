from __future__ import annotations

from flask import Flask

from .clubs import clubs_bp
from .views import pages_bp


def register_page_blueprints(app: Flask) -> None:
    # The original dark-rally design now lives under /old (the DR2-kit site
    # owns the root paths); endpoint names are unchanged, so every url_for()
    # in the old templates picks up the prefix automatically.
    app.register_blueprint(pages_bp, url_prefix='/old')
    app.register_blueprint(clubs_bp, url_prefix='/old')
