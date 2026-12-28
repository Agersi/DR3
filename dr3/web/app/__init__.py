from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, render_template, request, url_for
from flask_wtf import CSRFProtect
from markupsafe import Markup

csrf = CSRFProtect()

# External project links (footer + home page).
GITHUB_URL = 'https://github.com/Agersi/DR3'
TWITCH_URL = 'https://www.twitch.tv/agersi'
KO_FI_URL = 'https://ko-fi.com/agersi'
DISCORD_URL = 'https://discord.com/invite/U3h9dWGgGY'

# Default <meta description> / og:description fallback for every page.
SITE_DESCRIPTION = 'DR3 - The backend server for LegacyOverhaul'

# Endpoints whose pages search engines may index; every other endpoint
# (auth, account, championship builder, APIs) renders noindex.
INDEXABLE_ENDPOINTS = {
    'preview.home', 'preview.clubs', 'preview.club', 'preview.leaderboard',
    'preview.vehicles', 'preview.drivers', 'preview.profile', 'preview.install',
    'preview.downloads', 'preview.about', 'preview.ghost',
}


def _parse_dt(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _timeago(dt: datetime) -> str:
    from .models import utcnow
    diff = utcnow() - dt
    if diff.days > 30:
        return f'{diff.days // 30}mo ago'
    if diff.days > 0:
        return f'{diff.days}d ago'
    h = diff.seconds // 3600
    if h > 0:
        return f'{h}h ago'
    m = diff.seconds // 60
    return f'{m}m ago' if m > 0 else 'just now'


def _countdown(dt: datetime) -> str:
    from .models import utcnow
    diff = dt - utcnow()
    if diff.total_seconds() <= 0:
        return 'Ended'
    d = diff.days
    h = diff.seconds // 3600
    m = (diff.seconds % 3600) // 60
    if d > 0:
        return f'{d}d {h}h'
    if h > 0:
        return f'{h}h {m}m'
    return f'{m}m'


def create_app() -> Flask:
    _load_dotenv_local()
    # Make the sibling dr2server package (protocol data tables) importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

    from .config import Config
    from .db import db

    here = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(here / 'templates'),
        static_folder=str(here / 'static'),
    )
    app.config.from_object(Config)
    db.init_app(app)
    csrf.init_app(app)

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('X-Frame-Options', 'DENY')
        # HSTS over plain HTTP is ignored by spec; only meaningful on the HTTPS
        # production vhost. setdefault so a view can override if ever needed.
        resp.headers.setdefault(
            'Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        return resp

    @app.template_filter('timeago')
    def timeago_filter(value):
        dt = _parse_dt(value)
        return _timeago(dt) if dt else (value or '')

    @app.template_filter('countdown')
    def countdown_filter(value):
        dt = _parse_dt(value)
        return _countdown(dt) if dt else (value or '')

    @app.template_filter('local_dt')
    def local_dt_filter(value, fmt='datetime'):
        """Absolute timestamp as <time class="js-local"> markup: the server
        renders a UTC fallback label and base.html's script rewrites it in
        the viewer's own timezone on load. ``fmt`` is 'datetime' (default)
        or 'date'."""
        dt = _parse_dt(value)
        if not dt:
            return value or ''
        label = dt.strftime('%a %d %b %Y, %H:%M' if fmt == 'datetime' else '%d %b %Y')
        return Markup(
            '<time class="js-local" datetime="%s" data-format="%s">%s</time>'
            % (dt.isoformat(), fmt, label)
        )

    @app.context_processor
    def inject_site_links():
        return {'GITHUB_URL': GITHUB_URL, 'TWITCH_URL': TWITCH_URL,
                'KO_FI_URL': KO_FI_URL, 'DISCORD_URL': DISCORD_URL}

    @app.context_processor
    def inject_countries():
        """Country select options + flag helpers for templates (backlog #40).

        ``flag_url(country)`` resolves a self-declared country to its static
        flag image; ``flag_for(username)`` does the same for a driver looked
        up by username (request-cached), for result tables that only carry
        names."""
        from .countries import COUNTRIES, flag_url

        def flag_for(username: str) -> str:
            name = (username or '').strip()
            if not name:
                return flag_url('')
            cache = getattr(g, '_flag_cache', None)
            if cache is None:
                cache = g._flag_cache = {}
            if name in cache:
                return cache[name]
            from .models import User
            user = User.query.filter(
                db.func.lower(User.username) == name.lower()
            ).first()
            url = flag_url(user.country) if user is not None else flag_url('')
            cache[name] = url
            return url

        return {'countries': COUNTRIES, 'flag_url': flag_url, 'flag_for': flag_for}

    @app.context_processor
    def inject_thumbs():
        """Location + car-class thumbnail resolvers for templates; each
        returns the static URL of the shipped image or ``''`` when none."""
        from .class_thumbs import class_thumb_url
        from .locations import location_thumb_url
        return {'location_thumb_url': location_thumb_url,
                'class_thumb_url': class_thumb_url}

    @app.context_processor
    def inject_site_url():
        """Absolute site base (SITE_URL minus trailing slash, and minus the
        subpath that SCRIPT_NAME re-adds per request) so templates build
        shareable full URLs as ``site_url + url_for(...)`` without doubling
        the prefix or trusting the proxied request host."""
        from .config import split_site_url  # local: Config reads env at import time

        base, _root = split_site_url(app.config['SITE_URL'], request.script_root)
        return {'site_url': base}

    @app.context_processor
    def inject_seo():
        """SEO head values: default meta description, canonical URL (SITE_URL
        + subpath + path), the robots noindex flag for non-indexable
        endpoints, and the default social share image — the site's splash
        photo (also the page backdrop). Views may override
        og_image/og_image_width/og_image_height in the template context for
        richer cards (the vehicle page passes its car photo)."""
        from .config import split_site_url  # local: Config reads env at import time

        base, root = split_site_url(app.config['SITE_URL'], request.script_root)
        return {
            'site_description': SITE_DESCRIPTION,
            'canonical_url': base + root + request.path,
            'seo_noindex': request.endpoint not in INDEXABLE_ENDPOINTS,
            'og_card_url': url_for('static', filename='dr2/splash.png', _external=True),
            'og_card_width': 2752,
            'og_card_height': 1536,
        }

    from .game_api import game_api_bp
    from .lo_api import lo_bp
    from .pages import register_page_blueprints
    from .preview import preview_bp
    app.register_blueprint(game_api_bp)
    app.register_blueprint(lo_bp)
    register_page_blueprints(app)
    app.register_blueprint(preview_bp)

    @app.errorhandler(404)
    def _not_found(_e):
        return render_template('dr2_not_found.html'), 404

    with app.app_context():
        _create_schema(db)

    _apply_subpath(app)

    return app


def _apply_subpath(app: Flask) -> None:
    """When SITE_URL carries a path (e.g. https://byagersi.com/rally), nginx
    strips that prefix before proxying to gunicorn, so routes stay root-level
    internally; set SCRIPT_NAME per-request so url_for() and redirects emit
    prefixed URLs."""
    from urllib.parse import urlparse

    prefix = urlparse(app.config['SITE_URL']).path.rstrip('/')
    if not prefix:
        return
    inner = app.wsgi_app

    def wsgi_app(environ, start_response):
        environ['SCRIPT_NAME'] = prefix
        return inner(environ, start_response)

    app.wsgi_app = wsgi_app


def _create_schema(db) -> None:
    """create_all, retrying through multi-worker boot races (table already exists)."""
    import time

    from sqlalchemy.exc import OperationalError

    # Renames must precede create_all — otherwise create_all builds empty
    # new-name tables next to the old data.
    _rename_legacy_tables(db)
    for attempt in range(5):
        try:
            db.create_all()
            break
        except OperationalError as e:
            if '1050' not in str(e) and 'already exists' not in str(e):
                raise
            time.sleep(0.5 * (attempt + 1))
    _ensure_draft_permanent_column(db)
    _ensure_user_stat_columns(db)
    _ensure_user_profile_columns(db)
    _ensure_user_token_columns(db)
    _ensure_tt_splits_column(db)
    _ensure_tt_ghost_column(db)
    _ensure_tt_penalties_column(db)
    _ensure_tt_vehicle_key(db)
    # Must precede every ORM full-SELECT on best_times (the key dedupe and the
    # compound backfill both query TimeTrialEntry rows, which now carry run_id,
    # physics AND nationality_id): on a live DB missing any of those columns,
    # any earlier SELECT crashes the boot. The physics re-key targets the
    # post-compound 5-column key state (production) or a fresh database.
    _ensure_best_times_nationality(db)
    _ensure_best_times_run_column(db)
    _ensure_best_times_physics(db)
    _ensure_best_times_key(db)
    _ensure_best_times_compound(db)
    _ensure_stage_run_columns(db)
    _ensure_club_stage_states(db)
    _ensure_download_asset_versioning(db)


def _rename_legacy_tables(db) -> None:
    """One-shot v0.1.58 table renames: results -> club_results (the club-event
    truth), time_trials -> best_times (personal bests from EVERY run type).

    Runs before create_all so the new-name tables are never created empty next
    to the old data. No-ops on fresh databases (neither old name exists) and on
    already-migrated ones (new name present). The RENAME takes a brief exclusive
    metadata lock, so it runs fail-fast like every other boot DDL here."""
    from sqlalchemy import text

    insp = db.inspect(db.engine)
    have = set(insp.get_table_names())
    dialect = db.engine.dialect.name
    for old, new in (('results', 'club_results'), ('time_trials', 'best_times')):
        if old not in have or new in have:
            continue
        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                    conn.execute(text(f'ALTER TABLE `{old}` RENAME TO `{new}`'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(f'ALTER TABLE {old} RENAME TO {new}'))
        except Exception as e:
            if '1025' not in str(e) and 'cannot' not in str(e).lower():
                raise


def _ensure_user_stat_columns(db) -> None:
    """Additive migration for databases created before User.total_distance_m /
    stages_driven. create_all only creates missing tables, so pre-existing users
    tables need the columns added explicitly (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('users')}
    wanted = {'total_distance_m': 'BIGINT NOT NULL DEFAULT 0',
              'stages_driven': 'INTEGER NOT NULL DEFAULT 0'}
    for name, ddl in wanted.items():
        if name in cols:
            continue
        try:
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE users ADD COLUMN {name} {ddl}'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise


def _ensure_user_profile_columns(db) -> None:
    """Additive migration for databases created before User favorites + profile
    stat visibility flags. create_all only creates missing tables, so pre-
    existing users tables need the columns added explicitly (works on SQLite and
    MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('users')}
    wanted = {
        'favorite_car_id': 'INTEGER NULL',
        'favorite_location_id': 'INTEGER NULL',
        'show_device_name': 'BOOLEAN NOT NULL DEFAULT 1',
        'show_days_played': 'BOOLEAN NOT NULL DEFAULT 1',
        'show_seconds_played': 'BOOLEAN NOT NULL DEFAULT 1',
        'show_sessions': 'BOOLEAN NOT NULL DEFAULT 1',
    }
    for name, ddl in wanted.items():
        if name in cols:
            continue
        try:
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE users ADD COLUMN {name} {ddl}'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise


def _ensure_user_token_columns(db) -> None:
    """Additive migration for databases created before the User token-expiry +
    PBKDF2 cost columns (verify_token_created_at / reset_token_created_at /
    password_iterations). create_all only creates missing tables, so pre-existing
    users tables need the columns added explicitly (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('users')}
    wanted = {
        'verify_token_created_at': 'DATETIME NULL',
        'reset_token_created_at': 'DATETIME NULL',
        'password_iterations': 'INTEGER NULL',
    }
    for name, ddl in wanted.items():
        if name in cols:
            continue
        try:
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE users ADD COLUMN {name} {ddl}'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise


def _ensure_draft_permanent_column(db) -> None:
    """Additive migration for databases created before ChampionshipDraft.permanent.

    create_all only creates missing tables, so pre-existing championship_drafts
    tables need the column added explicitly (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('championship_drafts')}
    if 'permanent' in cols:
        return
    try:
        with db.engine.begin() as conn:
            conn.execute(text(
                'ALTER TABLE championship_drafts '
                'ADD COLUMN permanent BOOLEAN NOT NULL DEFAULT 0'))
    except OperationalError as e:
        # Lost the boot race to another worker adding the same column.
        if '1060' not in str(e) and 'duplicate column' not in str(e):
            raise


def _ensure_download_asset_versioning(db) -> None:
    """Versioned LO download area (2026-12-27): the single 'lo' asset row
    becomes one row per uploaded version. Migrate the live table — rename
    enabled -> published, add version/label/published_at, and drop the unique
    index on `key` so several rows can share key='lo'. create_all covers fresh
    databases; this is a no-op there (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    insp = db.inspect(db.engine)
    cols = {c['name'] for c in insp.get_columns('download_assets')}
    dialect = db.engine.dialect.name

    if 'published' not in cols:
        if 'enabled' in cols:
            stmt = (
                'ALTER TABLE download_assets CHANGE `enabled` `published` '
                'TINYINT(1) NOT NULL DEFAULT 1'
                if dialect == 'mysql' else
                'ALTER TABLE download_assets RENAME COLUMN enabled TO published')
            try:
                with db.engine.begin() as conn:
                    conn.execute(text(stmt))
            except OperationalError as e:
                # Boot race: another worker renamed first -> unknown column.
                if '1054' not in str(e) and 'unknown column' not in str(e).lower():
                    raise

    for name, ddl in {
        'version': 'VARCHAR(16) NULL',
        'label': 'VARCHAR(120) NULL',
        'published_at': 'DATETIME NULL',
    }.items():
        if name in cols:
            continue
        try:
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE download_assets ADD COLUMN {name} {ddl}'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise

    # Several rows share key='lo' now — the old unique index must go. The
    # live MySQL index name may itself carry backticks, so strip before quoting.
    for idx in insp.get_indexes('download_assets'):
        names = [str(c).strip('`"') for c in (idx.get('column_names') or [])]
        if not (idx.get('unique') and names == ['key']):
            continue
        idx_name = str(idx['name']).strip('`"')
        quote = '`' if dialect == 'mysql' else '"'
        stmt = (f'ALTER TABLE download_assets DROP INDEX {quote}{idx_name}{quote}'
                if dialect == 'mysql' else f'DROP INDEX {quote}{idx_name}{quote}')
        try:
            with db.engine.begin() as conn:
                conn.execute(text(stmt))
        except OperationalError:
            pass   # another worker dropped it first


def _ensure_tt_splits_column(db) -> None:
    """Additive migration for databases created before TimeTrialEntry.splits_json.

    create_all only creates missing tables, so pre-existing best_times
    (renamed from time_trials at boot) need the column added explicitly
    (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('best_times')}
    if 'splits_json' in cols:
        return
    try:
        with db.engine.begin() as conn:
            conn.execute(text(
                'ALTER TABLE best_times ADD COLUMN splits_json TEXT NULL'))
    except OperationalError as e:
        # Lost the boot race to another worker adding the same column.
        if '1060' not in str(e) and 'duplicate column' not in str(e):
            raise


def _ensure_tt_ghost_column(db) -> None:
    """Widen best_times.ghost_data_b64 from TEXT (65,535-byte cap) to MEDIUMTEXT.

    A long stage's base64 ghost can exceed the TEXT cap; inserting it raised
    MySQL error 1406 and 500'd the whole time-trial-submit, so only the
    splits-only channel landed and the best was stored with a NULL ghost.
    Additive migration for databases created before the column was widened:
    create_all only creates missing tables, so pre-existing best_times need the
    type changed explicitly. No-op on fresh DBs (already MEDIUMTEXT) and on
    SQLite (its TEXT is unbounded)."""
    if db.engine.dialect.name != 'mysql':
        return
    from sqlalchemy import text

    with db.engine.connect() as conn:
        row = conn.execute(text(
            "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='best_times' "
            "AND COLUMN_NAME='ghost_data_b64'")).fetchone()
    if not row or 'mediumtext' in str(row[0]).lower():
        return
    with db.engine.begin() as conn:
        conn.execute(text('SET SESSION lock_wait_timeout = 30'))
        conn.execute(text(
            'ALTER TABLE best_times MODIFY ghost_data_b64 MEDIUMTEXT NULL'))


def _ensure_tt_penalties_column(db) -> None:
    """Additive migration for databases created before TimeTrialEntry.penalties_ms."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('best_times')}
    if 'penalties_ms' in cols:
        return
    try:
        with db.engine.begin() as conn:
            conn.execute(text(
                'ALTER TABLE best_times ADD COLUMN penalties_ms BIGINT NULL'))
    except OperationalError as e:
        if '1060' not in str(e) and 'duplicate column' not in str(e):
            raise


def _ensure_club_stage_states(db) -> None:
    """Move the heavy per-stage club-result fields into club_stage_states.

    stages_json / in_progress_json used to carry tuning_setup_b64, comp_damage
    and vehicle_mud inline; a long multi-leg championship grew one cell past
    MySQL's 65,535-byte TEXT cap and 500'd stage-complete (error 1406). The
    heavy fields now live in club_stage_states (one row per flat stage
    ordinal) and are re-attached on read by events.entries_for_event, so
    every consumer sees the same shape as before.

    Additive: (1) widens both JSON columns to MEDIUMTEXT (no-op off MySQL —
    SQLite TEXT is unbounded), (2) one-shot backfill that copies every stored
    blob into the side table and strips it from the JSON — no result data is
    lost. Idempotent: skips when no row still carries a tuning key; safe under
    multi-worker boot races (idempotent upserts, retry on duplicate key)."""
    from sqlalchemy import text

    if db.engine.dialect.name == 'mysql':
        for col in ('stages_json', 'in_progress_json'):
            with db.engine.connect() as conn:
                row = conn.execute(text(
                    "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='club_results' "
                    f"AND COLUMN_NAME='{col}'")).fetchone()
            if not row or 'mediumtext' in str(row[0]).lower():
                continue
            with db.engine.begin() as conn:
                conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                conn.execute(text(
                    f'ALTER TABLE club_results MODIFY {col} MEDIUMTEXT NULL'))

    import time as _time

    from sqlalchemy.exc import IntegrityError, OperationalError

    def _pending() -> int:
        with db.engine.connect() as conn:
            return conn.execute(text(
                "SELECT COUNT(*) FROM club_results WHERE "
                "stages_json LIKE '%tuning_setup_b64%' OR "
                "in_progress_json LIKE '%tuning_setup_b64%'")).scalar()

    # A single host-wide lock (POSIX only — local Windows test runs are
    # single-process): multi-worker boots must not backfill concurrently,
    # since simultaneous inserts into the same unique key deadlock in
    # InnoDB (1213 took the first deploy down). Losers wait, then see
    # _pending() == 0 and skip.
    import os

    lock = None
    if os.name == 'posix':
        import fcntl

        # Private dir under the web root (service-user-owned), not /tmp: a
        # fixed-name lock in world-writable /tmp is unwritable after a service
        # user switch and a symlink target for local users.
        run_dir = Path(__file__).resolve().parent.parent / '.run'
        run_dir.mkdir(mode=0o700, exist_ok=True)
        lock = open(run_dir / 'club_stage_states_backfill.lock', 'w')
        fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        for _attempt in range(5):
            if _pending() == 0:
                return
            try:
                _backfill_club_stage_states(db)
                return
            except IntegrityError:
                # Lost the race to a concurrent writer — re-check.
                db.session.rollback()
            except OperationalError as e:
                db.session.rollback()
                if '1213' not in str(e):
                    raise
            _time.sleep(1.0 + _attempt)
        raise RuntimeError('club_stage_states backfill did not converge')
    finally:
        if lock is not None:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


def _backfill_club_stage_states(db) -> None:
    """One transaction: copy heavy fields out of every club_results row into
    club_stage_states, then strip them from both JSON columns."""
    import json

    from .models import ClubStageState, Result as ClubResult

    heavy = ('tuning_setup_b64', 'comp_damage', 'vehicle_mud')
    for r in ClubResult.query.all():
        stages = json.loads(r.stages_json or '[]')
        ip = json.loads(r.in_progress_json or '{}')
        # Collect per flat index: stage-entry values win (what reads used to
        # see), the stage-begin capture fills what has no completed entry yet.
        collected: dict[int, dict] = {}
        for i, s in enumerate(stages):
            if not isinstance(s, dict):
                continue
            vals = {k: s.pop(k) for k in heavy if k in s}
            if vals:
                collected[i] = vals
        for key, ip_entry in list(ip.items()):
            if not isinstance(ip_entry, dict):
                continue
            try:
                idx = int(key)
            except (TypeError, ValueError):
                continue
            vals = {k: v for k, v in ip_entry.items() if k in heavy}
            for k in vals:
                del ip_entry[k]
            if vals and idx not in collected:
                collected[idx] = vals
        for idx, vals in collected.items():
            tuning = vals.get('tuning_setup_b64')
            damage = vals.get('comp_damage')
            mud = vals.get('vehicle_mud')
            if not (tuning or damage is not None or mud is not None):
                continue
            st = ClubStageState.query.filter_by(
                event_id=r.event_id, username=r.username,
                flat_stage_index=idx).first()
            if st is None:
                st = ClubStageState(event_id=r.event_id, username=r.username,
                                    flat_stage_index=idx)
                db.session.add(st)
            if tuning:
                st.tuning_setup_b64 = tuning
            if damage is not None:
                st.comp_damage_json = json.dumps(damage)
            if mud is not None:
                st.vehicle_mud_json = json.dumps(mud)
        r.stages_json = json.dumps(stages)
        r.in_progress_json = json.dumps(ip)
    db.session.commit()


def _ensure_tt_vehicle_key(db) -> None:
    """Historical re-key migration (v0.1.53): databases created before
    TimeTrialEntry was keyed per car.

    Old schema: unique (vclass, track, conditions, category, username), vehicle_id
    nullable. New schema: unique (vehicle_id, track, conditions, category,
    username), vehicle_id NOT NULL — vclass is kept as a stored column for future
    class-based UI. No-ops on fresh and already-migrated databases."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    insp = db.inspect(db.engine)
    indexes = insp.get_indexes('best_times')
    old_key = ('vclass', 'track', 'conditions', 'category', 'username')
    if not any(tuple(ix['column_names']) == old_key for ix in indexes):
        return
    name = next(ix['name'] for ix in indexes if tuple(ix['column_names']) == old_key)
    dialect = db.engine.dialect.name
    try:
        with db.engine.begin() as conn:
            if dialect == 'mysql':
                conn.execute(text(
                    f'ALTER TABLE best_times DROP INDEX `{name}`'))
                conn.execute(text(
                    'ALTER TABLE best_times ADD CONSTRAINT uq_time_trials_vehicle '
                    'UNIQUE (vehicle_id, track, conditions, category, username)'))
            else:  # sqlite (only reachable on a stale dev DB)
                conn.execute(text(f'DROP INDEX IF EXISTS {name}'))
                conn.execute(text(
                    'CREATE UNIQUE INDEX uq_time_trials_vehicle ON best_times '
                    '(vehicle_id, track, conditions, category, username)'))
    except OperationalError as e:
        # Lost the boot race to another worker doing the same re-key.
        if not ('1091' in str(e) or '1061' in str(e)
                or 'no such index' in str(e).lower()
                or 'already exists' in str(e).lower()):
            raise

    # vehicle_id NOT NULL — an independent step (a partially migrated DB must be
    # able to finish it even after the old key is gone). The COUNT runs on its
    # own short-lived connection so no transaction is left open while the DDL
    # waits for an exclusive metadata lock (an open session transaction would
    # deadlock the ALTER against itself).
    cols = {c['name']: c for c in db.inspect(db.engine).get_columns('best_times')}
    if dialect == 'mysql' and cols.get('vehicle_id', {}).get('nullable'):
        with db.engine.connect() as conn:
            nulls = conn.execute(
                text('SELECT COUNT(*) FROM best_times WHERE vehicle_id IS NULL')).scalar()
        if nulls == 0:
            try:
                with db.engine.begin() as conn:
                    conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                    conn.execute(text(
                        'ALTER TABLE best_times MODIFY COLUMN vehicle_id INTEGER NOT NULL'))
            except OperationalError:
                pass  # lost the boot race; another worker applied it


def _ensure_best_times_key(db) -> None:
    """v0.1.58 re-key of best_times (renamed from time_trials): the unique key
    drops `category` — personal bests are per user + car + track + conditions
    regardless of run type, and category is kept only as a stored informational
    column (the game's leaderboard-type flag of the best run).

    Steps: drop the old 5-column key, dedupe rows that collide on the new 4-
    column key (keep the fastest; ties prefer the row carrying a ghost), add
    uq_best_times_key, and rename the stale username index. No-ops once the new
    key is in place."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from .models import TimeTrialEntry

    insp = db.inspect(db.engine)
    dialect = db.engine.dialect.name
    indexes = insp.get_indexes('best_times')
    old_key_cols = {'vehicle_id', 'track', 'conditions', 'category', 'username'}
    # A fresh database already has uq_best_times_key from create_all and no old
    # key, so the whole function is a no-op there.
    old_ix = next((ix for ix in indexes
                   if set(ix['column_names']) == old_key_cols), None)

    if old_ix is not None:
        # Dedupe BEFORE the new key lands — on a short-lived session so no
        # transaction outlives the DDL below.
        rows = db.session.query(TimeTrialEntry).all()
        groups = {}
        for r in rows:
            groups.setdefault((r.vehicle_id, r.track, r.conditions, r.username),
                              []).append(r)
        for group in groups.values():
            if len(group) < 2:
                continue
            best_ms = min(r.stage_time_ms or 0 for r in group)
            tied = [r for r in group if (r.stage_time_ms or 0) == best_ms]
            keep = next((r for r in tied if r.ghost_data_b64), tied[0])
            for r in group:
                if r is not keep:
                    db.session.delete(r)
        db.session.commit()

        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                    conn.execute(
                        text(f'ALTER TABLE best_times DROP INDEX `{old_ix["name"]}`'))
                    conn.execute(text(
                        'ALTER TABLE best_times ADD CONSTRAINT uq_best_times_key '
                        'UNIQUE (vehicle_id, track, conditions, username)'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(f'DROP INDEX IF EXISTS {old_ix["name"]}'))
                    conn.execute(text(
                        'CREATE UNIQUE INDEX uq_best_times_key ON best_times '
                        '(vehicle_id, track, conditions, username)'))
        except OperationalError as e:
            # Lost the boot race to another worker doing the same re-key.
            if not ('1091' in str(e) or '1061' in str(e)
                    or 'no such index' in str(e).lower()
                    or 'already exists' in str(e).lower()):
                raise

    # Stale username index from the time_trials era — rename on MySQL (SQLite
    # dev DBs are scratch; a fresh one gets the right name from create_all).
    if dialect == 'mysql':
        have_ix = {ix['name'] for ix in db.inspect(db.engine).get_indexes('best_times')}
        if 'ix_time_trials_username' in have_ix and 'ix_best_times_username' not in have_ix:
            try:
                with db.engine.begin() as conn:
                    conn.execute(text(
                        'ALTER TABLE best_times RENAME INDEX ix_time_trials_username '
                        'TO ix_best_times_username'))
            except OperationalError:
                pass  # lost the boot race; another worker renamed it


def _ensure_best_times_compound(db) -> None:
    """Tyre-compound re-key of best_times: personal bests are now tracked per
    tyre compound, so the unique key gains tyre_compound.

    Steps (each idempotent — a partially migrated DB finishes on next boot):
    1. add the tyre_compound column (0 = unknown);
    2. one-shot backfill from stage_runs — the StageEnded snapshot is the only
       channel that reports the compound: prefer the run whose time matches the
       stored best exactly, else the most recent same car + track + conditions
       run with a known compound;
    3. re-key uq_best_times_key from 4 to 5 columns (no dedupe needed — adding
        a column to a unique key cannot create collisions).

    No-ops on a fresh database (create_all already builds the new schema).

    Note: on the FIRST boot after the column is added, every gunicorn worker
    backfills the full zero-row set concurrently and InnoDB may deadlock one of
    them (1213) — that worker fails to boot, systemd restarts the service, and
    the retry finishes the job (observed in production 2026-11-20). Afterwards
    only unresolvable rows stay at 0 and emit no UPDATEs. A second failure mode
    (production 2026-11-21): a placeholder orphaned by a 1 ms channel skew
    resolves onto a compound its group already has — the backfill now merges it
    into the sibling instead of crashing the boot with a unique-key violation."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from .models import StageRun, TimeTrialEntry

    insp = db.inspect(db.engine)
    dialect = db.engine.dialect.name
    cols = {c['name'] for c in insp.get_columns('best_times')}

    if 'tyre_compound' not in cols:
        try:
            with db.engine.begin() as conn:
                conn.execute(text(
                    'ALTER TABLE best_times ADD COLUMN tyre_compound '
                    'INTEGER NOT NULL DEFAULT 0'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise

    # Rows still at 0 (freshly added column, or a placeholder left behind when
    # the client died between PostTime and its StageEnded snapshot).
    zero = db.session.query(TimeTrialEntry).filter_by(tyre_compound=0).all()
    if zero:
        pool: dict = {}
        for sr_username, sr_vehicle, sr_track, sr_cond, sr_ms, sr_compound, sr_at in \
                db.session.query(StageRun.username, StageRun.vehicle_id,
                                 StageRun.track_model_id, StageRun.conditions_id,
                                 StageRun.time_ms, StageRun.tyre_compound,
                                 StageRun.received_at).all():
            if not sr_compound or not sr_vehicle or sr_track is None:
                continue
            key = (sr_username, sr_vehicle, str(sr_track)[:8],
                   str(sr_cond)[:8] if sr_cond is not None else '0')
            pool.setdefault(key, []).append((sr_ms or 0, sr_compound, sr_at))
        # Per-compound sibling rows indexed by the 4-tuple — a placeholder whose
        # resolved compound already exists in its group must be merged into that
        # row, not re-keyed onto it (unique-key violation).
        sibs: dict = {}
        for s in db.session.query(TimeTrialEntry).filter(
                TimeTrialEntry.tyre_compound != 0).all():
            sibs.setdefault((s.vehicle_id, str(s.track)[:8],
                             str(s.conditions)[:8], s.username), []).append(s)
        for b in zero:
            candidates = pool.get(
                (b.username, b.vehicle_id, str(b.track)[:8], str(b.conditions)[:8])) \
                or []
            pick = next(((ms, c, at) for ms, c, at in candidates
                         if ms == (b.stage_time_ms or 0)), None)
            if pick is None and candidates:
                pick = max(candidates, key=lambda t: t[2] or datetime.min)
            if pick is None:
                continue
            target = int(pick[1])
            sib = next((s for s in sibs.get(
                    (b.vehicle_id, str(b.track)[:8], str(b.conditions)[:8],
                     b.username), []) if s.tyre_compound == target), None)
            if sib is not None:
                # Orphaned placeholder — its snapshot filed a second row because
                # the channels' ms differed (observed in production 2026-11-21).
                # Fold it into the sibling instead of re-keying onto it: keep the
                # strictly faster time, fill payload the sibling lacks.
                if (b.stage_time_ms or 0) < (sib.stage_time_ms or 0):
                    sib.stage_time_ms = b.stage_time_ms
                    sib.vclass = b.vclass
                    if b.category:
                        sib.category = b.category
                    if b.livery_id is not None:
                        sib.livery_id = b.livery_id
                    if b.using_wheel is not None:
                        sib.using_wheel = b.using_wheel
                    if b.using_assists is not None:
                        sib.using_assists = b.using_assists
                    if b.ghost_data_b64:
                        sib.ghost_data_b64 = b.ghost_data_b64
                    if b.splits_json:
                        sib.splits_json = b.splits_json
                else:
                    if sib.livery_id is None and b.livery_id is not None:
                        sib.livery_id = b.livery_id
                    if sib.using_wheel is None and b.using_wheel is not None:
                        sib.using_wheel = b.using_wheel
                    if sib.using_assists is None and b.using_assists is not None:
                        sib.using_assists = b.using_assists
                    if not sib.ghost_data_b64 and b.ghost_data_b64:
                        sib.ghost_data_b64 = b.ghost_data_b64
                    if sib.splits_json is None and b.splits_json:
                        sib.splits_json = b.splits_json
                db.session.delete(b)
            else:
                b.tyre_compound = target
        db.session.commit()

    indexes = db.inspect(db.engine).get_indexes('best_times')
    old_ix = next((ix for ix in indexes
                   if set(ix['column_names']) == {'vehicle_id', 'track',
                                                  'conditions', 'username'}), None)
    if old_ix is not None:
        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                    conn.execute(
                        text(f'ALTER TABLE best_times DROP INDEX `{old_ix["name"]}`'))
                    conn.execute(text(
                        'ALTER TABLE best_times ADD CONSTRAINT uq_best_times_key '
                        'UNIQUE (vehicle_id, track, conditions, username, '
                        'tyre_compound)'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(f'DROP INDEX IF EXISTS {old_ix["name"]}'))
                    conn.execute(text(
                        'CREATE UNIQUE INDEX uq_best_times_key ON best_times '
                        '(vehicle_id, track, conditions, username, tyre_compound)'))
        except OperationalError as e:
            # Lost the boot race to another worker doing the same re-key.
            if not ('1091' in str(e) or '1061' in str(e)
                    or 'no such index' in str(e).lower()
                    or 'already exists' in str(e).lower()):
                raise

def _ensure_best_times_nationality(db) -> None:
    """Additive re-add of best_times.nationality_id (dropped by the tyre-
    compound re-key back when the in-game TT board served no flags): the TT
    board now carries each driver's game nationality id, recorded from the
    PostTime's NationalityId. 0 = unknown until a run carries one.

    No-op on a fresh database (create_all already builds the column)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    cols = {c['name'] for c in db.inspect(db.engine).get_columns('best_times')}
    if 'nationality_id' not in cols:
        try:
            with db.engine.begin() as conn:
                conn.execute(text(
                    'ALTER TABLE best_times ADD COLUMN nationality_id '
                    'INTEGER NOT NULL DEFAULT 0'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise


def _ensure_best_times_physics(db) -> None:
    """Physics re-key of best_times: personal bests are now tracked per
    physics model (orig/rev/sim/epm), so the unique key gains a physics column.

    Steps (each idempotent — a partially migrated DB finishes on next boot):
    1. add the physics column, default 'orig' (every pre-LO run was original
       physics; vanilla clients keep filing under it);
    2. re-key uq_best_times_key from 5 to 6 columns (no dedupe needed — every
       existing row carries the same 'orig' value, so adding a constant column
       cannot create collisions).

    No-ops on a fresh database (create_all already builds the new schema).
    Must run BEFORE _ensure_best_times_key/_ensure_best_times_compound: both
    issue ORM full-SELECTs on TimeTrialEntry, which reference the physics
    column and would crash the boot on a live DB that still lacks it."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    insp = db.inspect(db.engine)
    dialect = db.engine.dialect.name
    cols = {c['name'] for c in insp.get_columns('best_times')}

    if 'physics' not in cols:
        try:
            with db.engine.begin() as conn:
                conn.execute(text(
                    'ALTER TABLE best_times ADD COLUMN physics '
                    "VARCHAR(8) NOT NULL DEFAULT 'orig'"))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise

    indexes = db.inspect(db.engine).get_indexes('best_times')
    old_ix = next((ix for ix in indexes
                   if set(ix['column_names']) == {'vehicle_id', 'track',
                                                  'conditions', 'username',
                                                  'tyre_compound'}), None)
    if old_ix is not None:
        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text('SET SESSION lock_wait_timeout = 30'))
                    conn.execute(
                        text(f'ALTER TABLE best_times DROP INDEX `{old_ix["name"]}`'))
                    conn.execute(text(
                        'ALTER TABLE best_times ADD CONSTRAINT uq_best_times_key '
                        'UNIQUE (vehicle_id, track, conditions, username, '
                        'tyre_compound, physics)'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(f'DROP INDEX IF EXISTS {old_ix["name"]}'))
                    conn.execute(text(
                        'CREATE UNIQUE INDEX uq_best_times_key ON best_times '
                        '(vehicle_id, track, conditions, username, '
                        'tyre_compound, physics)'))
        except OperationalError as e:
            # Lost the boot race to another worker doing the same re-key.
            if not ('1091' in str(e) or '1061' in str(e)
                    or 'no such index' in str(e).lower()
                    or 'already exists' in str(e).lower()):
                raise


def _ensure_stage_run_columns(db) -> None:
    """Additive migration for databases created before StageRun.splits_json /
    flat_stage_index / input_method / camera_position / comp_damage_json /
    penalties_ms + the stats indexes.

    create_all only creates missing tables, so pre-existing stage_runs tables
    need the columns/indexes added explicitly (works on SQLite and MySQL)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    insp = db.inspect(db.engine)
    cols = {c['name'] for c in insp.get_columns('stage_runs')}
    wanted = {
        'splits_json': 'TEXT NULL',
        'flat_stage_index': 'INTEGER NULL',
        'input_method': 'VARCHAR(16) NULL',
        'camera_position': 'VARCHAR(16) NULL',
        'conditions_id': 'INTEGER NULL',
        'comp_damage_json': 'TEXT NULL',
        'penalties_ms': 'BIGINT NULL',
    }
    for name, ddl in wanted.items():
        if name in cols:
            continue
        try:
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE stage_runs ADD COLUMN {name} {ddl}'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise

    dialect = db.engine.dialect.name
    wanted_indexes = {
        'ix_stage_runs_track_vehicle': ('track_model_id', 'vehicle_id'),
        'ix_stage_runs_vehicle': ('vehicle_id',),
        'ix_stage_runs_event_slot': ('event_id', 'username', 'flat_stage_index'),
    }
    have = {ix['name']: tuple(ix['column_names']) for ix in insp.get_indexes('stage_runs')}
    for name, columns in wanted_indexes.items():
        if have.get(name) == columns:
            continue
        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text(
                        f'ALTER TABLE stage_runs ADD INDEX `{name}` '
                        f'({", ".join(columns)})'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(
                        f'CREATE INDEX IF NOT EXISTS {name} ON stage_runs '
                        f'({", ".join(columns)})'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same index.
            if '1061' not in str(e) and 'already exists' not in str(e):
                raise


def _ensure_best_times_run_column(db) -> None:
    """Additive migration for databases created before TimeTrialEntry.run_id +
    its index (create_all only creates missing tables)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    insp = db.inspect(db.engine)
    cols = {c['name'] for c in insp.get_columns('best_times')}
    dialect = db.engine.dialect.name
    if 'run_id' not in cols:
        try:
            with db.engine.begin() as conn:
                conn.execute(text(
                    'ALTER TABLE best_times ADD COLUMN run_id INTEGER NULL'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same column.
            if '1060' not in str(e) and 'duplicate column' not in str(e):
                raise

    have = {ix['name']: tuple(ix['column_names']) for ix in insp.get_indexes('best_times')}
    if have.get('ix_best_times_run_id') != ('run_id',):
        try:
            with db.engine.begin() as conn:
                if dialect == 'mysql':
                    conn.execute(text(
                        'ALTER TABLE best_times ADD INDEX `ix_best_times_run_id` (run_id)'))
                else:  # sqlite (only reachable on a stale dev DB)
                    conn.execute(text(
                        'CREATE INDEX IF NOT EXISTS ix_best_times_run_id ON best_times (run_id)'))
        except OperationalError as e:
            # Lost the boot race to another worker adding the same index.
            if '1061' not in str(e) and 'already exists' not in str(e):
                raise


def _load_dotenv_local() -> None:
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for candidate in (os.path.join(base, '.env'), os.path.join(base, '..', '.env')):
        if os.path.exists(candidate):
            with open(candidate) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    key, val = line.split('=', 1)
                    os.environ.setdefault(key.strip(), val.strip())
            return
