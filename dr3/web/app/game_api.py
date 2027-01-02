"""Game-facing REST API (called by each player's local dr2server).

Exact contract of the club-site game API (see docs/notes/web_server_api.md):
Bearer ``dr3_`` token auth (legacy ``df_`` tokens remain valid), JSON in/out.
Web-page routes live in ``pages``.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from flask import Blueprint, current_app, g, jsonify, redirect, request, session, url_for
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from . import csrf
from .auth import (
    check_password,
    create_user,
    cron_auth_required,
    game_auth_required,
    issue_game_token,
    login_required,
    send_email,
)
from .db import db
from .clubs import auto_join_club, club_is_visible_to
from .ratelimit import limiter
from .events import (
    champ_stage_layout,
    entries_for_event,
    entry_nationality,
    event_is_active,
    event_is_upcoming,
    get_all_events,
    get_event,
    get_result,
    sort_events,
    upsert_result,
    upsert_stage_state,
    validate_id,
)
from .ghost import decode_meta
from .models import (Club, ClubMember, GameToken, GhostDecode, Result, StageRun,  # noqa: E501
                      TTLeaderboardId, TimeTrialEntry, User, utcnow)
from .scoring import (car_label, championship_points, championship_view,  # noqa: E501
                      entries_filtered_by_physics, flat_stage_bogeys_ms,
                      overall_rank_key, vehicle_meta)
from .tables import RX_LOCATIONS, normalize_championship
from dr2server.game_data import VEHICLES, Track, vehicle_class_id_for_label
from dr2server.stage_limits import stage_limit_ms

game_api_bp = Blueprint('game_api', __name__)


def _api_error(message: str, status: int = 400):
    return jsonify({'ok': False, 'error': message}), status


def _stable_int_id(string_id: str, base: int = 100000) -> int:
    """Derive a stable positive integer from a string (md5-based)."""
    h = int.from_bytes(hashlib.md5(string_id.encode()).digest()[:4], 'little')
    return base + (h % 90000)


def _client_version_file() -> Path:
    """VERSION.txt next to the served client zip (dr3/dist/)."""
    return Path(__file__).resolve().parents[2] / 'dist' / 'VERSION.txt'


# ── Submission validation ────────────────────────────────

# Well beyond any real stage run — caps stored values so a tampered local
# server can't poison leaderboards/totals with absurd numbers.
_STAGE_TIME_CAP_MS = 3_600_000
_TUNING_B64_MAX_LEN = 65_536
_DAMAGE_JSON_MAX_LEN = 16_384

# Submissions are accepted inside the event window plus a small grace so
# player clock skew (or finishing on the closing second) never drops a real
# run, while submissions for long-finished events are still rejected.
_SUBMIT_GRACE_S = 300

# Physics models the LO channel can carry (orig/rev/sim/epm from its path
# prefix; sim = Simulation FFB mode, same physics as rev, different FFB).
_PHYSICS_VALUES = ('orig', 'rev', 'sim', 'epm')

# Typed per-stage fields: name -> (min, max). Unknown keys in a submission are
# dropped, never stored — stage-entry JSON is only ever written by us.
_STAGE_INT_FIELDS = {
    'vehicle_id': (0, 65_535),
    # 65000 covers the community-livery band (6001-65000) the LO DLL sends.
    'livery_id': (0, 65_000),
    'nationality_id': (0, 9_999),
    'tyre_compound': (0, 63),
    'tyres_remaining': (0, 63),
    'spare_tyres': (0, 63),
    'race_status': (0, 15),
    'meters_driven': (0, 20_000_000),
    'distance_driven': (0, 20_000_000),
    'penalties_ms': (0, _STAGE_TIME_CAP_MS),
    'repair_penalty_ms': (0, _STAGE_TIME_CAP_MS),
}
_STAGE_BOOL_FIELDS = ('using_wheel', 'using_assists', 'has_repaired')

# Typed float fields: name -> (min, max). Stored as the game sent them
# (rounded to 2 decimals) — percent_of_stage_completed is a DNF/retirement
# progress value (LO 0.7.43), meaningful only when race_status != 0.
_STAGE_FLOAT_FIELDS = {
    'percent_of_stage_completed': (0, 100),
}


def _as_int(value):
    """Lenient int parse for JSON payloads: ints, integral floats and numeric
    strings. Anything else (bools, garbage) -> None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _stage_position(event: dict, event_index, stage_index):
    """Validated flat stage ordinal for a submission, or None when out of the
    event's bounds. Leg 0 accepts any global index (the leaderboard
    pre-persist sends the flat index with no leg); later legs must point
    inside their own leg."""
    layout = champ_stage_layout(event)
    if not layout:
        return None
    ei = _as_int(event_index or 0)
    si = _as_int(stage_index)
    if ei is None or si is None or si < 0:
        return None
    total = sum(layout)
    if ei <= 0:
        return si if si < total else None
    if ei >= len(layout) or si >= layout[ei]:
        return None
    return sum(layout[:ei]) + si


def _layout_track_model(event: dict, flat_pos: int) -> int | None:
    """The track model id at one flat championship position, from the event's
    leg layout (same numeric space as StageRun.track_model_id on finished
    rows). None when the position is outside the layout."""
    evs = event.get('events')
    legs = [ev.get('stages') or [] for ev in evs] if evs \
        else [event.get('stages') or []]
    pos = 0
    for stages in legs:
        if flat_pos < pos + len(stages):
            return _as_int(stages[flat_pos - pos].get('track_id'))
        pos += len(stages)
    return None


# The dispatcher serves a club championship's challenge as md5(event_id) in the
# 200000 space (dispatcher._stable_int_id, base=200000), leg i as base+i — a
# deterministic function of the event id, so a snapshot that dropped its
# event_id can still be linked back (DNF close-outs do drop it). Rebuilt at
# most once per TTL; collisions are dropped from the map rather than guessed.
_CLUB_CHAL_REVERSE_TTL_S = 300
_chal_reverse_cache = {'at': 0.0, 'map': {}}


def _club_event_from_challenge(challenge_id: int) -> str | None:
    """Reverse the deterministic club-challenge id to its event id, or None
    when the id isn't a known club championship (or the match is ambiguous)."""
    now = time.monotonic()
    if now - _chal_reverse_cache['at'] < _CLUB_CHAL_REVERSE_TTL_S and \
            _chal_reverse_cache['map']:
        return _chal_reverse_cache['map'].get(challenge_id)
    hits: dict[int, set] = {}
    for e in get_all_events():
        eid = str(e.get('id') or '')
        if not eid:
            continue
        base = _stable_int_id(eid, 200000)
        n = max(len(champ_stage_layout(e)), 1)
        for cid in set([base]) | set(range(base, base + n)):
            hits.setdefault(cid, set()).add(eid)
    _chal_reverse_cache['at'] = now
    _chal_reverse_cache['map'] = {c: next(iter(s)) for c, s in hits.items()
                                  if len(s) == 1}
    return _chal_reverse_cache['map'].get(challenge_id)


def _submission_leg_class(event: dict, pos, event_index) -> str:
    """Vehicle-class label the dispatcher served for the driven leg.

    A Rally Season gives every rally its own class while the top-level
    ``Event.car_class`` only carries the first leg's — so resolve the leg
    from the payload's ``event_index`` (the dispatcher sends the sub-event
    index) and, when absent, from the flat stage position. Falls back to the
    top-level value for legacy single-stage events."""
    legs = event.get('events') or []
    layout = champ_stage_layout(event)
    idx = None
    ei = _as_int(event_index or 0)
    if ei is not None and ei > 0 and ei < len(legs):
        idx = ei
    elif pos is not None and layout:
        acc = 0
        for i, count in enumerate(layout):
            if pos < acc + count:
                idx = i
                break
            acc += count
    if idx is not None and idx < len(legs):
        cls = legs[idx].get('car_class') or ''
        if cls:
            return cls
    return event.get('car_class') or ''


def _submission_window_ok(event: dict) -> bool:
    """Active flag + start/end window, with a clock-skew grace on both ends."""
    now = utcnow()
    if not event.get('active'):
        return False
    for key, sign in (('start_time', -1), ('end_time', 1)):
        raw = event.get(key)
        if not raw:
            continue
        try:
            bound = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            continue
        if sign < 0 and bound > now + timedelta(seconds=_SUBMIT_GRACE_S):
            return False
        if sign > 0 and bound < now - timedelta(seconds=_SUBMIT_GRACE_S):
            return False
    return True


# LO's DNF/retire fallback (0.7.43+) is a direct-REST stage-complete POST with
# race_status != 0 + percent_of_stage_completed. Until DLL 0.7.47 it keys the
# payload on the EgoNet StageComplete close-out index (= the leg's LAST stage
# on terminal damage) instead of the wrecked stage, which corrupts the marker
# block or a future slot (2026-12-24/25 incident; 12 rows repaired by
# tools/repair_dnf_fallback_rows.sh). The guard below relocates such POSTs to
# the wrecked stage while its close-out marker is still fresh, and rejects
# them when the keying can't be trusted.
_DNF_FALLBACK_REKEY_WINDOW_S = 60


def _parse_iso_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _slot_genuinely_finished(stages: list, pos: int, limit_ms: int) -> bool:
    """Whether one flat slot holds a real finish: a time inside the known
    limit (when the track has one), clean status. The post-wreck leaderboard
    pre-persist stores exactly the stage limit with rs=0 and must not count —
    nor may a DNF-flagged fill-in or an undriven placeholder."""
    entry = stages[pos] if pos < len(stages) else None
    if not isinstance(entry, dict):
        return False
    try:
        t = int(entry.get('time_ms') or 0)
        rs = int(entry.get('race_status') or 0)
    except (TypeError, ValueError):
        return False
    if t <= 0 or rs != 0:
        return False
    return limit_ms <= 0 or t < limit_ms


def _leg_prefix_completed(event: dict, stages: list, pos: int) -> bool:
    """True when every earlier slot of the leg containing ``pos`` holds a real
    finish — i.e. ``pos`` is the first undriven stage of that leg."""
    for rally in championship_view(event):
        lo = rally['offset']
        if not (lo <= pos < lo + rally['count']):
            continue
        legs_stages = rally['stages'] or []
        for k in range(lo, pos):
            tid = legs_stages[k - lo].get('track_id') \
                if k - lo < len(legs_stages) else None
            limit = stage_limit_ms(tid) if tid else 0
            if not _slot_genuinely_finished(stages, k, limit):
                return False
        return True
    # pos outside every leg — unresolvable layout; keep the legacy accept.
    return True


def _dnf_fallback_target(event: dict, stages: list, pos: int):
    """Where a fallback-shaped POST (rs != 0 + percent) may land: the flat
    position to store it at, or None to reject.

    1. Provably correct keying — every earlier slot of the driven leg is a real
       finish, so ``pos`` is the first undriven stage = the wreck (also covers
       single-stage legs and wrecks on a leg's final stage).
    2. Mis-keyed but identifiable — the close-out marker for this wreck is
       fresh: the mark_dnf branch stamps submitted_at only on the wrecked
       stage, so the most recently stamped DNF-flagged entry IS the wreck;
       relocate the payload there (what a correctly-keyed POST would have
       produced).
    3. Anything else — reject rather than corrupt a slot."""
    if _leg_prefix_completed(event, stages, pos):
        return pos
    wreck_pos = None
    wreck_ts = None
    for i, s in enumerate(stages):
        if not isinstance(s, dict) or not (s.get('race_status') or 0):
            continue
        ts = _parse_iso_ts(s.get('submitted_at'))
        if ts is None:
            continue
        if wreck_ts is None or ts > wreck_ts:
            wreck_pos, wreck_ts = i, ts
    if wreck_pos is not None and \
            (utcnow() - wreck_ts).total_seconds() <= _DNF_FALLBACK_REKEY_WINDOW_S:
        return wreck_pos
    return None


def _validate_stage_fields(data: dict) -> tuple[dict, str | None]:
    """Clean the typed stage fields out of a submission. Returns (fields,
    error); unknown keys are dropped so they can never land in stored JSON."""
    out: dict = {}
    for key, (lo, hi) in _STAGE_INT_FIELDS.items():
        if key not in data or data[key] is None:
            continue
        v = _as_int(data[key])
        if v is None or not lo <= v <= hi:
            return {}, f'invalid {key}'
        out[key] = v
    for key in _STAGE_BOOL_FIELDS:
        if key not in data or data[key] is None:
            continue
        if not isinstance(data[key], bool):
            return {}, f'invalid {key}'
        out[key] = data[key]
    for key, (lo, hi) in _STAGE_FLOAT_FIELDS.items():
        if key not in data or data[key] is None:
            continue
        raw = data[key]
        if isinstance(raw, bool):
            return {}, f'invalid {key}'
        if isinstance(raw, str):
            try:
                raw = float(raw.strip())
            except ValueError:
                return {}, f'invalid {key}'
        if not isinstance(raw, (int, float)) or not lo <= raw <= hi:
            return {}, f'invalid {key}'
        out[key] = round(float(raw), 2)
    physics = data.get('physics')
    if physics is not None:
        # Known models are stored; anything else is dropped (never rejected) —
        # a future physics model must not lose a real run.
        if isinstance(physics, str) and physics in _PHYSICS_VALUES:
            out['physics'] = physics
    splits = data.get('splits')
    if splits is not None:
        if (not isinstance(splits, list) or len(splits) > 512
                or any(not isinstance(x, (int, float)) or isinstance(x, bool)
                       or not 0 < x <= 3600 for x in splits)):
            return {}, 'invalid splits'
        out['splits'] = list(splits)
    tuning = data.get('tuning_setup_b64')
    if tuning is not None:
        if not isinstance(tuning, str) or len(tuning) > _TUNING_B64_MAX_LEN:
            return {}, 'invalid tuning_setup_b64'
        out['tuning_setup_b64'] = tuning
    for key in ('comp_damage', 'vehicle_mud'):
        val = data.get(key)
        if val is None:
            continue
        if not isinstance(val, dict) or len(json.dumps(val)) > _DAMAGE_JSON_MAX_LEN:
            return {}, f'invalid {key}'
        out[key] = val
    return out, None


def _event_visible_to(event: dict, user) -> bool:
    """Private clubs hide their events from non-members."""
    club_id = event.get('club_id')
    if not club_id:
        return True
    club = db.session.get(Club, club_id)
    if club is None:
        return True
    return club_is_visible_to(club, user)


def _flag_physics_mismatch(event: dict, username: str, pos, physics: str | None) -> None:
    """Log (never reject) a run whose physics model falls outside the event's
    ``settings.physics`` restriction. The LO path prefix says what the DLL ran;
    the club may have restricted which models count, so the mismatch is a data
    flag for standings review, not a reason to drop the submission."""
    if not physics:
        return
    allowed = (event.get('settings') or {}).get('physics')
    if isinstance(allowed, list) and allowed and physics not in allowed:
        print(f"[PHYSICS] {username} ran stage {pos + 1} of "
              f"{event.get('id')} with physics={physics!r} outside the "
              f"event restriction {allowed}")


@game_api_bp.route('/api/client-version')
def api_client_version():
    """Latest client version + per-platform download links. Public: the
    client's update banner polls this before login."""
    try:
        version = _client_version_file().read_text(encoding='utf-8').strip()
    except OSError:
        return _api_error('no client build published', 404)
    if not version:
        return _api_error('no client build published', 404)
    site = current_app.config['SITE_URL'].rstrip('/')
    out = {
        'ok': True,
        'version': version,
        'download_url': f'{site}/download/DR3-windows.zip',
    }
    # The Linux build is only advertised once it has been published — the
    # client picks its platform's link and treats a missing one as "no update".
    dist_dir = _client_version_file().parent
    if (dist_dir / 'DR3-linux-x86_64.tar.gz').is_file():
        out['download_url_linux'] = f'{site}/download/DR3-linux-x86_64.tar.gz'
    return jsonify(out)


def _club_dict(club: Club, user_id: int) -> dict:
    member = next((m for m in club.members if m.user_id == user_id), None)
    return {
        'id': club.id,
        'name': club.name,
        'description': club.description or '',
        'visibility': club.visibility,
        'join_policy': club.join_policy,
        # Reference contract: the creator's username (string) — it feeds the
        # game's CreatorName badge. The ORM column is a numeric FK instead.
        'created_by': club.owner.username if club.owner else '',
        'members': [
            {'user_id': m.user_id,
             'username': m.user.username if m.user else '',
             'role': m.role}
            for m in club.members
        ],
        'is_member': member is not None,
        'role': member.role if member else '',
    }


def _entrants_for_championship(champ: dict, member_usernames: set[str]) -> tuple[list[int], int]:
    """NumEntrants counts for a championship (LO club-info footer spec):
    distinct CURRENT members of the owning club who completed at least one
    stage — per leg (flat stage-ordinal ranges) and over the whole
    championship.  A completed stage is ``time_ms > 0`` with
    ``race_status == 0``: a DNF close-out may still carry the pre-persisted
    time-limit value, which must not count as done (same rule as
    ``rally_standings``).  Stages complete in order, so "finished at least
    the first stage" is exactly "finished any stage"."""
    legs = champ.get('events', []) or []
    rows = Result.query.filter_by(event_id=champ.get('id')).all()
    per_leg: list[int] = []
    total_users: set[str] = set()
    offset = 0
    for leg in legs:
        count = len(leg.get('stages', []) or [])
        done_in_leg: set[str] = set()
        for row in rows:
            if row.username not in member_usernames:
                continue
            try:
                stages = json.loads(row.stages_json or '[]')
            except (TypeError, ValueError):
                stages = []
            seg = (stages or [])[offset:offset + count]
            if any(s and int(s.get('time_ms', 0) or 0) > 0
                   and int(s.get('race_status', 0) or 0) == 0 for s in seg):
                done_in_leg.add(row.username)
        per_leg.append(len(done_in_leg))
        total_users |= done_in_leg
        offset += count
    return per_leg, len(total_users)


def _user_club_ids(user_id: int) -> list[str]:
    return [m.club_id for m in ClubMember.query.filter_by(user_id=user_id).all()]


def _is_club_member(club_id: str, user_id: int) -> bool:
    return (ClubMember.query
            .filter_by(club_id=club_id, user_id=user_id)
            .first() is not None)


def _soonest_event_ends(club_ids: set[str], now: datetime) -> dict[str, datetime]:
    """Per club, the end time of its soonest-expiring live/upcoming championship.

    Mirrors the /clubs page ordering so the in-game clubs screen matches the
    website (bug #15). Live seasons count by their current leg's window end,
    not the last leg's (effective_end)."""
    from .results_view import effective_end

    best: dict[str, datetime] = {}
    for e in get_all_events():
        cid = e.get('club_id')
        if not cid or cid not in club_ids:
            continue
        if not (event_is_active(e, now) or event_is_upcoming(e, now)):
            continue
        end = effective_end(e, now)
        if end is None:
            continue
        cur = best.get(cid)
        if cur is None or end < cur:
            best[cid] = end
    return best


# ── Web-session token management ─────────────────────────

def _local_next() -> str | None:
    """Safe same-origin ``next`` form field for post-action redirects
    (single leading slash, no scheme; SITE_URL subpath prefix restored)."""
    nxt = request.form.get('next') or ''
    if not nxt.startswith('/') or nxt.startswith('//') or '\\' in nxt or '://' in nxt:
        return None
    root = request.script_root.rstrip('/')
    if root and not nxt.startswith(root + '/'):
        nxt = root + nxt
    return nxt


@game_api_bp.route('/api/token/generate', methods=['POST'])
@login_required
def api_token_generate():
    for gt in g.user.tokens:
        if gt.revoked_at is None:
            gt.revoked_at = utcnow()
    gt = issue_game_token(g.user)
    session['new_game_token'] = gt.token
    return redirect(_local_next() or url_for('preview.account'))


@game_api_bp.route('/api/token/revoke', methods=['POST'])
@login_required
def api_token_revoke():
    from flask import flash
    for gt in g.user.tokens:
        if gt.revoked_at is None:
            gt.revoked_at = utcnow()
    db.session.commit()
    flash('Game token revoked.', 'info')
    return redirect(_local_next() or url_for('preview.account'))


# ── Game API (Bearer dr3_ token; legacy df_ tokens valid) ──

@game_api_bp.route('/api/game/token-test')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_token_test():
    return jsonify({'ok': True, 'username': g.game_user.username})


# ── In-game account (LO sign-in / registration) ──────────
#
# The LO DLL's RaceNet-style screens post straight here and store the
# returned Game token in legacy_overhaul.ini — no clipboard copy. The token
# is the same one the /account page shows, so token-test and every other
# call keep working unchanged. Game auth never checks email_verified, so a
# freshly registered account is drivable before its email is confirmed.

_GAME_USERNAME_RE = re.compile(r'^[A-Za-z0-9_]{3,32}$')
_GAME_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def _active_game_token(user: User) -> str:
    """The account page's token: the user's active (non-revoked) Game token;
    a fresh one is issued when none exists, so in-game sign-in always hands
    back a working key."""
    for gt in user.tokens:
        if gt.revoked_at is None:
            return gt.token
    return issue_game_token(user).token


def _game_verify_link(user: User) -> str:
    base = current_app.config['SITE_URL'].rstrip('/')
    return f"{base}/verify_email/{user.verify_token}"


@game_api_bp.route('/api/game/login', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
def api_game_login():
    """In-game sign-in. The identifier may be a username OR an email (the
    DLL's form field is named ``email``); it is routed by the '@'."""
    data = request.get_json(silent=True) or {}
    ident = str(data.get('email') or data.get('username') or '').strip()
    password = data.get('password')
    ip = request.remote_addr or '?'
    login_max = current_app.config['RATE_LIMIT_LOGIN_MAX']
    login_window = current_app.config['RATE_LIMIT_LOGIN_WINDOW_S']
    if not ident or not isinstance(password, str) or not password:
        return jsonify({'error': 'invalid_credentials'}), 401
    if not limiter.hit(f'login:ip:{ip}', login_max, login_window):
        return jsonify({'error': 'rate_limited'}), 429
    user = (User.query.filter(db.func.lower(User.email) == ident.lower()).first()
            if '@' in ident else
            User.query.filter(db.func.lower(User.username) == ident.lower()).first())
    if user is not None and not limiter.hit(
            f'login:user:{ident.lower()}', login_max, login_window):
        return jsonify({'error': 'rate_limited'}), 429
    if user is None or not check_password(password, user):
        return jsonify({'error': 'invalid_credentials'}), 401
    db.session.commit()  # persist any legacy password-hash upgrade
    return jsonify({
        'ok': True,
        'token': _active_game_token(user),
        'username': user.username,
    })


@game_api_bp.route('/api/game/register', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
def api_game_register():
    """In-game registration. Same account as the site's /register (same
    rules, verification email and auto-join) — plus an immediately-valid
    Game token so the PC is linked without visiting the website."""
    data = request.get_json(silent=True) or {}
    username = str(data.get('username') or '').strip()
    email = str(data.get('email') or '').strip().lower()
    password = data.get('password')
    ip = request.remote_addr or '?'
    if not limiter.hit(
            f'register:ip:{ip}',
            current_app.config['RATE_LIMIT_REGISTER_MAX'],
            current_app.config['RATE_LIMIT_REGISTER_WINDOW_S']):
        return jsonify({'error': 'rate_limited'}), 429
    if not _GAME_USERNAME_RE.match(username):
        return jsonify({
            'error': 'invalid_username',
            'message': 'Username must be 3-32 characters: letters, numbers, underscore.',
        }), 422
    if not _GAME_EMAIL_RE.match(email):
        return jsonify({'error': 'invalid_email',
                        'message': 'Enter a valid email address.'}), 422
    if not isinstance(password, str) or len(password) < 8:
        return jsonify({'error': 'weak_password',
                        'message': 'Password must be at least 8 characters.'}), 422
    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        return jsonify({'error': 'username_taken'}), 409
    try:
        user = create_user(username, email, password)
    except IntegrityError:
        db.session.rollback()
        # The unique-constraint race is almost always the email (the username
        # was pre-checked); re-check so the error name stays accurate.
        if User.query.filter(db.func.lower(User.username) == username.lower()).first():
            return jsonify({'error': 'username_taken'}), 409
        return jsonify({'error': 'email_taken'}), 409
    auto_join_club(user)
    send_email(
        user.email,
        'Verify your DR3 account',
        f"Hi {user.display_name},\n\n"
        f"Confirm your email to activate your account:\n\n{_game_verify_link(user)}\n",
    )
    return jsonify({
        'ok': True,
        'token': _active_game_token(user),
        'username': user.username,
    }), 201


@game_api_bp.route('/api/game/clubs')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_clubs():
    """The caller's clubs and their active events. Only clubs the user is a
    member of are returned, so private clubs never leak to the game client."""
    user = g.game_user
    my_club_ids = _user_club_ids(user.id)
    club_objs = [
        db.session.get(Club, cid)
        for cid in dict.fromkeys(my_club_ids)
    ]
    club_objs = [c for c in club_objs if c is not None]
    # Soonest-expiring live/upcoming championship first; clubs with none last,
    # newest-created first within each group (mirrors the /clubs page order).
    now = utcnow()
    soonest = _soonest_event_ends({c.id for c in club_objs}, now)

    def sort_key(c: Club):
        created = c.created_at.timestamp() if c.created_at else 0.0
        end = soonest.get(c.id)
        if end is None:
            return (1, 0.0, -created)
        return (0, end.timestamp(), -created)

    club_objs.sort(key=sort_key)
    clubs = [_club_dict(c, user.id) for c in club_objs]
    # Each event dict carries its NumEntrants counts (per leg + total) so the
    # /lo/ dispatcher can fill Challenge.NumEntrants without DB access.
    # A club serves its live championship; only when it has no live event do
    # its upcoming ones serve instead, so the game lists them as upcoming
    # challenges (visible from start − 1 day, enterable at start — see the
    # dispatcher's _window_for). Pre-start submissions are still rejected by
    # _submission_window_ok.
    all_events = get_all_events()
    my_club_ids = set(my_club_ids)
    live_club_ids = {e.get('club_id') for e in all_events
                     if event_is_active(e) and e.get('club_id') in my_club_ids}
    events = []
    for e in sort_events(all_events):
        cid = e.get('club_id')
        if cid not in my_club_ids:
            continue
        if not (event_is_active(e)
                or (cid not in live_club_ids and event_is_upcoming(e))):
            continue
        champ = normalize_championship(e)
        club = next((c for c in club_objs if c.id == e.get('club_id')), None)
        member_usernames = {m.user.username
                            for m in (club.members if club else [])
                            if m.user and m.user.username}
        per_leg, total = _entrants_for_championship(champ, member_usernames)
        champ['entrants_by_leg'] = per_leg
        champ['entrants_total'] = total
        events.append(champ)
    return jsonify({'ok': True, 'clubs': clubs, 'events': events})


@game_api_bp.route('/api/game/profile')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_profile():
    user = g.game_user
    return jsonify({
        'ok': True,
        'username': user.username,
        'display_name': user.display_name or user.username,
        'country': user.country or '',
        'soft_currency': user.soft_currency if user.soft_currency is not None else 500000,
        'hard_currency': user.hard_currency or 0,
        'garage_slots': user.garage_slots if user.garage_slots is not None else 8,
        # Per-vehicle-instance tuning/livery keyed by VehicleInstId (string)
        # -> {tuning_id, livery_id}; read back into RaceNetInventory so fitted
        # setup survives a restart.
        'garage': json.loads(user.garage_json or '{}'),
    })


@game_api_bp.route('/api/game/garage', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_garage_set():
    """Persist a tuning/livery selection. Only fields present are updated;
    transient in-event instance ids (<= 0) are acknowledged but not stored."""
    data = request.get_json(silent=True) or {}
    user = g.game_user

    inst = data.get('vehicle_inst_id')
    if inst is None:
        return _api_error('vehicle_inst_id is required')
    try:
        inst_int = int(inst)
    except (TypeError, ValueError):
        return _api_error('invalid vehicle_inst_id')

    if inst_int <= 0:
        return jsonify({'ok': True, 'stored': False})

    garage = json.loads(user.garage_json or '{}')
    entry = garage.setdefault(str(inst_int), {})
    if data.get('tuning_id') is not None:
        tuning_id = _as_int(data['tuning_id'])
        if tuning_id is None or not 0 <= tuning_id <= 1_000_000:
            return _api_error('invalid tuning_id')
        entry['tuning_id'] = tuning_id
    if data.get('livery_id') is not None:
        livery_id = _as_int(data['livery_id'])
        if livery_id is None or not 0 <= livery_id <= 65_000:
            return _api_error('invalid livery_id')
        entry['livery_id'] = livery_id
    user.garage_json = json.dumps(garage)
    db.session.commit()
    return jsonify({'ok': True, 'stored': True, 'garage': garage})


@game_api_bp.route('/api/game/stage-begin', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_stage_begin():
    """Store pre-stage setup data (tuning, tyres, livery) before a stage starts."""
    data = request.get_json(silent=True) or {}
    user = g.game_user
    event_id = str(data.get('event_id', '')).strip()

    if not event_id:
        return _api_error('event_id is required')
    try:
        validate_id(event_id)
    except ValueError:
        return _api_error('invalid event_id')

    event = get_event(event_id)
    if not event:
        return _api_error('event not found', 404)

    event_club_id = event.get('club_id')
    if event_club_id and not _is_club_member(event_club_id, user.id):
        return _api_error('not a member of this club', 403)

    if not _submission_window_ok(event):
        return _api_error('event is not active', 410)

    pos = _stage_position(
        event, data.get('event_index', 0), data.get('stage_index', 0))
    if pos is None:
        return _api_error('invalid stage position')

    fields, err = _validate_stage_fields(data)
    if err:
        return _api_error(err)

    _flag_physics_mismatch(event, user.username, pos, fields.get('physics'))

    r = upsert_result(event_id, user.username)
    in_progress = json.loads(r.in_progress_json or '{}')
    in_progress[str(pos)] = {
        'vehicle_id': fields.get('vehicle_id'),
        'livery_id': fields.get('livery_id'),
        'tyre_compound': fields.get('tyre_compound', 2),
        'tyres_remaining': fields.get('tyres_remaining', 3),
        'nationality_id': fields.get('nationality_id', 0),
        # Parsed from the tuning blob by the game server (float at offset 210);
        # None on older clients that don't send it.
        'spare_tyres': fields.get('spare_tyres'),
        # Physics model of the run (orig/rev/sim/epm) from the LO path prefix;
        # None on vanilla clients. Carried into the stage entry at complete.
        'physics': fields.get('physics'),
    }
    r.in_progress_json = json.dumps(in_progress)
    # The tuning blob lives in club_stage_states — it used to be duplicated
    # into both JSON columns, which grew unbounded over a long championship.
    upsert_stage_state(event_id, user.username, pos,
                       tuning_b64=fields.get('tuning_setup_b64', ''))
    db.session.commit()
    return jsonify({'ok': True})


# The snapshot's stage_time_seconds and PostTime's StageTime are the same game
# clock read as two different floats (one rounded to ms, one truncated), so the
# two channels' integer milliseconds can differ by a hair. Tolerance for
# "same run" matching across channels.
_BEST_TOL_MS = 1000

# One run's two channels file seconds apart — a TT's snapshot-only half waits
# out the client's 45 s flush — so the same-run follow-up window is generous;
# a second attempt at the same stage can't file within it (re-entry plus
# another full run takes minutes). Matches the retransmit-collapse window in
# api_game_stage_detail.
_SAME_RUN_WINDOW_S = 120


def _best_entry_apply(entry, *, tm, vclass=None, category=None,
                      livery_id=None, nationality_id=None,
                      using_wheel=None, using_assists=None,
                      ghost_b64=None, splits_json=None, penalties_ms=None,
                      run_id=None, splits_authoritative=False):
    """Apply this channel's payload to an existing best row. A strictly faster
    time replaces the stored payload (the ghost belongs to the best run); the
    same run arriving over its second channel (equal ms, or within
    _BEST_TOL_MS above the stored ms when the row was filed moments ago — the
    channels read the same game clock as round vs truncate) absorbs only the
    pieces the stored row lacks; a genuinely slower attempt never touches the
    record. Nationality is only ever written from a non-zero value — a channel
    that carried none must not wipe a flag the other stored. run_id is
    replaced when it differs so the pointer matches the stored payload."""
    if tm < (entry.stage_time_ms or 0):
        entry.stage_time_ms = tm
        if vclass:
            entry.vclass = str(vclass)[:8]
        if category:
            entry.category = int(category)
        if livery_id is not None:
            entry.livery_id = livery_id
        if nationality_id:
            entry.nationality_id = int(nationality_id)
        if using_wheel is not None:
            entry.using_wheel = using_wheel
        if using_assists is not None:
            entry.using_assists = using_assists
        # The ghost + splits describe the best run itself — take what THIS run
        # carried (NULL when it had none; the equal-ms follow-up from the other
        # channel can still fill them in).
        entry.ghost_data_b64 = ghost_b64 or None
        entry.splits_json = splits_json
        if penalties_ms is not None:
            entry.penalties_ms = int(penalties_ms)
        # The stored payload is now THIS run's — point the run pointer at it
        # when we know it (the equal-ms follow-up settles it otherwise).
        if run_id is not None:
            entry.run_id = run_id
        entry.submitted_at = utcnow()
    else:
        # Not strictly faster — the same run over its second channel, or a
        # slower attempt? Exact ms equality says same run; a hair above (up to
        # _BEST_TOL_MS) does too WHEN the stored row was filed moments ago:
        # the channels read the same game clock as round vs truncate, so the
        # snapshot's ms can sit a millisecond over the PostTime's, and one run's
        # two channels file seconds apart (a TT's snapshot-only half waits out
        # the client's 45 s flush). A genuinely different, slightly slower
        # attempt at the same stage can't file within _SAME_RUN_WINDOW_S of the
        # record being set — re-entry plus another full run takes minutes — so
        # without that wall-clock proximity a slower time never touches the
        # record. (Production 2026-11-26: a TT's PostTime filed comp=1 at
        # 157707, its snapshot follow-up carried 157708 — neither branch fired
        # and run_id stayed NULL.)
        stored_ms = entry.stage_time_ms or 0
        same_run = tm == stored_ms or (
            0 < tm - stored_ms <= _BEST_TOL_MS
            and entry.submitted_at is not None
            and (utcnow() - entry.submitted_at).total_seconds()
            <= _SAME_RUN_WINDOW_S)
        if same_run:
            # Same run, second channel: absorb only what the stored row lacks.
            # When splits_authoritative is set (decoded ghost), force-overwrite
            # the splits and penalties — the decoded values are the ground truth.
            changed = False
            if ghost_b64 and not entry.ghost_data_b64:
                entry.ghost_data_b64 = ghost_b64
                changed = True
            if splits_json is not None:
                if splits_authoritative or entry.splits_json is None:
                    entry.splits_json = splits_json
                    changed = True
            if penalties_ms is not None and (
                    splits_authoritative or entry.penalties_ms is None):
                entry.penalties_ms = int(penalties_ms)
                changed = True
            if category and not entry.category:
                entry.category = int(category)
                changed = True
            if nationality_id and not entry.nationality_id:
                entry.nationality_id = int(nationality_id)
                changed = True
            # The follow-up (stage-detail after the PostTime placeholder, or a
            # faster-run's snapshot after its PostTime) carries the run id —
            # replace whatever was stored so the pointer matches the payload.
            if run_id is not None and entry.run_id != run_id:
                entry.run_id = run_id
                changed = True
            if changed:
                entry.submitted_at = utcnow()


def _best_row_is_stub(entry: TimeTrialEntry) -> bool:
    """A stub row: filed from a degraded half flush, so every track-content
    field is the default (no compound, no vehicle class, unknown conditions,
    no category, no nationality, no ghost). Key fields (car, backfilled
    track, time) and the run pointer may be set — they are not content. A
    real record always carries at least one of these (a PostTime placeholder
    always carries its ghost), so a stub is never a real record wearing
    defaults."""
    return (not entry.tyre_compound
            and (entry.vclass or '0') == '0'
            and (entry.conditions or '0') == '0'
            and not entry.category
            and not entry.nationality_id
            and not entry.ghost_data_b64)


def _upsert_best(username, vehicle_id, track, conditions, time_ms, *,
                 category=None, vclass=None, livery_id=None,
                 nationality_id=None,
                 using_wheel=None, using_assists=None,
                 ghost_b64=None, splits=None, tyre_compound=None,
                 run_id=None, physics=None,
                 penalties_ms=None, splits_authoritative=False) -> None:
    """Update the driver's personal best (best_times) for car + track +
    conditions + tyre compound + physics model. Every run type posts here —
    club/official/TT PostTimes (with the run's ghost, no compound) and clean
    stage-detail finishes (splits + the compound from the StageEnded snapshot,
    no ghost). The physics model comes from the LO path prefix ('orig' for
    vanilla clients / missing values) and is part of the key: each model keeps
    its own record.

    The compound is only known once the snapshot arrives, so a run lands in two
    steps: its PostTime files a compound=0 placeholder row, and the stage-detail
    follow-up resolves it — adopting the placeholder when the times match (its
    ghost/splits are this run's) or merging them into the real row. Within a
     known compound: a missing row is created; a strictly faster time replaces
     it (the ghost belongs to the best run, so it is replaced too when carried);
     a submission at the stored ms — or up to _BEST_TOL_MS above it, filed within
     _SAME_RUN_WINDOW_S of the record being set (the channels read the same game
     clock as round vs truncate) — is the same run arriving over the second
      channel: it only fills in pieces the first one lacked (ghost / splits /
      category / nationality); a genuinely slower attempt never touches the
      record. Nationality is only ever written from a non-zero value — a
      channel that carried none must not wipe a flag the other stored. Missing
      key pieces skip entirely.
     run_id (the producing StageRun row) follows the same rules: set on new
     rows, replaced when this run becomes the best, absorbed on the equal-ms
     follow-up — so it always points at the run whose payload is stored.

     run_id identity: the client buffer can flush one run as two records (a
      full merged half and a degraded RPC-only half when the other half times
      out in between); the degraded half carries no snapshot track — the layout
      backfill keys it under the event leg's track id — so its key position
      differs and the group query below can never see the row the full half
      filed. Same run_id, different key position = a stub-shaped sibling. One
      run therefore holds at most ONE best row: the stub collapses into the
      richer row (which keeps its track key — boards and ghosts are keyed on
      it) instead of filing a second row. The guard is strict — at most one
      REAL row among the siblings — so the RX best-lap stamp, which may point
      several real rows of a group at one run_id, is never touched."""
    if not username or not vehicle_id or not track or not time_ms or time_ms <= 0:
        return
    tm = int(time_ms)
    compound = int(tyre_compound or 0)
    # Unknown/missing models file under 'orig' (vanilla clients send nothing —
    # every pre-LO run was original physics).
    if not (isinstance(physics, str) and physics in _PHYSICS_VALUES):
        physics = 'orig'
    key_track = str(track)[:8]
    key_conditions = str(conditions)[:8]
    splits_json = json.dumps(splits) if isinstance(splits, list) and splits else None
    # This record itself is stub-shaped (no track content at all) — the
    # degraded half. A full record always carries at least one content field.
    incoming_is_stub = (compound == 0
                        and str(vclass or '0')[:8] == '0'
                        and key_conditions == '0'
                        and not category
                        and not nationality_id
                        and not ghost_b64)
    if run_id is not None:
        # Siblings = rows already filed for THIS run under a different key
        # position. Same-position rows are the group query's job below.
        siblings = [r for r in db.session.query(TimeTrialEntry).filter_by(
            username=username, run_id=run_id).all()
            if (r.track, r.conditions) != (key_track, key_conditions)
            and r.vehicle_id == vehicle_id and r.physics == physics
            and abs((r.stage_time_ms or 0) - tm) <= _BEST_TOL_MS]
        if siblings:
            real = [r for r in siblings if not _best_row_is_stub(r)]
            stubs = [r for r in siblings if _best_row_is_stub(r)]
            if incoming_is_stub and len(real) == 1:
                # The degraded half arrives second: absorb the pieces the
                # keeper lacks (never its stored payload — the run_id is the
                # same-run signal here, not a time comparison) and drop any
                # earlier stub siblings. File nothing.
                keeper = real[0]
                if splits_json is not None and keeper.splits_json is None:
                    keeper.splits_json = splits_json
                if penalties_ms is not None and keeper.penalties_ms is None:
                    keeper.penalties_ms = int(penalties_ms)
                if keeper.livery_id is None and livery_id is not None:
                    keeper.livery_id = livery_id
                if keeper.using_wheel is None and using_wheel is not None:
                    keeper.using_wheel = using_wheel
                if keeper.using_assists is None and using_assists is not None:
                    keeper.using_assists = using_assists
                for s in stubs:
                    db.session.delete(s)
                return
            if not incoming_is_stub and not real:
                # The full record arrives second: drop the stub siblings —
                # the group query below files the real row under the
                # snapshot's own key.
                for s in stubs:
                    db.session.delete(s)
    rows = db.session.query(TimeTrialEntry).filter_by(
        vehicle_id=vehicle_id, track=key_track,
        conditions=key_conditions, username=username,
        physics=physics).all()

    vessel = None  # this run's unresolved compound=0 placeholder, if any
    if compound > 0:
        entry = next((r for r in rows if r.tyre_compound == compound), None)
        vessel = next((r for r in rows
                       if r.tyre_compound == 0 and r.stage_time_ms == tm), None)
        if vessel is None and entry is None:
            # The snapshot's ms can differ from the PostTime's by a millisecond,
            # so the exact match above misses. At most one placeholder exists per
            # 4-tuple (the unique key includes compound), so any zero row in this
            # group is this run's — adopt it instead of filing a second row that
            # would orphan it and later crash the boot backfill.
            vessel = next((r for r in rows if r.tyre_compound == 0), None)
        elif vessel is None:
            # A real row for this compound exists, so the blanket fallback above
            # is off — but this run's own placeholder may still be sitting here:
            # when its ms sits a hair off the snapshot's (round vs truncate of
            # the same game clock) the exact match misses it, and updating the
            # real row in place would orphan it until the next boot backfill
            # (production 2026-11-28: the board kept showing the faster orphan
            # with blank metadata). A placeholder within _BEST_TOL_MS of THIS
            # time, filed within _SAME_RUN_WINDOW_S of this flush, is this run's
            # — take it as vessel. (An older never-resolved placeholder — its
            # client died between PostTime and snapshot — is always outside that
            # window: re-entry plus another full run takes minutes; those keep
            # waiting for the boot backfill without risk of mixing payloads.)
            vessel = next((r for r in rows if r.tyre_compound == 0
                           and abs((r.stage_time_ms or 0) - tm) <= _BEST_TOL_MS
                           and r.submitted_at is not None
                           and (utcnow() - r.submitted_at).total_seconds()
                           <= _SAME_RUN_WINDOW_S), None)
        if vessel is not None:
            if entry is None:
                # First record of this run with a known compound — adopt the
                # placeholder as the real row; its ghost/splits are this run's.
                vessel.tyre_compound = compound
                entry = vessel
            else:
                # The placeholder holds this run's payload (the PostTime that
                # filed it) — merge it into the call vars so the branches below
                # store it, then drop the placeholder.
                if not ghost_b64 and vessel.ghost_data_b64:
                    ghost_b64 = vessel.ghost_data_b64
                if splits_json is None and vessel.splits_json:
                    splits_json = vessel.splits_json
                if not category and vessel.category:
                    category = vessel.category
                # The PostTime truncates the game clock where the snapshot
                # rounds it, so this run's placeholder can carry the strictly
                # faster ms — keep it as the stored time.
                if (vessel.stage_time_ms or 0) < tm:
                    tm = vessel.stage_time_ms
    else:
        # Unknown compound (a PostTime): land on this run's row when it exists
        # (channel inversion), else reuse the 4-tuple's placeholder — at most
        # one, since pre-compound rows were keyed without it — else create it.
        entry = next((r for r in rows if r.stage_time_ms == tm), None) \
            or next((r for r in rows if r.tyre_compound == 0), None)
        if entry is None and rows:
            # Channel inversion + rounding: the stage-detail half often files
            # this run FIRST, and its ms can differ from the PostTime's by a
            # millisecond (round vs truncate of the same game clock), so the
            # exact match above misses and this would file a second row that
            # orphans the first. Fall back to the nearest row in the group — a
            # genuinely different run is never within _BEST_TOL_MS on the same
            # car + track + conditions (re-entry alone takes over a minute).
            entry = min(rows, key=lambda r: abs((r.stage_time_ms or 0) - tm))
            if abs((entry.stage_time_ms or 0) - tm) > _BEST_TOL_MS:
                entry = None

    if entry is None:
        def _make() -> TimeTrialEntry:
            return TimeTrialEntry(
                vclass=str(vclass or '0')[:8], track=str(track)[:8],
                conditions=str(conditions)[:8], category=int(category or 0),
                username=username, stage_time_ms=tm, vehicle_id=vehicle_id,
                livery_id=livery_id, nationality_id=int(nationality_id or 0),
                tyre_compound=compound, physics=physics,
                using_wheel=using_wheel, using_assists=using_assists,
                ghost_data_b64=ghost_b64 or None, splits_json=splits_json,
                penalties_ms=int(penalties_ms) if penalties_ms is not None
                else None, run_id=run_id)

        db.session.add(_make())
        try:
            db.session.flush()
        except IntegrityError:
            # A sibling channel on another worker committed this run's key row
            # after our read pinned its snapshot (that read predates the
            # handler's GET_LOCK wait, so the lock cannot help it): the unique
            # key rejected our insert. Roll back to a fresh snapshot, re-read
            # the winner row and absorb this channel's pieces into it — the
            # two channels still merge instead of the POST 500ing (which
            # surfaces in-game as a PostTime error).
            db.session.rollback()
            winner = db.session.query(TimeTrialEntry).filter_by(
                vehicle_id=vehicle_id, track=str(track)[:8],
                conditions=str(conditions)[:8], username=username,
                tyre_compound=compound, physics=physics).first()
            if winner is None:
                # The winner vanished in the meantime (boot backfill) — re-file.
                db.session.add(_make())
            else:
                _best_entry_apply(
                    winner, tm=tm, vclass=vclass, category=category,
                    livery_id=livery_id, nationality_id=nationality_id,
                    using_wheel=using_wheel, using_assists=using_assists,
                    ghost_b64=ghost_b64, splits_json=splits_json,
                    penalties_ms=penalties_ms, run_id=run_id,
                    splits_authoritative=splits_authoritative)
            db.session.flush()
        return

    _best_entry_apply(
        entry, tm=tm, vclass=vclass, category=category, livery_id=livery_id,
        nationality_id=nationality_id, using_wheel=using_wheel,
        using_assists=using_assists, ghost_b64=ghost_b64,
        splits_json=splits_json, penalties_ms=penalties_ms,
        run_id=run_id, splits_authoritative=splits_authoritative)
    if vessel is not None and vessel is not entry:
        db.session.delete(vessel)


# Rallycross best rows are single-lap PostTime records — no stage-run row ever
# exists for an individual lap, and the stage-detail follow-up carries the
# STAGE TOTAL (slower than the best lap), so _upsert_best never links them at
# all: only this stamp can point a row at its run. Tolerance for matching a
# stored lap against one of the finishing run's per-lap times: the PostTime
# reads the game clock while the splits come from UDP telemetry, so the two
# drift apart by hundreds of ms (production 2026-11-28: 59540 vs 59115 = 425 ms
# on a ~59 s lap; the old 250 ms tolerance missed it and left the row without
# its source link / spares / damage). Only rows created within _RX_STAMP_WINDOW_S
# of this flush are eligible — the best-lap PostTime lands DURING the run (max
# 12 laps ≈ 12 min), so the wider tolerance can't reach back and mis-attribute
# an older unattributed row to this run. Runs without splits (legacy clients)
# get a tighter proximity window instead: their best-lap PostTime still lands
# just before the flush.
_RX_LAP_MATCH_MS = 1000
_RX_STAMP_WINDOW_S = 900
_RX_NO_SPLITS_PROX_S = 300


def _stamp_rx_run_id(username: str, vehicle_id: int, track_model_id: int,
                     conditions: str, laps_s: list | None, run_id: int,
                     tyre_compound: int = 0) -> None:
    """Point every still-unattributed best row in the group at the run that
    drove its stored lap time (within _RX_LAP_MATCH_MS). laps_s are per-lap
    times in seconds (the splits_json convention); rows store ms. Rows already
    pointing at a run are left alone — their payload may belong to an older
    run whose lap merely landed within tolerance of this one."""
    now = utcnow()
    window = _RX_NO_SPLITS_PROX_S if not laps_s else _RX_STAMP_WINDOW_S
    for row in db.session.query(TimeTrialEntry).filter(
            TimeTrialEntry.username == username,
            TimeTrialEntry.vehicle_id == vehicle_id,
            TimeTrialEntry.track == str(track_model_id)[:8],
            TimeTrialEntry.conditions == str(conditions)[:8],
            TimeTrialEntry.run_id.is_(None),
            TimeTrialEntry.submitted_at >= now - timedelta(seconds=window)).all():
        # The row's compound is the run's (the placeholder adoption in this
        # same flush resolves it); an unresolved comp=0 row may belong to any.
        if row.tyre_compound not in (0, int(tyre_compound or 0)):
            continue
        if laps_s and not any(
                abs((row.stage_time_ms or 0) - lap * 1000) <= _RX_LAP_MATCH_MS
                for lap in laps_s):
            continue
        row.run_id = run_id


@game_api_bp.route('/api/game/stage-complete', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_stage_complete():
    """Accept a completed stage submission. Partial submissions (e.g. the
    leaderboard pre-persist that only knows time_ms) never clobber stored
    fields — missing keys preserve prior values."""
    data = request.get_json(silent=True) or {}
    user = g.game_user
    event_id = str(data.get('event_id', '')).strip()

    if not event_id:
        return _api_error('event_id is required')
    try:
        validate_id(event_id)
    except ValueError:
        return _api_error('invalid event_id')

    event = get_event(event_id)
    if not event:
        return _api_error('event not found', 404)

    event_club_id = event.get('club_id')
    if event_club_id and not _is_club_member(event_club_id, user.id):
        return _api_error('not a member of this club', 403)

    if not _submission_window_ok(event):
        return _api_error('event is not active', 410)

    pos = _stage_position(
        event, data.get('event_index', 0), data.get('stage_index', 0))
    if pos is None:
        return _api_error('invalid stage position')
    time_ms = _as_int(data.get('time_ms', 0))
    if time_ms is None or not 0 <= time_ms <= _STAGE_TIME_CAP_MS:
        return _api_error('invalid time_ms')

    fields, err = _validate_stage_fields(data)
    if err:
        return _api_error(err)
    vehicle_id = fields.get('vehicle_id')
    mark_dnf = bool(data.get('mark_dnf'))

    r = upsert_result(event_id, user.username)
    stages = json.loads(r.stages_json or '[]')
    in_progress_all = json.loads(r.in_progress_json or '{}')
    in_progress_entry = in_progress_all.get(str(pos), {}) or {}

    while len(stages) <= pos:
        stages.append({'time_ms': 0, 'penalties_ms': 0, 'submitted_at': None})
    prev_stage_entry = stages[pos] or {}

    # DNF/retire fallback guard (see _dnf_fallback_target): LO < 0.7.47 keys
    # these on the leg's close-out stage, not the wrecked one — relocate or
    # reject before any merge can touch the wrong slot. Markers are excluded:
    # they are DR3's own dispatcher POSTs and always correctly keyed.
    target_pos = pos
    if not mark_dnf:
        rs_sent = fields.get('race_status')
        if rs_sent is not None and rs_sent != 0 \
                and 'percent_of_stage_completed' in fields:
            guard_target = _dnf_fallback_target(event, stages, pos)
            if guard_target is None:
                return _api_error('dnf fallback stage mismatch', 422)
            target_pos = guard_target
            while len(stages) <= target_pos:
                stages.append(
                    {'time_ms': 0, 'penalties_ms': 0, 'submitted_at': None})
            prev_stage_entry = stages[target_pos] or {}
            in_progress_entry = \
                in_progress_all.get(str(target_pos), {}) or {}

    # Heavy per-stage payloads — stored in club_stage_states, never inside the
    # result row's JSON (kept out of every merge so legacy residue can't leak
    # back in either).
    _heavy_keys = {'tuning_setup_b64', 'comp_damage', 'vehicle_mud'}

    if mark_dnf:
        # DNF close-out marker (backlog 32): the game pre-persisted a stage's
        # time limit via its post-wreck leaderboard query, so keep stored times
        # and only flag entries as non-finishes. Never burns an attempt — a
        # mid-leg DNF must not lock out the rest of the leg. dnf_stages (step 3)
        # lists every skipped stage — from the wreck up to the next service
        # area, which in Multi-Location mode can span later legs (each such
        # entry carries its own event_index; absent = this marker's leg) — with
        # its max time: each gets flagged, and any without a stored pre-
        # persisted value is given the limit, so the count-based progress
        # resumes right after the last flagged stage.
        rs = fields.get('race_status') or 4
        dnf_list = data.get('dnf_stages')
        targets: list[tuple[int, int]] = []
        saw_target = False
        if isinstance(dnf_list, list):
            for item in dnf_list:
                if not isinstance(item, dict):
                    continue
                saw_target = True
                ei = item.get('event_index')
                p = _stage_position(
                    event,
                    ei if ei is not None else data.get('event_index', 0),
                    item.get('stage_index'))
                t = _as_int(item.get('time_ms')) or 0
                if p is not None:
                    targets.append((p, max(0, t)))
        if saw_target and not targets:
            return _api_error('invalid dnf_stages')
        if not targets:
            # Legacy single-marker shape (older clients / unresolved plan):
            # flag the close-out stage and, when given, the wrecked one. The
            # wrecked stage leads — it is the only entry that was actually
            # driven (see the submitted_at rule below).
            targets.append((pos, 0))
            dnf_local = data.get('dnf_stage_index')
            if dnf_local is not None:
                dnf_pos = _stage_position(
                    event, data.get('event_index', 0), dnf_local)
                if dnf_pos is not None and 0 <= dnf_pos < pos:
                    targets.insert(0, (dnf_pos, 0))
        vid = None
        # A service-area retirement happens BEFORE any stage-begin capture, so
        # the entries may have no vehicle data at all — the close-out payload
        # itself carries the car the player was driving; merge it into every
        # flagged entry that lacks one (leaderboards + next-leg carry-over).
        sent_vid = fields.get('vehicle_id')
        sent_liv = fields.get('livery_id')
        sent_nat = fields.get('nationality_id')
        for idx, (p, t) in enumerate(targets):
            while len(stages) <= p:
                stages.append(
                    {'time_ms': 0, 'penalties_ms': 0, 'submitted_at': None})
            entry = {
                **stages[p],
                **{k: v for k, v in
                   in_progress_all.get(str(p), {}).items() if v is not None},
            }
            if not entry.get('vehicle_id') and sent_vid:
                entry['vehicle_id'] = sent_vid
            if not entry.get('livery_id') and sent_liv:
                entry['livery_id'] = sent_liv
            if not entry.get('nationality_id') and sent_nat:
                entry['nationality_id'] = sent_nat
            entry['race_status'] = rs
            # The home page's "days without a terminal damage" card only counts
            # entries that have a submitted_at — stamp the close-out moment on
            # the wrecked stage (the plan's first entry; a real pre-persisted
            # timestamp is never overwritten) but NOT on the skipped fill-in
            # stages: they were never driven and must not surface in recent
            # times.
            if idx == 0 and not entry.get('submitted_at'):
                entry['submitted_at'] = utcnow().isoformat()
            if t > 0 and not (entry.get('time_ms', 0) or 0):
                entry['time_ms'] = t
            entry.setdefault('time_ms', 0)
            entry['penalties_ms'] = entry.get('penalties_ms') or 0
            for k in _heavy_keys:
                entry.pop(k, None)
            stages[p] = entry
            if not vid:
                vid = entry.get('vehicle_id') or sent_vid
    else:
        # Merge oldest→newest so newer wins: prior submission, then stage-begin
        # capture, then this submission's explicitly-sent fields. Heavy keys
        # are excluded — they live in club_stage_states (re-attached on read).
        stage_entry = {
            **{k: v for k, v in prev_stage_entry.items() if k not in _heavy_keys},
            **{k: v for k, v in in_progress_entry.items()
               if v is not None and k not in _heavy_keys},
            **{k: v for k, v in fields.items() if k not in _heavy_keys},
        }
        stage_entry['time_ms'] = time_ms
        stage_entry['submitted_at'] = utcnow().isoformat()
        stage_entry['penalties_ms'] = stage_entry.get('penalties_ms') or 0
        stage_entry.setdefault('race_status', 0)
        # Ghost cache consultation (G9): the PostTime handler may have decoded
        # this run's ghost in another worker. The stage-complete carries net
        # time (T - P_t); reconstruct the total and match against the cached
        # ghost total within tolerance. On hit, adopt ghost splits + penalty
        # and rebase the net so the displayed total (net + penalty) is unchanged.
        # DNF/retire shapes are excluded — a partial total can coincidentally
        # match a clean ghost of the same stage from an earlier attempt.
        if time_ms > 0 and (stage_entry.get('race_status') or 0) == 0:
            stored_penalty = stage_entry.get('penalties_ms', 0) or 0
            reconstructed_total = time_ms + stored_penalty
            track_model_id = None
            for rally in championship_view(event):
                if rally['offset'] <= pos < rally['offset'] + rally['count']:
                    st = rally['stages'][pos - rally['offset']]
                    track_model_id = st.get('track_id')
                    break
            ghost_row = None
            if track_model_id is not None:
                ghost_row = _ghost_cache_lookup(
                    user.username, int(track_model_id), reconstructed_total)
            if ghost_row is not None:
                P_g = ghost_row.penalties_ms or 0
                stage_entry['splits'] = json.loads(ghost_row.splits_json)
                stage_entry['penalties_ms'] = P_g
                stage_entry['time_ms'] = time_ms + stored_penalty - P_g
        vid = vehicle_id if vehicle_id is not None else stage_entry.get('vehicle_id')
        stages[target_pos] = stage_entry
        # Set-only-provided: a partial submission keeps the stored values.
        if fields.get('comp_damage') is not None:
            upsert_stage_state(event_id, user.username, target_pos,
                               comp_damage=fields['comp_damage'])
        if fields.get('vehicle_mud') is not None:
            upsert_stage_state(event_id, user.username, target_pos,
                               vehicle_mud=fields['vehicle_mud'])
        if fields.get('tuning_setup_b64') is not None:
            upsert_stage_state(event_id, user.username, target_pos,
                               tuning_b64=fields['tuning_setup_b64'])
        # Partial-splits hand-off (LO 0.7.47+ DNF fallback): the POST may carry
        # the wrecked stage's completed-segment splits (validated above). The
        # /lo/ merge flush is an independent channel — when its row already
        # landed (flush first), copy the splits onto it so the run shows them;
        # when it hasn't, the stage-detail handler backfills from this entry.
        # Only DNF shapes reach here with splits — clean finishes adopt their
        # splits from the ghost cache instead.
        if (stage_entry.get('race_status') or 0) != 0:
            sent_splits = stage_entry.get('splits')
            if isinstance(sent_splits, list) and sent_splits:
                # Match the run's row by its flat ordinal. The POST's own
                # (event_index, stage_index) is an extra anchor only when the
                # keying was accepted as-is — a re-keyed fallback claims the
                # close-out stage, not the wrecked one.
                _match = [StageRun.flat_stage_index == target_pos]
                if target_pos == pos:
                    _match.append(db.and_(
                        StageRun.event_index == (data.get('event_index') or 0),
                        StageRun.stage_index == (data.get('stage_index') or 0)))
                _dnf_row = db.session.query(StageRun).filter(
                    StageRun.username == user.username,
                    StageRun.event_id == event_id,
                    StageRun.splits_json.is_(None),
                    StageRun.received_at >= utcnow() - timedelta(seconds=120),
                    db.or_(*_match),
                ).order_by(StageRun.received_at.desc()).first()
                if _dnf_row is not None:
                    _dnf_row.splits_json = json.dumps(sent_splits)

    # The game enforces the event's class requirement client-side (Type=1
    # challenge requirement, same mapping the dispatcher serves); a submission
    # claiming another class can only come from a tampered local server.
    # Compare by VehicleClassId — the event carries the builder label, the
    # vehicle its enum id; an unresolvable label skips the check. Season
    # championships serve the ACTIVE leg's class (each rally may differ), so
    # validate against the driven leg, not the top-level first-leg value.
    car_class = _submission_leg_class(event, pos, data.get('event_index', 0))
    if car_class and vid is not None:
        want_id = vehicle_class_id_for_label(car_class)
        try:
            _meta = VEHICLES.get(int(vid))
        except (TypeError, ValueError):
            _meta = None
        have_id = int(_meta['class']) if _meta else None
        if want_id is not None and have_id is not None and want_id != have_id:
            return _api_error('vehicle class does not match the event', 403)

    # The consumed stage-begin captures are merged — drop them so
    # in_progress_json holds only the currently-running stage (it used to
    # accumulate a second copy of every tuning blob, forever).
    if mark_dnf:
        for p, _t in targets:
            in_progress_all.pop(str(p), None)
    else:
        # Pop the slot the payload actually landed on (a re-keyed fallback
        # consumed its wrecked stage's capture, not the close-out stage's).
        in_progress_all.pop(str(target_pos), None)
    r.in_progress_json = json.dumps(in_progress_all)

    # A DNF/retired finish burns an attempt; race_status==0 is a clean finish.
    # Markers don't count — see the mark_dnf branch above — and a rejected
    # fallback never reaches here, so each wreck burns exactly once: via its
    # (re-keyed) fallback.
    if not mark_dnf and stage_entry['race_status'] != 0:
        r.attempts_used = (r.attempts_used or 0) + 1

    r.total_time_ms = sum(
        (s.get('time_ms') or 0) + (s.get('penalties_ms') or 0)
        for s in stages
        if (s.get('time_ms') or 0) > 0
    )
    # The Result-level vehicle (leaderboards read this column, not the stage
    # entries): a pre-persisted row has no submitted vehicle of its own, so
    # fall back to whatever the stage entry carries from the stage-begin.
    if vid:
        r.vehicle_id = vid
        r.car = car_label({'vehicle_id': vid})
    r.stages_json = json.dumps(stages)
    db.session.commit()

    entries = entries_for_event(event_id)
    entries.sort(key=overall_rank_key(event))
    position = next(
        (i + 1 for i, e in enumerate(entries) if e['username'] == user.username), 0
    )
    return jsonify({'ok': True, 'position': position, 'total_entries': len(entries)})


@game_api_bp.route('/api/game/stats-record', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_stats_record():
    """Retired (#56): lifetime counters and per-track bests are now computed
    from the append-only stage_runs table, which the client feeds for EVERY run
    (club + proxied official/TT) via /api/game/stage-detail. The route stays as
    a no-op so older clients' fire-and-forget POSTs don't 404 during the update
    window."""
    return jsonify({'ok': True})


def _ct_minus_one_source(username: str, track_model_id: int | None,
                         time_ms: int) -> str:
    """Label for a challenge_type=-1 run. The game's -1 covers both official
    time trials (PostTime Category 2) and offline vs-AI events (Category 1),
    and a StageEnded snapshot carries no category of its own — so resolve it
    from the driver's best_times row filed by this run's PostTime: same user +
    track, time within _BEST_TOL_MS, and filed within _SAME_RUN_WINDOW_S (the
    snapshot flush trails the PostTime by seconds; a best row older than that
    is a previous run, not this one). No match means the run never posted a
    PostTime — a DNF/retire in a TT or offline event (no complete ghost, so no
    PostTime), or a late/dropped PostTime copy — and files 'unknown'
    (unlabeled): since LO 0.7.41 lobby StageEnded goes to /lobby/ only and is
    labeled by the route stamp, a ct=-1 snapshot on /mirror//mod/ without a
    PostTime is never a lobby run. A late PostTime copy upgrades the row via
    the time-trial-submit retro-patch."""
    if track_model_id is None or time_ms <= 0:
        return 'unknown'
    window_start = utcnow() - timedelta(seconds=_SAME_RUN_WINDOW_S)
    row = db.session.query(TimeTrialEntry.category).filter(
        TimeTrialEntry.username == username,
        TimeTrialEntry.track == str(track_model_id)[:8],
        TimeTrialEntry.stage_time_ms >= time_ms - _BEST_TOL_MS,
        TimeTrialEntry.stage_time_ms <= time_ms + _BEST_TOL_MS,
        TimeTrialEntry.submitted_at >= window_start,
    ).order_by(TimeTrialEntry.submitted_at.desc()).first()
    if row is None:
        return 'unknown'
    return {2: 'timetrial', 1: 'event'}.get(row[0], 'unknown')


# LO 0.7.47+ sends X-LO-Game-Mode on every /lo/ /mod/ and /mirror/ request;
# lo_api stamps it onto the snapshot half as game_mode. It names the game mode
# directly, so a canonical value wins over the ct/PostTime heuristics below.
# The non-canonical values ('esports', 'other_<n>', 'none') exist so an
# unexpected case shows up in the record instead of being guessed — they are
# stored as-is and render unlabeled.
_GAME_MODE_SOURCE = {
    'time_trial': 'timetrial',
    'event': 'event',
    'challenge': 'official',
    'lobby': 'lobby',
    'club': 'club',
}

# Columns that name the stage slot a row was recorded for — they belong to the
# row's own identity and are never adopted from another record when merging.
_RUN_IDENTITY_FIELDS = ('stage_index', 'flat_stage_index')


def _merge_run_fields(target, fields, skip=()):
    """Order-independent per-field merge into an existing stage_runs row: fill
    what the stored row lacks without wiping what it has.  A zero/False from
    one half means "this half never carried the value" (the client drops
    missing pieces), so it must not overwrite real data the other half stored
    — and vice versa.  Strings (splits, damage, input library) are adopted
    only when absent; a retransmit of identical data is a no-op."""
    for key, value in fields.items():
        if key in skip:
            continue
        cur = getattr(target, key, None)
        if cur is None:
            setattr(target, key, value)
        elif key == 'source_type' and cur == 'unknown' \
                and value not in (None, 'unknown'):
            # The RPC-only half stores source_type='unknown'; let the
            # datamining half's real type upgrade it.
            setattr(target, key, value)
        elif isinstance(cur, (int, float)) and not cur and value:
            # int/float covers bools too (0/1): keep the non-zero side.
            setattr(target, key, value)


@contextmanager
def _run_record_lock(user_id: int, challenge_id: int | None, event_index: int,
                     track_model_id: int | None = None,
                     vehicle_id: int | None = None):
    """Serialize one run's stage-detail recording across gunicorn workers.

    The client's pairing buffer is per worker, so a DNF burst's sibling records
    (one per remaining stage) flush from different client buffers within ~1 s
    of each other and can reach the handler concurrently on different web
    workers. Under MySQL REPEATABLE READ two handlers can both snapshot an
    empty stage_runs state for the run and both insert — leaving a stray
    sibling row that the DNF collapse was meant to prevent (observed live:
    GS540, Dec 28 + Dec 29). A short per-run named lock makes lookup + insert
    + commit atomic; if the lock is unavailable or times out we proceed
    unlocked (no worse than before). The key scopes to the run: challenge +
    event leg — TT runs all share challenge_id=0, so car + track disambiguate
    back-to-back TTs on different boards."""
    if challenge_id is None:
        yield
        return
    key = f"dr3_sd_{user_id}_{challenge_id}_{event_index}"
    if challenge_id == 0:
        key += f"_{track_model_id}_{vehicle_id}"
    conn = None
    try:
        conn = db.session.connection()
        conn.execute(text("SELECT GET_LOCK(:k, 10)"), {"k": key}).scalar()
    except Exception:
        conn = None
    try:
        yield
    finally:
        if conn is not None:
            try:
                conn.execute(text("RELEASE_LOCK(:k)"), {"k": key}).scalar()
            except Exception:
                pass  # connection already gone — MySQL releases on close


@game_api_bp.route('/api/game/stage-detail', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_stage_detail():
    """Record a merged per-stage run detail posted by the client (the StageEnded
    telemetry snapshot paired with the StageComplete RPC — see
    dr2server/stage_detail.py).

    Append-only: every run lands as its own stage_runs row, so profile stats are
    plain aggregations. Half-merged records (only one of the two sources ever
    arrived) store whatever they carry — every column but username is optional.
    A retransmitted StageComplete for a stage slot recorded within the last 2
    minutes collapses into that row instead of adding a duplicate; the two
    halves of one run can also arrive in either order (a wrecked stage's detail
    half follows its close-out ~15 s later), so repeats merge per field —
    filling what the stored row lacks without wiping what it has.

    DNF close-out bursts: a terminal wreck fires one StageEnded snapshot per
    REMAINING stage of the event (same cumulative time, distinct stage_index),
    each flushed as its own record. Only the lowest index is the stage actually
    driven, so siblings collapse into that row — it absorbs their data (the
    RPC half merged into the last index) and they are deleted; a sibling whose
    wrecked-stage row already exists folds into it instead.
    """
    data = request.get_json(silent=True) or {}
    user = g.game_user

    def _int(key: str):
        try:
            v = data.get(key)
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def _float(key: str) -> float:
        try:
            v = data.get(key)
            return float(v) if v is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    def _bool(key: str) -> bool:
        return bool(data.get(key))

    # Time: prefer the RPC's exact milliseconds; fall back to the snapshot's
    # seconds.
    time_ms = _int('stage_time_ms') or 0
    if not time_ms:
        time_ms = int(round(_float('stage_time_seconds') * 1000))

    # Distance: the RPC's per-stage integer is exact (MetersDriven is cumulative
    # across stages, so it is never a source); fall back to the camera-metres
    # sum. DNF close-outs carry their genuine partial values — an RPC-only half
    # (no snapshot) simply has none and stays None naturally.
    end_status = _int('player_end_status') or 0
    race_status = _int('race_status')
    player_finished = _bool('player_finished')
    # Lapped rallycross finishes report player_end_status 10/48/77 while still
    # finished; every real DNF carries player_finished=0, so the end-status code
    # only counts when the game says the driver did not finish.
    is_dnf = ((end_status != 0 and not player_finished)
              or (race_status is not None and race_status != 0)
              or bool(data.get('recov_to_service')))
    distance_m = _int('distance_driven') or 0
    if not distance_m:
        distance_m = int(round(sum(
            _float(k) for k in (
                'metres_cam_bonnet', 'metres_cam_bumper', 'metres_cam_chase_close',
                'metres_cam_chase_far', 'metres_cam_dash', 'metres_cam_head',
            ))))
    if distance_m == 0:
        # No channel reported a value (a half that never carried any) — unknown.
        distance_m = None

    # Source type from the snapshot's challenge_type: ct=1 is an official
    # RaceNet challenge, ct=2 a club event. ct=-1 covers both time trials and
    # offline vs-AI events (LO copies both to /mirror/) — the category that
    # distinguishes them only arrives in the run's PostTime, so it is resolved
    # from best_times there (no match = unlabeled; a late PostTime copy
    # upgrades the row retroactively). A half-merged record without the
    # snapshot lacks the type, but a present event_id is decisive — only club
    # runs carry one. /lo/ runs arrive stamped with their route; 'lobby'
    # results are custom-lobby races (their snapshots always carry
    # challenge_type=-1) and the route labels them instead. From LO 0.7.47 on
    # the DLL's X-LO-Game-Mode header (stamped onto the snapshot as game_mode)
    # names the mode directly and wins over all of the above; non-canonical
    # values are stored as-is so an unexpected case shows up instead of being
    # guessed (they render unlabeled).
    _ct = _int('challenge_type')
    source_type = {1: 'official', 2: 'club'}.get(_ct, 'unknown')
    if _ct == -1:
        source_type = _ct_minus_one_source(
            user.username, _int('track_model_id'), time_ms)
    if source_type == 'unknown' and data.get('event_id'):
        source_type = 'club'
    if str(data.get('source_route') or '') == 'lobby':
        source_type = 'lobby'
    _game_mode = str(data.get('game_mode') or '').strip().lower()
    if _game_mode:
        source_type = _GAME_MODE_SOURCE.get(_game_mode, _game_mode)

    fields = {
        'source_type': source_type,
        'event_id': str(data['event_id'])[:64] if data.get('event_id') else None,
        'challenge_id': _int('challenge_id'),
        'event_index': _int('event_index') or 0,
        'stage_index': _int('stage_index') or 0,
        'track_id': _int('track_id'),
        'track_model_id': _int('track_model_id'),
        'location_id': _int('location_id'),
        'vehicle_id': _int('vehicle_id'),
        'vehicle_class_id': _int('vehicle_class_id'),
        'time_ms': time_ms,
        'player_finished': _bool('player_finished'),
        'player_end_status': end_status,
        'race_position': _int('race_position') or 0,
        'distance_m': distance_m,
        'using_wheel': _bool('using_wheel'),
        'using_assists': _bool('using_assists'),
        'hardcore_damage': _bool('is_hardcore_damage_enabled'),
        'assists_enabled': _bool('is_any_assists_enabled'),
        'input_library': str(data['library_id'])[:64] if data.get('library_id') else None,
        'input_device': str(data['device_hardware_id'])[:128] if data.get('device_hardware_id') else None,
        'input_name': str(data['driver_name'])[:128] if data.get('driver_name') else None,
        'tyre_compound': _int('tyre_compound_id') or 0,
        'tyre_wear': _float('tyre_wear_state'),
        'surface_degradation_enabled': _bool('surface_degradation_enabled'),
        'surface_degradation_level': _float('surface_degradation_level'),
        'weather_preset_id': _int('weather_preset_id') or 0,
        'conditions_id': _int('stage_conditions_id'),
        'vr_enabled': _bool('vr_enabled'),
        'cam_bonnet_m': _float('metres_cam_bonnet'),
        'cam_bumper_m': _float('metres_cam_bumper'),
        'cam_chase_close_m': _float('metres_cam_chase_close'),
        'cam_chase_far_m': _float('metres_cam_chase_far'),
        'cam_dash_m': _float('metres_cam_dash'),
        'cam_head_m': _float('metres_cam_head'),
        'g_days_played': _int('g_separate_days_played_count') or 0,
        'g_seconds_played': _int('g_total_seconds_played') or 0,
        'g_session_count': _int('g_session_count') or 0,
        'splits_json': (json.dumps(data['splits'])
                        if isinstance(data.get('splits'), list) and data['splits']
                        else None),
        # End-of-stage component damage snapshot (official + club runs; TTs
        # send no StageComplete RPC, so their rows stay NULL).
        'comp_damage_json': (json.dumps(data['comp_damage'])
                             if isinstance(data.get('comp_damage'), dict)
                             else None),
        'flat_stage_index': _int('flat_stage_index'),
        # Penalties the client's telemetry detected for official/TT runs (NULL
        # when never detected — club rows keep reading club_results entries).
        'penalties_ms': _int('penalties_ms'),
    }

    # The EgoNet snapshot's player_finished can be 0 for a stage the player
    # actually completed (observed 2026-12-29: seven live club rows, repaired
    # via tools/scan_player_finished_club_runs.sh) — the RPC half's
    # race_status is the authoritative finish signal (0 = clean finish), so
    # whenever it is present and says finished it wins over the snapshot. A
    # finished stage must never count as unfinished in the completed-stage
    # aggregates. DNF shapes (race_status 4/5/6) and snapshot-only records
    # (no RPC half, e.g. TTs) are untouched.
    if race_status == 0 and time_ms > 0:
        fields['player_finished'] = True

    # DNF close-out snapshots can drop the event id and/or the track (the game
    # no longer knows the wrecked stage's model) — resolve both from the
    # championship layout so the row lands complete instead of trackless: the
    # challenge id is a deterministic function of the event id, and the flat
    # position's track is fixed by the event's leg layout.
    if fields['challenge_id'] is not None and \
            (fields['event_id'] is None or fields['track_model_id'] is None):
        if fields['event_id'] is None and \
                source_type in ('unknown', 'club'):
            _resolved_evt = _club_event_from_challenge(
                fields['challenge_id'])
            if _resolved_evt:
                fields['event_id'] = _resolved_evt
                fields['source_type'] = 'club'
        if fields['event_id']:
            _ev = get_event(fields['event_id'])
            if _ev is not None:
                _pos = _stage_position(
                    _ev, fields['event_index'], fields['stage_index'])
                if _pos is None:
                    _fpi = _as_int(fields['flat_stage_index'])
                    _total = sum(champ_stage_layout(_ev)) or 0
                    _pos = (_fpi
                            if _fpi is not None and 0 <= _fpi < _total
                            else None)
                if _pos is not None and fields['flat_stage_index'] is None:
                    fields['flat_stage_index'] = _pos
                if _pos is not None and fields['track_model_id'] is None:
                    fields['track_model_id'] = _layout_track_model(_ev, _pos)
                if fields['track_model_id'] is not None and \
                        fields['location_id'] is None:
                    try:
                        fields['location_id'] = Track(
                            int(fields['track_model_id'])).location.value
                    except (ValueError, TypeError):
                        pass

    # Ghost cache consultation: if a decoded ghost for this run exists (filed
    # by the PostTime handler in possibly another worker), its sector times are
    # authoritative — override the telemetry splits and penalties.
    _ghost_hit = False
    if fields['track_model_id'] is not None and time_ms > 0:
        cached = _ghost_cache_lookup(
            user.username, int(fields['track_model_id']), time_ms)
        if cached is not None:
            fields['splits_json'] = cached.splits_json
            if cached.penalties_ms is not None:
                fields['penalties_ms'] = cached.penalties_ms
            _ghost_hit = True

    # Splitless club rows (LO 0.7.47+ DNF fallback): the run's stage-complete
    # POST may already have stored its splits in the results entry — that
    # channel wins the race to the wrecked slot, this flush may not. Adopt
    # them so the append-only row shows what the results page reads (the
    # entry's splits were validated at POST time). DNF shapes only: clean runs
    # get their splits from the ghost cache above or the PostTime retroactive
    # patch, and a re-driven stage's entry may still hold an earlier attempt's
    # splits — adopting those would mislabel this row.
    if is_dnf and fields['splits_json'] is None and fields['event_id']:
        _ev = get_event(fields['event_id'])
        if _ev is not None:
            _pos = _stage_position(
                _ev, fields['event_index'], fields['stage_index'])
            if _pos is None and fields['flat_stage_index'] is not None:
                _pos = fields['flat_stage_index']
            if _pos is not None:
                _res = get_result(fields['event_id'], user.username)
                if _res is not None:
                    _stages = json.loads(_res.stages_json or '[]')
                    if 0 <= _pos < len(_stages):
                        _es = (_stages[_pos] or {}).get('splits')
                        if isinstance(_es, list) and _es:
                            fields['splits_json'] = json.dumps(_es)

    # Normalized once at ingest so leaderboard filters never re-derive them:
    # input method from the raw library id, camera position from whichever
    # camera accumulated metres this stage (the active one).
    library = fields['input_library'] or ''
    if library == 'lib_keyboard':
        fields['input_method'] = 'keyboard'
    elif library == 'lib_direct_input':
        fields['input_method'] = 'wheel'
    else:
        fields['input_method'] = 'controller' if library else None
    cam_metres = {
        'bonnet': fields['cam_bonnet_m'], 'bumper': fields['cam_bumper_m'],
        'chase_close': fields['cam_chase_close_m'],
        'chase_far': fields['cam_chase_far_m'],
        'dash': fields['cam_dash_m'], 'head': fields['cam_head_m'],
    }
    # The camera that accumulated the most metres this stage is the active one;
    # an RPC-only half (no snapshot) has none and stays None.
    fields['camera_position'] = (max(cam_metres, key=cam_metres.get)
                                  if any(cam_metres.values()) else None)

    # The game can retransmit a StageComplete (observed at +15 s); when the
    # client buffer's timeout flushes a half row in between, one run arrives
    # twice — and for a wrecked stage the detail half (splits / flat index) is
    # emitted AFTER its close-out half, so the halves of one run can land in
    # either order. Collapse repeats of the same stage slot within the window
    # into one row by merging per field below. The lookup + insert + commit
    # runs under a per-run named lock so concurrent sibling records handled in
    # other workers see each other's committed rows (see _run_record_lock).
    with _run_record_lock(user.id, fields['challenge_id'],
                          fields['event_index'],
                          fields['track_model_id'], fields['vehicle_id']):
        # The pre-lock reads (auth, source-type resolution, ghost cache, the
        # DNF results lookup) pinned this connection's REPEATABLE READ
        # snapshot BEFORE the lock was granted. A sibling half committed by
        # the other worker while we waited stayed invisible to the collapse
        # query below, so both halves inserted their own row (observed live:
        # DonDiEGO66, Dec 30 — four split pairs in one evening). Drop the
        # stale snapshot: the collapse reads start a fresh transaction and
        # see everything committed by the time the lock was granted.
        db.session.rollback()
        existing = None
        burst_rows = []
        if fields['challenge_id'] is not None:
            window_start = utcnow() - timedelta(seconds=120)
            q = db.session.query(StageRun).filter(
                StageRun.username == user.username,
                StageRun.challenge_id == fields['challenge_id'],
                StageRun.event_index == fields['event_index'],
                StageRun.stage_index == fields['stage_index'],
                StageRun.received_at >= window_start,
            )
            if fields['challenge_id'] == 0:
                # TT runs all carry challenge_id=0 — disambiguate by car + track
                # and time so back-to-back repeats don't collapse into one row.
                q = q.filter(StageRun.track_model_id == fields['track_model_id'],
                             StageRun.vehicle_id == fields['vehicle_id'])
            # Locking read: always sees the latest committed rows regardless of
            # the transaction's snapshot, and locks the candidate so the merge
            # below can't race a third arrival (belt to the lock + fresh
            # snapshot above — it also covers the degraded path where
            # GET_LOCK timed out).
            q = q.with_for_update()
            for cand in q.order_by(StageRun.received_at.desc()).all():
                # Non-TT slots always collapse; TT rows must also be within
                # tolerance on time (a back-to-back repeat is NOT a retransmit).
                if fields['challenge_id'] != 0 or \
                        abs((cand.time_ms or 0) - time_ms) <= _BEST_TOL_MS:
                    existing = cand
                    break
            # A terminal close-out fires one StageEnded snapshot per REMAINING
            # stage of the event — all carrying the same cumulative time (the
            # wreck moment), each flushed by the client buffer as its own record.
            # Left alone, one wreck lands as N rows that spam recent-times and
            # inflate the driver's stage counts. The wrecked stage is the LOWEST
            # index in the burst — the only one the car was actually on (its
            # StageBegin) — so collapse the siblings into it: keep the row with
            # the minimum stage_index, absorb the rest, drop them.
            if existing is None and is_dnf and time_ms > 0 \
                    and fields['challenge_id'] != 0:
                burst_rows = [
                    r for r in db.session.query(StageRun).filter(
                        StageRun.username == user.username,
                        StageRun.challenge_id == fields['challenge_id'],
                        StageRun.event_index == fields['event_index'],
                        StageRun.player_finished.is_(False),
                        StageRun.received_at >= window_start,
                    ).all()
                    if abs((r.time_ms or 0) - time_ms) <= _BEST_TOL_MS
                ]

        run_row = None
        if existing is not None:
            # Same stage slot within the window — a retransmit / late half of a
            # row already stored; merge per field (order-independent).
            _merge_run_fields(existing, fields)
            run_row = existing
        elif burst_rows:
            keeper_index = min([fields['stage_index']] +
                               [r.stage_index or 0 for r in burst_rows])
            if fields['stage_index'] == keeper_index:
                # This snapshot is the wrecked stage — it becomes the keeper.
                # Absorb each sibling's data (the same game state dumped once per
                # stage, plus the RPC half merged into the last index) and drop
                # the siblings.
                run_row = StageRun(username=user.username, **fields)
                db.session.add(run_row)
                for sib in sorted(burst_rows, key=lambda r: r.stage_index or 0):
                    _merge_run_fields(
                        run_row, {k: getattr(sib, k) for k in fields},
                        skip=_RUN_IDENTITY_FIELDS)
                    db.session.delete(sib)
            else:
                # The wrecked stage's row was already stored — fold this sibling
                # into it and drop the record.
                keeper = min(burst_rows, key=lambda r: r.stage_index or 0)
                _merge_run_fields(keeper, fields, skip=_RUN_IDENTITY_FIELDS)
                run_row = keeper
        else:
            run_row = StageRun(username=user.username, **fields)
            db.session.add(run_row)

        # Commit the run row BEFORE the best upsert: _upsert_best's
        # cross-worker collision retry rolls back its transaction and must not
        # take the just-filed run row down with it.
        db.session.commit()

        # Personal best: a clean finish updates the driver's best for car + track
        # + conditions. The PostTime that preceded this StageComplete usually got
        # there first (with the ghost) at the SAME ms — then this call only absorbs
        # the splits; when the PostTime POST failed, it lands the best outright.
        if (not is_dnf and time_ms > 0 and fields['vehicle_id']
                and fields['track_model_id']):
            _upsert_best(
                user.username, fields['vehicle_id'], fields['track_model_id'],
                fields['conditions_id'] or '0', time_ms,
                vclass=fields['vehicle_class_id'],
                livery_id=data.get('livery_id') or None,
                using_wheel=data.get('using_wheel'),
                using_assists=data.get('using_assists'),
                tyre_compound=fields['tyre_compound'],
                # Physics model from the /lo/ path prefix (the dispatcher stamps it
                # into the merged record); not a StageRun column, so it must come
                # from the raw payload — vanilla clients send none -> 'orig'.
                physics=data.get('physics'),
                splits=json.loads(fields['splits_json']) if fields['splits_json'] else None,
                penalties_ms=fields['penalties_ms'],
                splits_authoritative=_ghost_hit,
                run_id=run_row.id)
            # Rallycross: the best row is a single lap with no stage-run of its own —
            # point it at this run when one of this run's laps set the record.
            try:
                loc = Track(int(fields['track_model_id'])).location
            except (ValueError, TypeError):
                loc = None
            if loc is not None and loc.display_name in RX_LOCATIONS:
                _stamp_rx_run_id(
                    user.username, fields['vehicle_id'], fields['track_model_id'],
                    fields['conditions_id'] or '0',
                    json.loads(fields['splits_json']) if fields['splits_json'] else None,
                    run_row.id, fields['tyre_compound'])
        db.session.commit()

    return jsonify({'ok': True})


# ── Ghost decode cache ───────────────────────────────────

_GHOST_CACHE_TTL_S = 86_400  # 24 h


def _ghost_cache_prune() -> None:
    """Drop ghost_decodes rows older than the TTL."""
    cutoff = utcnow() - timedelta(seconds=_GHOST_CACHE_TTL_S)
    db.session.query(GhostDecode).filter(
        GhostDecode.created_at < cutoff).delete(synchronize_session=False)


def _ghost_cache_store(username: str, track_model_id: int, time_ms: int,
                       splits_json: str, penalties_ms: int | None) -> None:
    """Record a successful ghost decode so sibling channels (stage-detail /
    stage-complete) in other gunicorn workers can pick it up."""
    _ghost_cache_prune()
    db.session.add(GhostDecode(
        username=username, track_model_id=track_model_id, time_ms=time_ms,
        splits_json=splits_json, penalties_ms=penalties_ms,
        created_at=utcnow()))


def _ghost_cache_lookup(username: str, track_model_id: int,
                        time_ms: int) -> GhostDecode | None:
    """Find a recent ghost decode for this user+track within tolerance."""
    cutoff = utcnow() - timedelta(seconds=_GHOST_CACHE_TTL_S)
    return db.session.query(GhostDecode).filter(
        GhostDecode.username == username,
        GhostDecode.track_model_id == track_model_id,
        GhostDecode.created_at >= cutoff,
        GhostDecode.time_ms >= time_ms - _BEST_TOL_MS,
        GhostDecode.time_ms <= time_ms + _BEST_TOL_MS,
    ).order_by(GhostDecode.created_at.desc()).first()


@game_api_bp.route('/api/game/time-trial-submit', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_time_trial_submit():
    """Record a completed stage from the client's listen-in on
    TimeTrial.PostTime (the request is still proxied to EGO untouched, so the
    real global board keeps working; this files the driver's personal best for
    car + track + conditions on this site — every distinct car keeps its own
    row, with the vehicle class stored alongside). The game fires a PostTime
    after EVERY completed stage (club, official and time trials alike), so this
    is the primary best-recording path; the run's ghost rides along. The
    compound is unknown here (the PostTime never carries one) unless the client
    sends it, so this usually files a compound=0 placeholder that the run's
    stage-detail follow-up resolves. The physics model arrives from the LO
    path prefix (the dispatcher's _current_physics); vanilla clients send none
    and file under 'orig'. Rules in _upsert_best: strictly faster replaces
    (ghost included), equal-ms absorbs missing pieces, slower is ignored."""
    data = request.get_json(silent=True) or {}
    user = g.game_user
    try:
        track = str(data.get('track_model_id') or '0')[:8]
        conditions = str(data.get('conditions_id') or '0')[:8]
        category = int(data.get('category') or 0)
        vehicle_id = int(data.get('vehicle_id') or 0)
        time_ms = int(data.get('stage_time_ms') or 0)
    except (TypeError, ValueError):
        return _api_error('bad time trial payload')
    if time_ms <= 0:
        return _api_error('missing stage time')
    if not vehicle_id:
        return _api_error('missing car id')

    # Ghost decode: the decoded sector times are the authoritative splits for
    # this run. Non-fatal — an undecodable blob simply falls through to the
    # telemetry splits (or none).
    ghost_b64 = data.get('ghost_data_b64')
    splits = data.get('splits')
    penalties_ms: int | None = None
    splits_authoritative = False
    if ghost_b64:
        meta = decode_meta(ghost_b64)
        if meta is not None and meta.get('sector_times_ms'):
            # Convert ms → seconds to match the telemetry split format.
            ghost_splits = [ms / 1000.0 for ms in meta['sector_times_ms']]
            splits = ghost_splits
            penalties_ms = meta.get('penalty_ms') or None
            splits_authoritative = True
            try:
                _ghost_cache_store(
                    user.username, int(track), time_ms,
                    json.dumps(ghost_splits), penalties_ms)
            except Exception:
                pass  # cache is best-effort; never block the submit
    # Persist the cache entry now so _upsert_best's collision retry (which
    # rolls back its transaction) can't take it down with the best row — the
    # sibling stage-detail half in another worker reads it.
    db.session.commit()

    _upsert_best(
        user.username, vehicle_id, track, conditions, time_ms,
        category=category, vclass=data.get('vehicle_class_id'),
        livery_id=int(data.get('livery_id') or 0),
        nationality_id=int(data.get('nationality_id') or 0),
        using_wheel=bool(data.get('using_wheel')),
        using_assists=bool(data.get('using_assists')),
        ghost_b64=ghost_b64, splits=splits,
        tyre_compound=data.get('tyre_compound'),
        physics=data.get('physics'),
        penalties_ms=penalties_ms,
        splits_authoritative=splits_authoritative)

    # Retroactive stage_runs update: if the stage-detail half landed first
    # (channel inversion), patch its splits/penalties from the decoded ghost.
    try:
        track_int = int(track)
        window_start = utcnow() - timedelta(seconds=_SAME_RUN_WINDOW_S)
        run_rows = db.session.query(StageRun).filter(
            StageRun.username == user.username,
            StageRun.track_model_id == track_int,
            StageRun.received_at >= window_start,
        ).all()
        for row in run_rows:
            if abs((row.time_ms or 0) - time_ms) <= _BEST_TOL_MS:
                if splits_authoritative and isinstance(splits, list):
                    row.splits_json = json.dumps(splits)
                if penalties_ms is not None:
                    row.penalties_ms = penalties_ms
                if row.source_type == 'unknown' and category in (1, 2):
                    # A late PostTime copy: the snapshot flush filed this run
                    # unlabeled before its best_times row existed — upgrade
                    # the label from the category (never a lobby run; those
                    # go to /lobby/ and carry source_type='lobby' already).
                    row.source_type = {2: 'timetrial', 1: 'event'}[category]
    except Exception:
        pass  # best-effort; never block the submit

    db.session.commit()
    return jsonify({'ok': True})


# Reserved band for web-assigned time-trial board ids: above the max stage-board
# id (~13.9M) with no other owner, so a TT LeaderboardId can never collide with
# a challenge/stage/event board. The id is deterministic per 4-tuple (no DB
# state) — the same board always resolves to the same id on every machine,
# which is what lets the game cache ids across restarts. The dispatcher's
# offline fallback keeps its own 4M hash band; the two never overlap.
_TT_LB_BASE = 14_000_000
_TT_LB_MAX_ENTRIES = 100


def _tt_lb_id(vclass: int, track: int, conditions: int, category: int) -> int:
    """Stable LeaderboardId for a time-trial board 4-tuple (same string scheme
    as the dispatcher's offline hash, different band)."""
    return _stable_int_id(
        f"tt-{vclass}-{track}-{conditions}-{category}", base=_TT_LB_BASE)


@game_api_bp.route('/api/game/time-trial-leaderboard-id')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_time_trial_leaderboard_id():
    """Stable in-game LeaderboardId for a (vclass, track, conditions, category)
    time-trial board — deterministic per 4-tuple from the reserved 14M band, so
    it survives restarts on every player's machine and no allocation table is
    needed."""
    vclass = _as_int(request.args.get('vclass'))
    track = _as_int(request.args.get('track'))
    conditions = _as_int(request.args.get('conditions'))
    category = _as_int(request.args.get('category'))
    if None in (vclass, track, conditions, category):
        return _api_error('vclass/track/conditions/category must be integers')
    lb_id = _tt_lb_id(vclass, track, conditions, category)
    # Record the id -> 4-tuple so a gunicorn worker that never served this
    # call can still decode a later board fetch (the hash is not reversible
    # and each worker keeps its own per-token dispatcher cache).
    row = TTLeaderboardId.query.filter_by(leaderboard_id=lb_id).first()
    if row is None:
        db.session.add(TTLeaderboardId(leaderboard_id=lb_id, vclass=vclass,
                                       track=track, conditions=conditions,
                                       category=category))
        db.session.commit()
    return jsonify({'ok': True, 'leaderboard_id': lb_id})


def _tt_board_rows(vclass: int, track: int, conditions: int,
                   physics: str | None,
                   limit: int | None = _TT_LB_MAX_ENTRIES) -> list[TimeTrialEntry]:
    """Ranked best_times rows for one in-game TT board cell.

    One row per driver + car — the fastest stored run for that car across
    tyre compounds (and across physics models unless a model scopes the
    board). ``physics='all'`` is the merged board served on /lo/all/ (the
    All tab): one row per PLAYER — their fastest run across every car of the
    class and every model. Each surviving row keeps its own physics tag, the
    [TAG] the dispatcher appends to the display name on the merged board."""
    q = db.session.query(TimeTrialEntry).filter(
        TimeTrialEntry.vclass == str(vclass)[:8],
        TimeTrialEntry.track == str(track)[:8],
        TimeTrialEntry.conditions == str(conditions)[:8])
    if physics in _PHYSICS_VALUES:
        q = q.filter(TimeTrialEntry.physics == physics)

    key_fn = (lambda e: e.username) if physics == 'all' \
        else (lambda e: (e.username, e.vehicle_id))
    best: dict = {}
    for e in q.all():
        k = key_fn(e)
        cur = best.get(k)
        if cur is None or (e.stage_time_ms or 0) < (cur.stage_time_ms or 0):
            best[k] = e

    rows = sorted(best.values(),
                  key=lambda e: (e.stage_time_ms or 0, e.username,
                                 e.vehicle_id))
    return rows[:limit] if limit is not None else rows


def _tt_entry_splits(e: TimeTrialEntry) -> list:
    """The row's stored per-sector splits (SECONDS, penalty in the last
    sector) as a list; [] when the row has none (old rows / runs the game
    never sent them for). Feeds the DLL's LoSplits field (the dispatcher
    emits it only on X-LO-Board "splits" requests — DLL 0.7.50+)."""
    if e.splits_json:
        try:
            loaded = json.loads(e.splits_json)
            if isinstance(loaded, list) and loaded:
                return loaded
        except (ValueError, TypeError):
            pass
    return []


@game_api_bp.route('/api/game/time-trial-leaderboard')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_time_trial_leaderboard():
    """The in-game time-trial board for a (vclass, track, conditions) cell:
    one entry per driver + car — their fastest best_times row across every
    tyre compound (and, without a physics filter, every physics model),
    ranked ascending. category is part of the board's identity (its id) but
    not a row filter: it is stored as the best run's flag, not part of the
    key. An optional physics= filter scopes the board to one LO physics
    model; without it all models mix (vanilla clients have no physics
    concept and their rows are all 'orig'). physics=all serves the merged
    board the /lo/all/ All tab shows: one entry per player, their fastest
    run across every car of the class and every model."""
    vclass = _as_int(request.args.get('vclass'))
    track = _as_int(request.args.get('track'))
    conditions = _as_int(request.args.get('conditions'))
    if None in (vclass, track, conditions):
        return _api_error('vclass/track/conditions must be integers')
    physics = request.args.get('physics') or None
    if physics is not None and physics not in _PHYSICS_VALUES and physics != 'all':
        return _api_error('bad physics')

    ordered = _tt_board_rows(vclass, track, conditions, physics)
    entries = []
    for i, e in enumerate(ordered):
        entries.append({
            'rank': i + 1,
            'username': e.username,
            'stage_time_ms': e.stage_time_ms or 0,
            'vehicle_id': e.vehicle_id,
            'livery_id': e.livery_id or 0,
            'nationality_id': e.nationality_id or 0,
            'physics': e.physics,
            # GhostCar.Download serves the row's stored ghost — tell the game
            # which rows have one (it skips the rest).
            'has_ghost': bool(e.ghost_data_b64),
            'splits': _tt_entry_splits(e),
        })
    return jsonify({'ok': True, 'entries': entries, 'total': len(entries)})


@game_api_bp.route('/api/game/time-trial-ghost')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_time_trial_ghost():
    """The stored ghost blob of one TT board entry (GhostCar.Download).

    The row is identified by the board's LeaderboardId + the entry's
    AccountRef (the stable hash of its username) and scoped exactly like the
    board that displayed it: a real physics model restricts to that model,
    'all' (or an absent physics) merges every model. Returns the exact GHST
    blob base64 stored from that driver's fastest run in scope — 404 when
    the board is unknown or the row carries no ghost."""
    lb_id = _as_int(request.args.get('leaderboard_id'))
    account_ref = _as_int(request.args.get('account_ref'))
    if lb_id is None or account_ref is None:
        return _api_error('leaderboard_id/account_ref must be integers')
    physics = request.args.get('physics') or 'all'
    if physics not in _PHYSICS_VALUES and physics != 'all':
        return _api_error('bad physics')

    row = TTLeaderboardId.query.filter_by(leaderboard_id=lb_id).first()
    if row is None:
        return _api_error('unknown leaderboard', 404)

    # dr2server.dispatcher is the single source of truth for the AccountRef
    # hash (it stamps stable_account_id onto every Presence row); import it
    # lazily — its module top-level is heavy and must not load at app import.
    from dr2server.dispatcher import stable_account_id
    for e in _tt_board_rows(row.vclass, row.track, row.conditions, physics,
                            limit=None):
        if stable_account_id(e.username) == account_ref:
            if not e.ghost_data_b64:
                return _api_error('no ghost stored for that entry', 404)
            return jsonify({'ok': True, 'ghost_b64': e.ghost_data_b64})
    return _api_error('no entry with that account ref on the board', 404)


@game_api_bp.route('/api/game/my-progress')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_my_progress():
    """The caller's full stage progress across all events."""
    username = g.game_user.username
    events_out = []
    for evt in get_all_events():
        evt_id = evt.get('id', '')
        if not evt_id:
            continue
        user_entry = next(
            (e for e in entries_for_event(evt_id) if e.get('username') == username),
            None,
        )
        if not user_entry:
            continue

        completed = []
        for i, s in enumerate(user_entry.get('stages', [])):
            if not s or s.get('time_ms', 0) <= 0:
                continue
            completed.append({
                'stage_index': i,
                'time_ms': s.get('time_ms', 0),
                'penalties_ms': s.get('penalties_ms', 0),
                'meters_driven': s.get('meters_driven', 0),
                'distance_driven': s.get('distance_driven', 0),
                'vehicle_id': s.get('vehicle_id') or user_entry.get('vehicle_id'),
                'livery_id': s.get('livery_id', 0),
                'nationality_id': s.get('nationality_id', 0),
                'has_repaired': s.get('has_repaired', False),
                'repair_penalty_ms': s.get('repair_penalty_ms', 0),
                'tuning_setup_b64': s.get('tuning_setup_b64', ''),
                'tyre_compound': s.get('tyre_compound', 2),
                'tyres_remaining': s.get('tyres_remaining', 3),
                'vehicle_damage': s.get('comp_damage') or {},
                'vehicle_mud': s.get('vehicle_mud') or {},
            })

        events_out.append({
            'event_id': evt_id,
            'completed_stages': completed,
            'total_time_ms': user_entry.get('total_time_ms', 0),
            'attempts_used': user_entry.get('attempts_used', 0),
        })

    return jsonify({'ok': True, 'events': events_out})


@game_api_bp.route('/api/game/leaderboard/<event_id>')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_leaderboard(event_id: str):
    try:
        validate_id(event_id)
    except ValueError:
        return _api_error('invalid event_id')

    user = g.game_user
    event = get_event(event_id)
    if not event or not _event_visible_to(event, user):
        return _api_error('event not found', 404)

    # LO Tier 2 item C: optional physics-model scope. Untagged runs are
    # vanilla clients = 'orig'; see entries_filtered_by_physics for the
    # recompute semantics (matching stages score real time, everything else
    # its bogey; no-match entries drop out). ``points`` stays the official
    # championship points — computed over the full entry set either way.
    physics = request.args.get('physics') or None
    # 'all' (the /lo/all/ merged board) is unscoped — one row per player with
    # every model mixed, ranked exactly like a vanilla board.
    if physics == 'all':
        physics = None
    if physics is not None and physics not in _PHYSICS_VALUES:
        return _api_error('bad physics')

    entries = entries_for_event(event_id)
    points = championship_points(event, entries)
    if physics is None:
        # Never trust stored order — always re-rank bogey-adjusted.
        ranked = sorted(entries, key=overall_rank_key(event))
    else:
        ranked = entries_filtered_by_physics(event, entries, physics)
    out = []
    for i, e in enumerate(ranked):
        stages = e.get('stages', [])
        if e['username'] != user.username:
            # Other drivers' heavy payloads are not needed by the client —
            # keep the response lean and the blobs private.
            for s in stages:
                if isinstance(s, dict):
                    for k in ('tuning_setup_b64', 'comp_damage', 'vehicle_mud'):
                        s.pop(k, None)
        out.append({
            'rank': i + 1,
            'username': e['username'],
            'car': e.get('car', ''),
            'vehicle_id': e.get('vehicle_id'),
            'total_time_ms': e['total_time_ms'],
            'points': points.get(e['username'], 0),
            'nationality_id': entry_nationality(e),
            'stages': stages,
        })
    # Per flat stage ordinal, the bogey time an unfinished (or DNF close-out)
    # stage scores in a championship total. The dispatcher's capped in-game
    # boards sum real times + penalties for clean finishes and this bogey for
    # everything else — the same semantics as adjusted_total_ms on the web.
    # Additive: legacy clients ignore the key.
    return jsonify({'ok': True, 'entries': out, 'total': len(out),
                    'bogeys': flat_stage_bogeys_ms(event)})


@game_api_bp.route('/api/game/events/<event_id>')
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_event(event_id: str):
    try:
        validate_id(event_id)
    except ValueError:
        return _api_error('invalid event_id')

    user = g.game_user
    event = get_event(event_id)
    if not event or not _event_visible_to(event, user):
        return _api_error('event not found', 404)
    return jsonify({'ok': True, 'event': event})


@game_api_bp.route('/api/game/auth', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@game_auth_required
def api_game_auth():
    """Link a Steam account to the CALLER's own web account (the token must
    belong to the account being linked — no cross-account writes)."""
    data = request.get_json(silent=True) or {}
    user = g.game_user
    steam_name = str(data.get('steam_name', '')).strip()
    account_id = data.get('account_id')

    if not steam_name:
        return _api_error('steam_name is required')

    needle = steam_name.lower()
    if (user.display_name or '').lower() != needle and user.username.lower() != needle:
        return _api_error('cannot link to another account', 403)

    if account_id is not None:
        aid = _as_int(account_id)
        if aid is None:
            return _api_error('invalid account_id')
        if user.steam_account_id != aid:
            user.steam_account_id = aid
            db.session.commit()

    return jsonify({
        'ok': True,
        'linked': True,
        'username': user.username,
        'display_name': user.display_name,
    })


# ── Cron ─────────────────────────────────────────────────

@game_api_bp.route('/api/cron', methods=['POST'])
@csrf.exempt  # type: ignore[untyped-decorator]
@cron_auth_required
def api_cron():
    from .events_generator import run_cron_tick
    result = run_cron_tick(utcnow())
    return jsonify({'ok': True, **result})
