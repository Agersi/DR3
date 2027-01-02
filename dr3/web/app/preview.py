"""Additive DR2-style design preview.

These routes render on the separate ``dr2_base.html`` template so the new DiRT
Rally 2.0 UI kit can be developed without touching the live site. They are
intentionally non-indexable (not in ``INDEXABLE_ENDPOINTS``). Where a page has
public data in the database it shows that real content (clubs, events, boards,
driver stats); on an empty local DB each section falls back to clearly-sample
fixtures so the preview still renders. See ``docs/notes/redesign_plan.md``."""
from functools import wraps

from flask import (
    Blueprint, Response, abort, current_app, flash, g, jsonify, redirect,
    render_template, request, send_file, session, url_for,
)

from . import dr2_assets as A

preview_bp = Blueprint('preview', __name__)

# /upload is restricted to these accounts (lowercase — login matches
# usernames case-insensitively, so the check does too).
UPLOAD_ALLOWED_USERS = {'agersi', 'filipe411'}
LO_ASSET_KEY = 'lo'          # download_assets rows + uploads/lo-<version>.zip on disk
LO_STAGING_NAME = 'lo-staging.zip'   # between the upload and the reviewed save
# keep in sync with nginx client_max_body_size (5G on /rally/ and on the
# dr3-upload snippet's /rally/upload location — see tools/add_dr3_upload_service.sh)
MAX_UPLOAD_BYTES = 5 * 1024 ** 3


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── Sample fallbacks (only shown when the local DB has no public data yet) ──

_ROWS = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:08.114', 'diff': '—'},
    {'pos': '02', 'driver': 'M. Ferreira', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:09.540', 'diff': '+00:01.426'},
    {'pos': '03', 'driver': 'J. Okafor', 'car': 'Peugeot 405 T16 Pikes Peak', 'time': '03:11.002', 'diff': '+00:02.888'},
    {'pos': '04', 'driver': 'T. Novak', 'car': 'Audi Sport quattro S1 Pikes Peak', 'time': '03:12.377', 'diff': '+00:04.263'},
    {'pos': '05', 'driver': 'Agersi', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:13.090', 'diff': '+00:04.976', 'you': True},
    {'pos': '06', 'driver': 'K. Haraldsen', 'car': 'Peugeot 205 T16 Pikes Peak', 'time': '03:14.661', 'diff': '+00:06.547'},
    {'pos': '07', 'driver': 'D. Moreau', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:15.208', 'diff': '+00:07.094'},
    {'pos': '08', 'driver': 'P. Szabo', 'car': 'Peugeot 405 T16 Pikes Peak', 'time': '03:17.344', 'diff': '+00:09.230'},
    {'pos': '09', 'driver': 'A. Castillo', 'car': 'Audi Sport quattro S1 Pikes Peak', 'time': '03:19.950', 'diff': '+00:11.836'},
    {'pos': '10', 'driver': 'L. Brandt', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': 'DNF', 'diff': '—'},
]

_CLUBS = [
    {'name': 'Test Club', 'owner': 'Agersi', 'members': 42, 'tagline': 'Multi-location rally testing ground.', 'status': 'Open join'},
    {'name': 'Alpine Aces', 'owner': 'M. Ferreira', 'members': 87, 'tagline': 'Pikes Peak & alpine specialists.', 'status': 'Approval to join'},
    {'name': 'Rallye Nordique', 'owner': 'R. Lindqvist', 'members': 63, 'tagline': 'Gravel and snow, long stages.', 'status': 'Open join'},
    {'name': 'Tarmac Kings', 'owner': 'J. Okafor', 'members': 128, 'tagline': 'Asphalt rally championship club.', 'status': 'Approval to join'},
    {'name': 'Dust Devils', 'owner': 'T. Novak', 'members': 54, 'tagline': 'Hardcore damage, no assists.', 'status': 'Open join'},
    {'name': 'Coastal Crew', 'owner': 'K. Haraldsen', 'members': 39, 'tagline': 'Coastal tarmac & mixed surface.', 'status': 'Approval to join'},
]

_MEMBERS = [
    {'driver': 'Agersi', 'role': 'Owner', 'gold': 12, 'silver': 34, 'bronze': 8},
    {'driver': 'R. Lindqvist', 'role': 'Admin', 'gold': 9, 'silver': 21, 'bronze': 5},
    {'driver': 'M. Ferreira', 'role': 'Member', 'gold': 7, 'silver': 18, 'bronze': 11},
    {'driver': 'J. Okafor', 'role': 'Member', 'gold': 6, 'silver': 25, 'bronze': 4},
    {'driver': 'T. Novak', 'role': 'Member', 'gold': 4, 'silver': 12, 'bronze': 9},
    {'driver': 'K. Haraldsen', 'role': 'Member', 'gold': 3, 'silver': 8, 'bronze': 6},
]

_STANDINGS = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'cells': ['25', '22', '—'], 'total': 47},
    {'pos': '02', 'driver': 'M. Ferreira', 'cells': ['22', '25', '—'], 'total': 47},
    {'pos': '03', 'driver': 'J. Okafor', 'cells': ['18', '19', '—'], 'total': 37},
    {'pos': '04', 'driver': 'Agersi', 'cells': ['19', '15', '—'], 'total': 34, 'you': True},
    {'pos': '05', 'driver': 'T. Novak', 'cells': ['15', '16', '—'], 'total': 31},
]

_STAGE = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '0', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:08.114', 'diff': '—'},
    {'pos': '02', 'driver': 'M. Ferreira', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '1', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:09.540', 'diff': '+00:01.426'},
    {'pos': '03', 'driver': 'J. Okafor', 'car': 'Peugeot 405 T16 Pikes Peak', 'tyres': 'Med', 'spares': '0', 'input': 'KB', 'camera': 'Chase', 'penalty': '+02s', 'time': '03:11.002', 'diff': '+00:02.888'},
    {'pos': '04', 'driver': 'Agersi', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '2', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:13.090', 'diff': '+00:04.976', 'you': True},
    {'pos': '05', 'driver': 'T. Novak', 'car': 'Audi Sport quattro S1 Pikes Peak', 'tyres': 'Hard', 'spares': '0', 'input': 'KB', 'camera': 'Chase', 'penalty': '—', 'time': '03:14.661', 'diff': '+00:06.547'},
]

_DRIVERS = [
    {'driver': 'R. Lindqvist', 'stages': 312, 'completed': 289, 'distance': '4120 km'},
    {'driver': 'M. Ferreira', 'stages': 298, 'completed': 274, 'distance': '3890 km'},
    {'driver': 'J. Okafor', 'stages': 265, 'completed': 241, 'distance': '3410 km'},
    {'driver': 'Agersi', 'stages': 214, 'completed': 198, 'distance': '2860 km', 'you': True},
    {'driver': 'T. Novak', 'stages': 187, 'completed': 165, 'distance': '2390 km'},
    {'driver': 'K. Haraldsen', 'stages': 142, 'completed': 121, 'distance': '1780 km'},
]

_HOME_STATS = [
    {'value': '1,284', 'label': 'Drivers'},
    {'value': '36', 'label': 'Clubs'},
    {'value': '512,904', 'label': 'Kilometres driven'},
    {'value': '978,730', 'label': 'Miles driven'},
    {'value': '18,442', 'label': 'Stages driven'},
    {'value': '94.2%', 'label': 'Survival rate'},
]

# Clearly-sample token (not a live credential).
_TOKEN = 'dr3_1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d'


def _round_rows():
    """Fallback round label + real location name + staged location-art URL."""
    return [
        {'label': 'R1', 'name': A.dr2_location_name(13), 'img': A.dr2_location_url(13)},
        {'label': 'R2', 'name': A.dr2_location_name(5), 'img': A.dr2_location_url(5)},
        {'label': 'R3', 'name': A.dr2_location_name(2), 'img': A.dr2_location_url(2)},
    ]


# ── Real-data builders (each returns None when there is nothing public) ────

def _preview_clubs_context(now):
    """Faithful data context for the DR2 club list — mirrors the live
    ``clubs_list`` view: search, soonest-ending-championship ordering, the five
    cycling filter tiles and per-club membership roles. Returns None when there
    are no visible clubs so the route can fall back to sample fixtures."""
    try:
        from datetime import datetime

        from .db import db
        from .models import Club, User
        from .clubs import club_is_visible_to, club_join_policy, club_role
        from .results_view import event_profile
        from .tables import DRIVETRAIN_OPTIONS
        from .pages.clubs import _club_event_maps, _onoff
    except Exception:
        return None
    try:
        user = db.session.get(User, session.get('user_id')) if session.get('user_id') else None
    except Exception:
        user = None

    all_clubs = [c for c in Club.query.all() if club_is_visible_to(c, user)]
    if not all_clubs:
        return None

    query = (request.args.get('q') or '').strip()
    if query:
        q = query.lower()
        all_clubs = [c for c in all_clubs
                     if q in c.name.lower() or q in (c.description or '').lower()]

    event_by_club = _club_event_maps(all_clubs, now)

    def sort_key(c):
        created = c.created_at.timestamp() if c.created_at else 0.0
        info = event_by_club.get(c.id)
        if info is None:
            return (1, 0.0, -created)
        try:
            end_ts = datetime.fromisoformat(info['end']).timestamp()
        except (TypeError, ValueError):
            end_ts = float('inf')
        return (0, end_ts, -created)

    all_clubs.sort(key=sort_key)

    args = request.args
    f_active = args.get('active') == '1'
    f_hardcore = _onoff(args.get('hardcore'))
    f_cameras = _onoff(args.get('cameras'))
    f_assists = _onoff(args.get('assists'))
    f_drive = (args.get('drivetrain') or '').strip().upper()
    f_mode = (args.get('mode') or '').strip().lower()
    if f_drive not in DRIVETRAIN_OPTIONS:
        f_drive = ''
    if f_mode not in ('season', 'multi'):
        f_mode = ''

    tiles = [
        {'name': 'hardcore', 'title': 'Hardcore damage',
         'states': ['', 'on', 'off'], 'labels': ['Any', 'On', 'Off'],
         'value': '' if f_hardcore is None else ('on' if f_hardcore else 'off')},
        {'name': 'cameras', 'title': 'External cameras allowed',
         'states': ['', 'on', 'off'], 'labels': ['Any', 'On', 'Off'],
         'value': '' if f_cameras is None else ('on' if f_cameras else 'off')},
        {'name': 'assists', 'title': 'Assists allowed',
         'states': ['', 'on', 'off'], 'labels': ['Any', 'On', 'Off'],
         'value': '' if f_assists is None else ('on' if f_assists else 'off')},
        {'name': 'drivetrain', 'title': 'Drivetrain used',
         'states': ['', '4wd', 'fwd', 'rwd'], 'labels': ['Any', '4WD', 'FWD', 'RWD'],
         'value': f_drive.lower()},
        {'name': 'mode', 'title': 'Championship mode',
         'states': ['', 'season', 'multi'],
         'labels': ['Any', 'Rally Season', 'Multi-Location'],
         'value': f_mode},
    ]

    profiles = {}
    for c in all_clubs:
        info = event_by_club.get(c.id)
        profiles[c.id] = event_profile(info['event'], now) if info else None

    def passes(c):
        info = event_by_club.get(c.id)
        prof = profiles[c.id]
        if f_active and (info is None or not info['live']):
            return False
        if (f_hardcore is None and f_cameras is None and f_assists is None
                and not f_drive and not f_mode):
            return True
        if prof is None:
            return False
        if f_hardcore is not None and prof['hardcore_damage'] != f_hardcore:
            return False
        if f_cameras is not None and prof['external_cameras'] != f_cameras:
            return False
        if f_assists is not None and prof['allow_assists'] != f_assists:
            return False
        if f_drive and f_drive not in prof['drivetrains']:
            return False
        if f_mode and prof['mode'] != f_mode:
            return False
        return True

    shown = [c for c in all_clubs if passes(c)]

    roles = {}
    if user is not None:
        uname = user.username
        for c in shown:
            roles[c.id] = club_role(c, uname)

    clubs_out = []
    for c in shown:
        owner_name = (c.owner.display_name or c.owner.username) if c.owner is not None else ''
        clubs_out.append({
            'id': c.id,
            'name': c.name,
            'description': c.description or '',
            'owner_name': owner_name,
            'members': sum(1 for m in c.members if m.user is not None),
            'join_policy': club_join_policy(c),
        })

    return {
        'clubs': clubs_out,
        'query': query,
        'logged_in': user is not None,
        'event_by_club': event_by_club,
        'active': f_active,
        'tiles': tiles,
        'roles': roles,
    }


def _fallback_stats():
    return [
        {'value': '1,284', 'label': 'Drivers', 'url': url_for('preview.drivers')},
        {'value': '96', 'label': 'Clubs', 'url': url_for('preview.clubs')},
        {'value': '12', 'label': 'Active clubs', 'url': url_for('preview.clubs', active='1')},
        {'value': '512,904', 'label': 'Kilometres driven'},
        {'value': '18,442', 'label': 'Stages driven'},
        {'value': '94.2%', 'label': 'Survival rate'},
        {'value': '—', 'label': 'Days without a Terminal Damage', 'sub': 'none recorded yet'},
    ]


def _home_context(now):
    try:
        from .pages.views import _home_stats
        hs = _home_stats(now)
        terminal = hs.get('last_terminal')
        stats = [
            {'value': f"{hs['drivers']:,}", 'label': 'Drivers', 'url': url_for('preview.drivers')},
            {'value': f"{hs['clubs']:,}", 'label': 'Clubs', 'url': url_for('preview.clubs')},
            {'value': f"{hs['active_clubs']:,}", 'label': 'Active clubs', 'url': url_for('preview.clubs', active='1')},
            {'value': f"{hs['total_distance_km']:,.0f}", 'label': 'Kilometres driven'},
            {'value': f"{hs['stages_driven']:,}", 'label': 'Stages driven'},
            {'value': hs['survival_rate'], 'label': 'Survival rate'},
            {'value': terminal['days'] if terminal else '—', 'label': 'Days without a Terminal Damage',
             'sub': f"last: {terminal['driver']}" if terminal and terminal.get('driver') else 'none recorded yet'},
        ]
    except Exception:
        stats = _fallback_stats()

    recent = _preview_recent_times(0, 10)
    return {
        'stats': stats,
        'recent': recent or _sample_recent(),
        'recent_live': bool(recent),
        'recent_url': url_for('preview.recent_times'),
    }


def _pick_club_event(now):
    """Most active public club (live event, else most recent finished) + its
    default championship (live, else the first sorted)."""
    try:
        from .models import Club
        from .clubs import club_is_visible_to
        from .events import get_all_events, sort_events, event_is_active
        from .results_view import effective_end
    except Exception:
        return None, None
    try:
        by_club = {}
        for e in get_all_events():
            if e.get('club_id'):
                by_club.setdefault(e['club_id'], []).append(e)
        best, best_key = None, None
        for c in Club.query.all():
            if not club_is_visible_to(c, None):
                continue
            clist = sort_events(by_club.get(c.id, []))
            live = next((e for e in clist if event_is_active(e)), None)
            ref = live or (clist[0] if clist else None)
            ee = effective_end(ref, now) if ref else None
            key = (
                0 if live else 1,
                -(ee.timestamp() if ee else 0),
                -(c.created_at.timestamp() if c.created_at else 0),
            )
            if best_key is None or key < best_key:
                best_key, best = key, (c, clist, live)
        if not best:
            return None, None
        club, clist, live = best
        return club, (live or (clist[0] if clist else None))
    except Exception:
        return None, None


def _month_year(dt):
    return dt.strftime('%b %Y') if dt else '—'


def _points_standings(pt):
    rows = []
    for r in pt.get('rows', []):
        cells = []
        for c in r.get('cells', []):
            p = int(c.get('points', 0) or 0)
            b = int(c.get('bonus', 0) or 0)
            cells.append(f'{p} (+{b})' if b else str(p))
        rows.append({'pos': f"{r['pos']:02d}", 'driver': r.get('username') or '',
                     'cells': cells, 'total': int(r.get('total', 0) or 0)})
    return rows


def _rounds_from_points(pt):
    out = []
    for i, rd in enumerate(pt.get('rounds', [])):
        loc = rd.get('location') or ''
        out.append({'label': f"R{i + 1}", 'name': loc,
                    'img': A.dr2_location_url_by_name(loc)})
    return out


def _tyres_text(compounds):
    try:
        from .leaderboard import TYRE_FILES, _tyre_name
    except Exception:
        return '—'
    names = [_tyre_name(TYRE_FILES[c]) for c in (compounds or []) if c in TYRE_FILES]
    return ', '.join(names) or '—'


def _input_text(input_method, vr=False, assists=False):
    parts = []
    if input_method:
        parts.append(str(input_method).replace('_', ' ').title())
    if vr:
        parts.append('VR')
    if assists:
        parts.append('Assists')
    return ' · '.join(parts) or '—'


def _camera_text(camera):
    return str(camera or '').replace('_', ' ').title() or '—'


def _flat_round_stage(event_id, flat_index):
    """Map a Result's flat stage ordinal to the club-detail round/stage args."""
    try:
        flat_index = int(flat_index)
    except (TypeError, ValueError):
        return 0, 0
    if event_id is None:
        return 0, max(0, flat_index)
    cache = getattr(_flat_round_stage, 'cache', None)
    if cache is None:
        cache = {}
        _flat_round_stage.cache = cache
    entry = cache.get(event_id)
    if entry is None:
        try:
            from .db import db
            from .models import Event
            from .results_view import championship_rounds, mode_of
            from .tables import CHAMP_MODE_SEASON

            ev = db.session.get(Event, str(event_id))
            event = ev.to_dict() if ev else {}
            rounds = championship_rounds(event, _now()) if ev else []
            combined = mode_of(event) != CHAMP_MODE_SEASON
        except Exception:
            event, rounds, combined = {}, [], True
        entry = (event, rounds, combined)
        cache[event_id] = entry
    _, rounds, combined = entry
    if combined:
        return 0, max(0, flat_index)
    for rnd in rounds:
        offset = int(rnd.get('offset', 0) or 0)
        count = int(rnd.get('count', 0) or 0)
        if offset <= flat_index < offset + count:
            return int(rnd.get('index', 0) or 0), flat_index - offset
    return 0, max(0, flat_index)


def _recent_row_links(row):
    username = row.get('driver_username') or ''
    row['driver_url'] = url_for('preview.profile', username=username) if username else ''

    try:
        vid = int(row.get('vehicle_id'))
    except (TypeError, ValueError):
        vid = None
    row['vehicle_url'] = (
        url_for('preview.vehicles', vehicle=vid) if vid else '')
    cid = A.dr2_car_class_id(vid) if vid else None
    if cid is None and vid:
        try:
            from .scoring import VEHICLES

            cid = int(VEHICLES[vid].get('class') or 0) or None
        except Exception:
            cid = None
    row['class_thumb_url'] = A.dr2_class_icon(cid, 'small') if cid else ''

    if row.get('club_id') and row.get('event_id'):
        round_index, stage_local = _flat_round_stage(
            row.get('event_id'), row.get('flat_stage_index'))
        row['event_url'] = url_for(
            'preview.club',
            club_id=row['club_id'],
            event=row['event_id'],
            round=round_index,
            stage=stage_local,
        )
    elif vid:
        stage = None
        for key in ('track_model_id', 'track_id'):
            val = row.get(key)
            if val is None:
                continue
            try:
                stage = int(val)
                break
            except (TypeError, ValueError):
                pass
        if stage:
            loc = row.get('location_id')
            if loc is None:
                try:
                    from dr2server.game_data import Track

                    loc = Track(stage).location
                except (TypeError, ValueError):
                    loc = None
            if row.get('source_type') in {'timetrial', 'official', 'event'}:
                kwargs = {'mode': 'times', 'stage': stage}
                if loc is not None:
                    kwargs['loc'] = int(loc)
            else:
                kwargs = {'car': vid, 'stage': stage}
            row['event_url'] = url_for('preview.leaderboard', **kwargs)
        else:
            row['event_url'] = url_for('preview.leaderboard', car=vid)
    else:
        row['event_url'] = ''


def _preview_recent_times(offset=0, limit=None):
    try:
        import json

        from dr2server.game_data import STAGE_CONDITIONS_LABELS

        from .models import StageRun, User
        from .countries import flag_url
        from .results_view import _run_attrs, format_ms
        from .scoring import car_label
        from .pages.views import _recent_stage_times

        club_rows = list(_recent_stage_times())
        source_labels = {'timetrial': 'Timetrial', 'official': 'Official',
                         'event': 'Offline Event', 'lobby': 'Lobby'}
        runs = StageRun.query.filter(StageRun.source_type != 'club', StageRun.time_ms > 0).all()
        usernames = {row.get('driver_username') for row in club_rows if row.get('driver_username')}
        usernames.update(run.username for run in runs if run.username)
        users = {}
        if usernames:
            users = {u.username: u for u in User.query.filter(User.username.in_(list(usernames))).all()}

        # Latest non-club run per (event, driver, flat stage): the damage
        # snapshot source for the tyre-click popup, incl. the previous stage's
        # state as the "starting" baseline for multi-stage runs.
        slot_of = {}
        for run in runs:
            if None in (run.event_id, run.username, run.flat_stage_index):
                continue
            key = (run.event_id, run.username, run.flat_stage_index)
            cur = slot_of.get(key)
            if cur is None or (run.received_at, run.id) > (cur.received_at, cur.id):
                slot_of[key] = run

        rows = []
        for row in club_rows:
            r = dict(row)
            r['event_label'] = row.get('club') or 'Club'
            r['tyres_text'] = _tyres_text(row.get('tyres'))
            r['input_text'] = _input_text(row.get('input'), bool(row.get('vr')), bool(row.get('assists')))
            r['camera_text'] = _camera_text(row.get('camera'))
            rows.append(r)

        for run in runs:
            label = source_labels.get(run.source_type or '')
            if not label or not run.received_at:
                continue
            user = users.get(run.username)
            attrs = _run_attrs(run)
            tyre = attrs.get('tyre')
            tyres = [tyre] if tyre else []
            d = None
            if run.comp_damage_json:
                try:
                    d = json.loads(run.comp_damage_json)
                except Exception:
                    d = None
            d0 = None
            fs = run.flat_stage_index
            if fs is not None and fs > 0:
                prev = slot_of.get((run.event_id, run.username, fs - 1))
                if prev is not None and prev.comp_damage_json:
                    try:
                        d0 = json.loads(prev.comp_damage_json)
                    except Exception:
                        d0 = None
            rows.append({
                'driver': (user.display_name or run.username) if user else run.username,
                'driver_username': run.username,
                'driver_flag': flag_url((user.country or '') if user else ''),
                'club': '',
                'club_id': '',
                'event_label': label,
                'source_type': run.source_type or '',
                'event_id': run.event_id,
                'flat_stage_index': run.flat_stage_index,
                'track_id': run.track_id,
                'track_model_id': run.track_model_id,
                'location_id': run.location_id,
                'car': car_label({'vehicle_id': run.vehicle_id, 'car': ''}),
                'vehicle_id': run.vehicle_id,
                'time_text': format_ms(run.time_ms),
                'at': run.received_at.isoformat(sep=' '),
                'tyres': tyres,
                'tyre_damage': ([{'s': fs or 0, 'd': d, 'd0': d0}] if tyre else []),
                'conditions_label': (STAGE_CONDITIONS_LABELS.get(run.conditions_id, '')
                                     if run.conditions_id else ''),
                'tyres_text': _tyres_text(tyres),
                'spares': None,
                'input': attrs.get('input'),
                'vr': bool(attrs.get('vr')),
                'camera': attrs.get('camera'),
                'assists': bool(attrs.get('assists')),
                'input_text': _input_text(attrs.get('input'), bool(attrs.get('vr')), bool(attrs.get('assists'))),
                'camera_text': _camera_text(attrs.get('camera')),
            })

        from . import _parse_dt

        def _sort_key(row):
            dt = _parse_dt(row.get('at'))
            return (dt.timestamp() if dt else 0, row.get('driver_username') or '')

        rows.sort(key=_sort_key, reverse=True)
        for row in rows:
            _recent_row_links(row)
    except Exception:
        return []
    if limit is None:
        return rows[offset:]
    return rows[offset:offset + limit]


def _sample_recent():
    rows = []
    for row in _STAGE[:5]:
        spares = int(row['spares']) if str(row.get('spares') or '').isdigit() else None
        rows.append({
            'driver': row['driver'],
            'driver_username': '',
            'driver_flag': '',
            'club': 'Test Club',
            'club_id': '',
            'event_label': 'Test Club',
            'car': row['car'],
            'vehicle_id': 0,
            'time_text': row['time'],
            'at': '2026-12-21 12:00:00',
            'tyres': [],
            'tyre_damage': [],
            'conditions_label': '',
            'tyres_text': row.get('tyres') or '—',
            'spares': spares,
            'input': '',
            'vr': False,
            'camera': '',
            'assists': False,
            'input_text': row.get('input') or '—',
            'camera_text': row.get('camera') or '—',
        })
    return rows


def _preview_board_assets(board):
    if not board:
        return board
    for row in board.get('rows') or []:
        url = row.get('driver_url') or ''
        if not url.startswith('/profile/'):
            row['driver_url'] = '/drivers'
        # car_url is already a root path (/vehicles?...) from results_view.
    label_to_class = {}
    for car in A.dr2_all_cars():
        if car.get('class_label') and car.get('class_id') is not None:
            label_to_class.setdefault(car['class_label'], car['class_id'])
    for rnd in board.get('rounds') or []:
        loc = rnd.get('location') or ''
        if loc:
            u = A.dr2_location_url_by_name(loc)
            if u:
                rnd['thumb_url'] = u
        cid = label_to_class.get((rnd.get('car_class') or '').strip())
        if cid is not None:
            u = A.dr2_class_icon(cid, 'small')
            if u:
                rnd['class_thumb_url'] = u
    return board


def _preview_standings_assets(table):
    for row in (table or {}).get('rows') or []:
        url = row.get('driver_url') or ''
        if not url.startswith('/profile/'):
            row['driver_url'] = '/drivers'
    return table


def _sample_club_context(club_id):
    from types import SimpleNamespace

    try:
        from .countries import flag_url
    except Exception:
        def flag_url(country):
            return ''

    s = str(club_id or '')
    idx = 0
    if s.startswith('sample-') and s[7:].isdigit():
        idx = int(s[7:]) % len(_CLUBS)
    elif s.isdigit():
        idx = int(s) % len(_CLUBS)

    src = _CLUBS[idx]
    cid = f'sample-{idx}'
    join_policy = 'approval' if src.get('status') == 'Approval to join' else 'open'
    club = SimpleNamespace(
        id=cid,
        name=src['name'],
        description=src.get('tagline') or '',
        visibility='public',
        join_policy=join_policy,
    )

    members = []
    podiums = {}
    for i, m in enumerate(_MEMBERS):
        user = SimpleNamespace(
            username=m['driver'],
            display_name=m['driver'],
            country='',
        )
        role = {'owner': 'owner', 'admin': 'admin'}.get(m['role'].lower(), 'member')
        members.append(SimpleNamespace(user=user, role=role, member_id=i + 1))
        podiums[m['driver']] = {
            'gold': m.get('gold', 0),
            'silver': m.get('silver', 0),
            'bronze': m.get('bronze', 0),
        }

    tyre_map = {'Soft': [6], 'Med': [7], 'Hard': [8]}
    input_map = {'Wheel': 'wheel', 'KB': 'keyboard'}
    camera_map = {'Hood': 'hood', 'Chase': 'chase'}
    rows = []
    for i, r in enumerate(_STAGE):
        dnf = (r.get('time') == 'DNF')
        pen = 0
        p = str(r.get('penalty') or '')
        if p.startswith('+'):
            try:
                pen = int(float(p[1:].rstrip('s'))) * 1000
            except ValueError:
                pen = 0
        rows.append({
            'pos': i + 1,
            'username': r['driver'],
            'driver_url': '/drivers',
            'flag_url': flag_url(''),
            'vehicle': r.get('car') or '',
            'car_url': '',
            'tyres': tyre_map.get(r.get('tyres'), []),
            'tyre_damage': [],
            'spares': int(r['spares']) if str(r.get('spares', '')).isdigit() else None,
            'input': input_map.get(r.get('input'), ''),
            'vr': False,
            'camera': camera_map.get(r.get('camera'), str(r.get('camera') or '').lower()),
            'assists': False,
            'penalty_ms': pen,
            'time_text': r.get('time') or '',
            'diff_str': '' if dnf or not r.get('diff') or r.get('diff') == '—' else r['diff'],
            'dnf': dnf,
            'splits': None,
        })

    location = A.dr2_location_name(13) or 'Pikes Peak'
    event_id = f'{cid}-event'
    board = {
        'event_id': event_id,
        'round_index': 0,
        'combined': False,
        'mode': 'stage',
        'is_rx': False,
        'split_count': 4,
        'stage_local_index': 0,
        'info': {
            'number': 1,
            'name': 'Sample Stage',
            'track_id': None,
            'length_km': 12.45,
            'weather': 'Dry',
            'service': 'No service',
            'surface_deg': 'Medium',
            'car_class': 'Group N',
            'location': location,
            'hardcore_damage': True,
        },
        'stages_bar': [
            {'label': 'SS1', 'name': 'Sample Stage', 'location': location, 'local_index': 0},
        ],
        'rounds': [
            {
                'index': 0,
                'location': location,
                'thumb_url': A.dr2_location_url(13),
                'car_class': 'Group N',
                'class_thumb_url': '',
                'window_text': 'Fri 18:00 → Sun 22:00 UTC',
                'window_start_iso': None,
                'window_end_iso': None,
                'status': 'ended',
            },
        ],
        'rows': rows,
    }
    selectors = [
        {
            'index': 0,
            'event_id': event_id,
            'name': 'Championship 1',
            'status': 'ended',
            'window_text': 'Fri 18:00 → Sun 22:00 UTC',
            'window_start_iso': None,
            'window_end_iso': None,
        },
    ]
    standings = {
        'rounds': [{'label': 'R1', 'location': ''}, {'label': 'R2', 'location': ''}, {'label': 'R3', 'location': ''}],
        'rows': [
            {
                'pos': int(s['pos']),
                'username': s['driver'],
                'driver_url': '/drivers',
                'flag_url': flag_url(''),
                'vehicle': '',
                'cells': [
                    {'points': int(c) if str(c).isdigit() else 0, 'bonus': 0}
                    for c in s.get('cells', [])
                ],
                'total': int(s.get('total') or 0),
            }
            for s in _STANDINGS
        ],
        'power_stage': False,
    }

    return {
        'club': club,
        'members': members,
        'events': [],
        'championships': [],
        'podiums': podiums,
        'live_event': None,
        'live_ends': '',
        'champ_selectors': selectors,
        'board': board,
        'standings': standings,
        'default_event_id': event_id,
        'default_round_index': 0,
        'default_stage_index': 0,
        'default_champ_index': 0,
        'is_owner': False,
        'is_admin': False,
        'is_member': False,
        'has_pending_request': False,
        'has_pending_invite': False,
        'pending_users': [],
        'pending_invites': [],
        'invite_links': [],
        'previous_event': None,
        'my_drafts': [],
        'visibility': 'public',
        'join_policy': join_policy,
        'sample': True,
    }


def _preview_club_detail_context(club_id):
    try:
        import json
        from datetime import datetime

        from .db import db
        from .models import Club, User, ClubInvite, ChampionshipDraft
        from .clubs import (
            club_invites,
            club_is_visible_to,
            club_join_policy,
            club_role,
            club_visibility,
            get_user_by_name,
            pending_requests,
            user_has_invite,
            user_has_pending_request,
            user_is_admin,
            user_is_member,
            user_is_owner,
        )
        from .events import (
            entries_for_event,
            event_is_active,
            get_all_events,
            get_event,
            sort_events,
        )
        from .results_view import (
            championship_points_table,
            championship_rounds,
            club_podium_counts,
            current_leg_index,
            effective_end,
            event_board,
            event_status,
            mode_label,
            overall_table,
            scoring_label,
            window_text,
        )
        from .scoring import power_stage_enabled
        from .pages.clubs import _latest_club_event
    except Exception:
        return {'status': 'missing'}

    try:
        club = db.session.get(Club, club_id)
        if club is None:
            return {'status': 'missing'}
        user_id = session.get('user_id')
        user = db.session.get(User, user_id) if user_id else None
        if not club_is_visible_to(club, user):
            return {'status': 'forbidden'}

        members = []
        for m in club.members:
            if m.user is not None:
                members.append({
                    'user': m.user,
                    'role': club_role(club, m.user.username),
                    'member_id': m.id,
                })

        events = sort_events([e for e in get_all_events() if e.get('club_id') == club_id])
        live_event = next((e for e in events if event_is_active(e)), None)
        now = _now()

        championships = []
        podium_items = []
        for e in events:
            entries = entries_for_event(e['id'])
            ee = effective_end(e, now)
            championships.append({
                'event': e,
                'mode_label': mode_label(e),
                'scoring_label': scoring_label(e),
                'power_stage': power_stage_enabled(e),
                'status': event_status(e, now),
                'ends_in': ee.isoformat() if ee else '',
                'rounds': championship_rounds(e, now),
                'standings': overall_table(e, entries),
            })
            podium_items.append((e, entries))
        podiums = club_podium_counts(podium_items)

        members.sort(key=lambda x: (
            -podiums.get(x['user'].username, {}).get('gold', 0),
            -podiums.get(x['user'].username, {}).get('silver', 0),
            -podiums.get(x['user'].username, {}).get('bronze', 0),
            x['member_id'],
        ))

        uname = user.username if user else None
        is_admin = user_is_admin(club, uname)
        pending_users = []
        if is_admin:
            for r in pending_requests(club):
                pu = get_user_by_name(r.get('username', ''))
                if pu:
                    pending_users.append({'user': pu, 'requested_at': r.get('requested_at', '')})
        pending_invites = []
        if is_admin:
            for inv in club_invites(club):
                iu = get_user_by_name(inv.get('username', ''))
                if iu:
                    pending_invites.append({'user': iu, 'created_at': inv.get('created_at', '')})
        invite_links = []
        if is_admin:
            for link in ClubInvite.query.filter_by(club_id=club_id).all():
                if link.revoked_at is None:
                    invite_links.append(link)

        previous_event = None
        my_drafts = []
        if is_admin:
            previous_event = _latest_club_event(club_id)
            if uname:
                rows = ChampionshipDraft.query.filter_by(owner=uname).all()
                rows.sort(key=lambda d: d.created_at or now, reverse=True)
                foreign_ids = {d.club_id for d in rows} - {club.id}
                source_names = {}
                if foreign_ids:
                    source_names = {c.id: c.name for c in
                                    Club.query.filter(Club.id.in_(foreign_ids)).all()}
                for d in rows:
                    try:
                        data = json.loads(d.data_json or '{}')
                    except ValueError:
                        data = {}
                    if not isinstance(data, dict):
                        data = {}
                    evs = [ev for ev in (data.get('events') or []) if isinstance(ev, dict)]
                    locs = [ev['location'] for ev in evs if ev.get('location')]
                    label = f'{len(evs)} event' + ('' if len(evs) == 1 else 's')
                    if locs:
                        label += ' — ' + ', '.join(dict.fromkeys(locs))
                    my_drafts.append({
                        'id': d.id,
                        'permanent': bool(d.permanent),
                        'label': label,
                        'created_at': d.created_at.isoformat() if d.created_at else '',
                        'source': source_names.get(d.club_id, '') if d.club_id != club.id else '',
                    })

        live_ends = ''
        if live_event is not None:
            ee = effective_end(live_event, now)
            live_ends = ee.isoformat() if ee else ''

        def _dt(s):
            try:
                return datetime.fromisoformat(s) if s else None
            except ValueError:
                return None

        chrono_rank = {c['event']['id']: i for i, c in enumerate(
            sorted(championships, key=lambda c: (c['event'].get('start_time') or '',
                                                 c['event']['id'])))}

        champ_selectors = []
        for i, c in enumerate(championships):
            rounds = c['rounds']
            start_iso = rounds[0]['window_start_iso'] if rounds else None
            end_iso = rounds[-1]['window_end_iso'] if rounds else None
            champ_selectors.append({
                'index': i,
                'event_id': c['event']['id'],
                'name': f'Championship {chrono_rank[c["event"]["id"]]}',
                'status': c['status'],
                'window_text': window_text(_dt(start_iso), _dt(end_iso)),
                'window_start': _dt(start_iso),
                'window_end': _dt(end_iso),
                'window_start_iso': start_iso,
                'window_end_iso': end_iso,
            })

        def _arg_int(name):
            raw = (request.args.get(name) or '').strip()
            return int(raw) if raw.isdigit() else None

        link_event_id = (request.args.get('event') or '').strip()
        link_round = _arg_int('round')
        link_stage = _arg_int('stage')

        default_event_id = None
        default_round_index = 0
        default_stage_index = 0
        if link_event_id and any(e['id'] == link_event_id for e in events):
            default_event_id = link_event_id
            default_round_index = max(0, link_round) if link_round is not None else 0
            default_stage_index = max(0, link_stage) if link_stage is not None else 0
        elif live_event is not None:
            default_event_id = live_event['id']
            default_round_index = current_leg_index(live_event, now)
        else:
            for c in championships:
                if c['status'] == 'ended':
                    default_event_id = c['event']['id']
                    break
            if default_event_id is None and events:
                default_event_id = events[0]['id']

        board = None
        standings = None
        default_champ_index = 0
        if default_event_id is not None:
            default_event = get_event(default_event_id)
            if default_event is not None:
                board = event_board(default_event, default_round_index, 'stage',
                                    stage_local_index=default_stage_index, now=now)
                if board is not None:
                    _preview_board_assets(board)
                    default_round_index = board['round_index']
                    default_stage_index = board['stage_local_index']
                standings = championship_points_table(
                    default_event, entries_for_event(default_event['id']))
                _preview_standings_assets(standings)
            for i, s in enumerate(champ_selectors):
                if s['event_id'] == default_event_id:
                    default_champ_index = i
                    break

        return {'status': 'ok', 'ctx': {
            'club': club,
            'members': members,
            'events': events,
            'championships': championships,
            'podiums': podiums,
            'live_event': live_event,
            'live_ends': live_ends,
            'champ_selectors': champ_selectors,
            'board': board,
            'standings': standings,
            'default_event_id': default_event_id,
            'default_round_index': default_round_index,
            'default_stage_index': default_stage_index,
            'default_champ_index': default_champ_index,
            'is_owner': user_is_owner(club, uname),
            'is_admin': is_admin,
            'is_member': user_is_member(club, uname),
            'has_pending_request': user_has_pending_request(club, uname),
            'has_pending_invite': user_has_invite(club, uname),
            'pending_users': pending_users,
            'pending_invites': pending_invites,
            'invite_links': invite_links,
            'previous_event': previous_event,
            'my_drafts': my_drafts,
            'visibility': club_visibility(club),
            'join_policy': club_join_policy(club),
            'sample': False,
        }}
    except Exception:
        return {'status': 'missing'}


def _event_context(now):
    club, event = _pick_club_event(now)
    if club is None or event is None:
        return None
    try:
        from .events import entries_for_event
        from .results_view import (mode_label, window_text, leg_windows,
                                   effective_end, championship_points_table,
                                   event_board, format_ms)
    except Exception:
        return None
    try:
        entries = entries_for_event(event['id'])
        pt = championship_points_table(event, entries)
        windows = leg_windows(event)
        start = windows[0][0] if windows else None
        win = window_text(start, effective_end(event, now))

        board = event_board(event, 0, 'stage', 0, now)
        stage_rows = []
        for r in (board.get('rows') or [])[:12]:
            pm = r.get('penalty_ms') or 0
            stage_rows.append({
                'pos': f"{r['pos']:02d}",
                'driver': r.get('username') or '',
                'car': r.get('vehicle') or '',
                'tyres': _tyres_text(r.get('tyres')),
                'spares': r.get('spares'),
                'input': (r.get('input') or '').title() or '—',
                'camera': (r.get('camera') or '').title() or '—',
                'penalty': ('+' + format_ms(pm) if pm else '—'),
                'time': r.get('time_text') or '',
                'diff': r.get('diff_str') or '',
            })
        return {
            'event_name': club.name,
            'mode': mode_label(event),
            'window': win or '—',
            'rounds': _rounds_from_points(pt) or _round_rows(),
            'standings': _points_standings(pt) or _STANDINGS,
            'stage': stage_rows or _STAGE,
            'entries': len(board.get('rows') or []) or len(_STAGE),
        }
    except Exception:
        return None


def _leaderboard_context():
    """Mirror the live /leaderboard view additively for the DR2 preview.

    Selects are catalog-driven (Location/Track/VEHICLES) so they always
    populate; only the board rows + country list depend on the DB, and an
    empty DB simply renders honest "No times yet." states."""
    from .leaderboard import (
        CAMERA_POSITIONS,
        INPUT_METHODS,
        PHYSICS_VALUES,
        best_times_board,
        car_options,
        compound_options,
        distance_board,
        physics_options,
        stage_info,
        stage_options,
    )
    from .scoring import VEHICLES, vehicle_meta
    from dr2server.game_data import (
        SURFACE_DEGRAD_LEVELS,
        VEHICLE_CLASSES,
        Location,
        Track,
        stage_conditions_options_for_location,
    )

    stages = stage_options()
    cars = car_options()

    def _int_arg(name):
        raw = (request.args.get(name) or '').strip()
        return int(raw) if raw.isdigit() else None

    def _float_arg(name, allowed):
        raw = (request.args.get(name) or '').strip()
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if any(abs(v - lvl) < 1e-9 for _, lvl in allowed) else None

    def _bool_arg(name):
        raw = (request.args.get(name) or '').strip()
        if raw == '1':
            return True
        if raw == '0':
            return False
        return None

    def _str_arg(name, allowed):
        raw = (request.args.get(name) or '').strip()
        return raw if raw in allowed else None

    mode = 'distance' if request.args.get('mode') == 'distance' else 'times'
    track = _int_arg('stage')
    car_arg = (request.args.get('car') or '').strip()
    vehicle_id = int(car_arg) if car_arg.isdigit() else None
    car_class_id = None
    vehicle_ids = None
    if car_arg.startswith('class-'):
        tail = car_arg[len('class-'):]
        if tail.isdigit():
            car_class_id = int(tail)
            vehicle_ids = sorted(vid for vid, meta in VEHICLES.items()
                                 if int(meta['class']) == car_class_id)
    conditions = _int_arg('conditions')
    compound = _int_arg('compound')
    physics = _str_arg('physics', set(PHYSICS_VALUES))
    degrad_level = _float_arg('degrad', SURFACE_DEGRAD_LEVELS)
    input_method = _str_arg('input', set(INPUT_METHODS))
    camera = _str_arg('camera', set(CAMERA_POSITIONS))
    vr = _bool_arg('vr')
    assists = _bool_arg('assists')
    hardcore = _bool_arg('hardcore')
    country = (request.args.get('country') or '').strip() or None

    # Two-select location/stage UI: both selects always submit, so a just-picked
    # Location still carries the previous Stage — on that conflict the picked
    # location wins (its first stage is auto-selected).
    _loc_by_name = {l.display_name: l for l in Location}
    loc_sel = None
    raw_loc = (request.args.get('loc') or '').strip()
    if raw_loc.isdigit():
        try:
            loc_sel = Location(int(raw_loc))
        except ValueError:
            loc_sel = None
    track_loc = None
    if track is not None:
        try:
            track_loc = Track(int(track)).location
        except (ValueError, TypeError):
            pass
    if track_loc is not None and loc_sel is not None and track_loc is not loc_sel:
        track = None
    if track is not None and track_loc is not None:
        loc_sel = track_loc
    elif loc_sel is not None:
        opts = next((o for n, o in stages if _loc_by_name.get(n) is loc_sel), [])
        track = opts[0][0] if opts else None
    if track is None and stages:
        track = stages[0][1][0][0]

    try:
        cur_loc = Track(int(track)).location if track is not None else None
    except (ValueError, TypeError):
        cur_loc = None

    rally_locs, rx_locs, stage_opts = [], [], []
    for name, opts in stages:
        l = _loc_by_name.get(name)
        if l is None:
            continue
        (rx_locs if l.discipline == 'rallycross' else rally_locs).append((int(l), name))
        if cur_loc is not None and l is cur_loc:
            stage_opts = opts
    loc_groups = [('Rally', rally_locs), ('Rallycross', rx_locs)]

    conditions_options = []
    if track is not None:
        try:
            conditions_options = stage_conditions_options_for_location(
                Track(int(track)).location)
        except (ValueError, TypeError):
            conditions_options = []
    if conditions is not None and \
            conditions not in {cid for cid, _ in conditions_options}:
        conditions = None

    board = {}
    try:
        if mode == 'times' and track is not None:
            board = best_times_board(
                track, vehicle_id, vehicle_ids=vehicle_ids, conditions=conditions,
                compound=compound, physics=physics, degrad_level=degrad_level,
                input_method=input_method, camera=camera, vr=vr, assists=assists,
                hardcore=hardcore, country=country)
        elif mode == 'distance':
            board = distance_board(
                vehicle_id, vehicle_ids=vehicle_ids, degrad_level=degrad_level,
                input_method=input_method, camera=camera, vr=vr, assists=assists,
                hardcore=hardcore, country=country)
    except Exception:
        board = {}

    # Vehicle names link to the car preview with that car pre-selected (catalog
    # ids only). Club rows deep-link to the producing club's board — the club
    # page honors the event/round/stage query args on load.
    label_to_class = {label: int(cid) for cid, label in VEHICLE_CLASSES.items()}
    for row in board.get('rows', []):
        vid = row.get('vehicle_id')
        row['car_url'] = url_for('preview.vehicles', vehicle=vid) if vid in VEHICLES else ''
        cid = int(VEHICLES[vid]['class']) if vid in VEHICLES \
            else label_to_class.get((row.get('car_class') or '').strip())
        row['class_thumb_url'] = A.dr2_class_icon(cid, 'small') if cid is not None else ''
        if row.get('source_club_id') and row.get('source_event_id'):
            row['source_url'] = url_for(
                'preview.club', club_id=row['source_club_id'],
                event=row['source_event_id'], round=row['source_round'],
                stage=row['source_stage'])
        else:
            row['source_url'] = ''

    board.setdefault('split_count', 0)
    board.setdefault('split_word', 'Split')
    board.setdefault('is_rx', False)
    board.setdefault('show_physics', False)

    car_name, car_class = ('', '')
    if vehicle_id is not None and vehicle_id in VEHICLES:
        car_name, car_class = vehicle_meta(vehicle_id)
    elif car_class_id is not None:
        car_name = VEHICLE_CLASSES.get(car_class_id, f'Class {car_class_id}')

    try:
        from .models import User
        countries = sorted({u.country for u in User.query.all() if u.country})
    except Exception:
        countries = []

    return {
        'mode': mode,
        'loc_groups': loc_groups,
        'cur_loc': int(cur_loc) if cur_loc is not None else None,
        'stage_opts': stage_opts,
        'cars': cars,
        'class_ids': {label: int(cid) for cid, label in VEHICLE_CLASSES.items()},
        'track': track,
        'vehicle_id': vehicle_id,
        'car_class_id': car_class_id,
        'stage_info': stage_info(track) if track else {},
        'car_name': car_name,
        'car_class': car_class,
        'conditions_options': conditions_options,
        'filters_active': any(v is not None for v in (
            conditions, compound, physics, degrad_level, input_method, camera,
            vr, assists, hardcore, country)),
        'compound_opts': compound_options(),
        'physics_options': physics_options(),
        'degrad_options': SURFACE_DEGRAD_LEVELS,
        'camera_options': CAMERA_POSITIONS,
        'input_options': INPUT_METHODS,
        'country_options': countries,
        'sel_conditions': conditions,
        'sel_compound': compound,
        'sel_physics': physics,
        'sel_degrad': degrad_level,
        'sel_input': input_method,
        'sel_camera': camera,
        'sel_vr': vr,
        'sel_assists': assists,
        'sel_hardcore': hardcore,
        'sel_country': country,
        **board,
    }


def _account_age(created_at):
    """Human account age for the drivers table: 'today', '4 days',
    '4 months, 2 days' (30-day months; zero remainders omitted)."""
    if not created_at:
        return '—'
    from .models import utcnow
    days = max((utcnow() - created_at).days, 0)
    if days < 1:
        return 'today'
    if days < 30:
        return f'{days} day' + ('s' if days != 1 else '')
    months, rem = divmod(days, 30)
    label = f'{months} month' + ('s' if months != 1 else '')
    if rem == 0:
        return label
    return f'{label}, {rem} day' + ('s' if rem != 1 else '')


def _drivers_context():
    try:
        from .db import db
        from .models import StageRun, User
        from .countries import flag_url
        from sqlalchemy import func
        agg = (db.session.query(StageRun.username, func.count(StageRun.id),
                                func.sum(StageRun.distance_m))
               .group_by(StageRun.username).all())
        finished = dict(db.session.query(StageRun.username, func.count(StageRun.id))
                        .filter(StageRun.player_finished.is_(True))
                        .group_by(StageRun.username).all())
    except Exception:
        return None
    users = {u.username: u for u in User.query.all()}
    stats = {username: (stages, dist_m) for username, stages, dist_m in agg}
    for username in users:
        stats.setdefault(username, (0, 0))
    data = []
    for username, (stages, dist_m) in stats.items():
        m = int(dist_m or 0)
        if username not in users and m <= 0:
            continue
        u = users.get(username)
        n = int(stages)
        done = int(finished.get(username, 0))
        data.append({
            'username': username,
            'driver': (u.display_name or username) if u else username,
            'flag_url': flag_url((u.country or '') if u else ''),
            'stages': n,
            'completed': done,
            # Same definition as the profile page's pct_completed.
            'pct': round(done / n * 100) if n else None,
            'age': _account_age(u.created_at if u else None),
            '_m': m,
        })
    data.sort(key=lambda r: (-r['_m'], r['driver']))
    for r in data:
        r['distance'] = f"{r.pop('_m') / 1000:,.1f} km"
    return {'drivers': data, 'total': len(users)}


def _drive_icon_url(specs: dict) -> str:
    drive = str(specs.get('drivetrain') or '').lower()
    engine = str(specs.get('engine_placement') or '').lower()
    if not drive:
        return ''
    rear_engine = engine in {'mid', 'rear'}
    if drive == '4wd':
        name = ('icon_drive_type_4wd_re.png' if rear_engine
                else 'icon_drive_type_4wd.png')
    elif drive == 'front':
        name = 'icon_drive_type_fwd.png'
    elif drive == 'rear':
        name = ('icon_drive_type_rwd_re.png' if rear_engine
                else 'icon_drive_type_rwd.png')
    else:
        return ''
    return url_for('static', filename=f'dr2/tracao/{name}')


def _car_payload(vid: int) -> dict:
    """Per-car page data with the staged DR2 image/icon swapped in (preview-only)."""
    from .pages.views import _car_page_data

    d = _car_page_data(int(vid))
    for row in d.get('distance') or []:
        row['driver_url'] = (url_for('preview.profile', username=row['username'])
                             if row.get('username') else url_for('preview.drivers'))
    d['image_url'] = A.dr2_car_url(d['vehicle_id']) or d['image_url']
    d['class_icon'] = (A.dr2_class_icon(d['class_id'])
                        if d.get('class_id') is not None else '')
    d['drive_icon'] = _drive_icon_url(d.get('specs') or {})
    d['liveries'] = A.dr2_liveries(d['vehicle_id'])
    return d


def _vehicles_context():
    from .leaderboard import car_options

    groups = car_options()
    ids = {str(vid) for _, opts in groups for vid, _ in opts}
    first = next((str(vid) for _, opts in groups for vid, _ in opts), '')

    sel = request.args.get('vehicle') or request.args.get('car') or ''
    if not sel or str(sel) not in ids:
        sel = first

    data = _car_payload(int(sel)) if sel else {}
    return {'groups': groups, 'selected': sel, 'data': data,
            'total': len(ids), 'class_count': len(groups)}


# ── Routes ───────────────────────────────────────────────
# The DR2-kit site owns the root paths (the legacy dark-rally design moved
# under /old with its blueprint prefix). Old /preview/* URLs keep working via
# the 301 catch-all at the bottom of this file.

@preview_bp.get('/')
def home():
    ctx = _home_context(_now())
    return render_template('dr2_home.html', **ctx)


@preview_bp.get('/api/home/recent-times')
def recent_times():
    try:
        offset = max(0, int(request.args.get('offset', 0)))
        limit = min(100, max(1, int(request.args.get('limit', 25))))
    except ValueError:
        return jsonify({'ok': False, 'error': 'bad query'}), 400
    from . import _parse_dt, _timeago

    rows = []
    for row in _preview_recent_times(offset, limit):
        dt = _parse_dt(row.get('at'))
        rows.append({
            'driver': row.get('driver') or '',
            'driver_url': row.get('driver_url') or '',
            'driver_flag': row.get('driver_flag') or '',
            'event_label': row.get('event_label') or row.get('club') or '',
            'event_url': row.get('event_url') or '',
            'car': row.get('car') or '',
            'vehicle_url': row.get('vehicle_url') or '',
            'class_thumb_url': row.get('class_thumb_url') or '',
            'tyres': row.get('tyres') or [],
            'tyre_damage': row.get('tyre_damage') or [],
            'conditions_label': row.get('conditions_label') or '',
            'tyres_text': row.get('tyres_text') or '—',
            'spares': row.get('spares'),
            'input': row.get('input') or '',
            'vr': bool(row.get('vr')),
            'camera': row.get('camera') or '',
            'assists': bool(row.get('assists')),
            'input_text': row.get('input_text') or '—',
            'camera_text': row.get('camera_text') or '—',
            'time_text': row.get('time_text') or '',
            'at': row.get('at') or '',
            'at_text': _timeago(dt) if dt else '',
        })
    return jsonify({'ok': True, 'rows': rows})


def _local_next(nxt: str) -> str | None:
    """Validate a post-login ``next`` (local path only, subpath prefix restored)."""
    if not nxt.startswith('/') or nxt.startswith('//') or '://' in nxt:
        return None
    root = request.script_root.rstrip('/')
    if root and nxt != root and not nxt.startswith(root + '/'):
        nxt = root + nxt
    return nxt


@preview_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        from .auth import check_password
        from .db import db
        from .models import User
        from .ratelimit import limiter

        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        nxt = _local_next(request.args.get('next') or '')
        home = url_for('preview.home')

        def _fail():
            return render_template('dr2_login.html', next=nxt or home)

        ip = request.remote_addr or '?'
        login_max = current_app.config['RATE_LIMIT_LOGIN_MAX']
        login_window = current_app.config['RATE_LIMIT_LOGIN_WINDOW_S']
        if not limiter.hit(f'login:ip:{ip}', login_max, login_window):
            flash('Too many login attempts — please wait a few minutes.', 'error')
            return _fail()
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first()
        if (user is not None
                and not limiter.hit(f'login:user:{username.lower()}', login_max, login_window)):
            flash('Too many login attempts — please wait a few minutes.', 'error')
            return _fail()
        if user is None or not check_password(password, user):
            flash('Invalid username or password.', 'error')
            return _fail()
        db.session.commit()  # persist any legacy password-hash upgrade
        session['user_id'] = user.id
        return redirect(nxt or home)
    return render_template('dr2_login.html', next=request.args.get('next') or url_for('preview.home'))


@preview_bp.route('/forgot_password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        from .auth import send_email
        from .db import db
        from .models import User, utcnow
        from .ratelimit import limiter
        from .pages.views import _reset_link

        email = (request.form.get('email') or '').strip().lower()
        ip = request.remote_addr or '?'
        forgot_max = current_app.config['RATE_LIMIT_FORGOT_MAX']
        forgot_window = current_app.config['RATE_LIMIT_FORGOT_WINDOW_S']
        if not limiter.hit(f'forgot:ip:{ip}', forgot_max, forgot_window) \
                or not limiter.hit(f'forgot:email:{email}', forgot_max, forgot_window):
            flash('Too many reset requests — please try again later.', 'info')
            return redirect(url_for('preview.login'))
        user = User.query.filter_by(email=email).first()
        if user is not None:
            import secrets

            user.reset_token = secrets.token_urlsafe(32)
            user.reset_token_created_at = utcnow()
            db.session.commit()
            send_email(
                user.email,
                'Reset your DR3 password',
                f"Reset your password here:\n\n{_reset_link(user)}\n",
            )
        flash('If that address is registered, a reset link has been sent.', 'info')
        return redirect(url_for('preview.login'))
    return render_template('dr2_forgot_password.html')


@preview_bp.post('/logout')
def logout():
    session.clear()
    return redirect(url_for('preview.home'))


@preview_bp.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        import re

        from sqlalchemy.exc import IntegrityError

        from .auth import create_user, send_email
        from .clubs import auto_join_club
        from .db import db
        from .models import User
        from .ratelimit import limiter
        from .pages.views import _USERNAME_RE, _verify_link

        username = (request.form.get('username') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        confirm = request.form.get('confirm') or ''
        display_name = (request.form.get('display_name') or '').strip() or username
        country = (request.form.get('country') or '').strip()

        def _again():
            return render_template(
                'dr2_register.html',
                username=username,
                email=email,
                display_name=display_name,
                country=country,
            )

        if not limiter.hit(
                f'register:ip:{request.remote_addr or "?"}',
                current_app.config['RATE_LIMIT_REGISTER_MAX'],
                current_app.config['RATE_LIMIT_REGISTER_WINDOW_S']):
            flash('Too many registrations from your connection — please try again later.', 'error')
            return _again()

        errors = []
        if not _USERNAME_RE.match(username):
            errors.append('Username must be 3-32 characters: letters, numbers, underscore.')
        if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            errors.append('Enter a valid email address.')
        if len(password) < 8:
            errors.append('Password must be at least 8 characters.')
        if password != confirm:
            errors.append('Passwords do not match.')
        if User.query.filter(db.func.lower(User.username) == username.lower()).first():
            errors.append('That username is taken.')

        if errors:
            for error in errors:
                flash(error, 'error')
            return _again()

        try:
            user = create_user(username, email, password, display_name=display_name, country=country)
        except IntegrityError:
            db.session.rollback()
            flash('Unable to create an account with that username or email.', 'error')
            return _again()
        auto_club = auto_join_club(user)
        send_email(
            user.email,
            'Verify your DR3 account',
            f"Hi {user.display_name},\n\n"
            f"Confirm your email to activate your account:\n\n{_verify_link(user)}\n",
        )
        if auto_club is not None:
            flash(f"Account created — you're now a member of {auto_club.name}. "
                  'Check your inbox to verify your email.', 'info')
        else:
            flash('Account created. Check your inbox to verify your email.', 'info')
        return redirect(url_for('preview.login'))
    return render_template('dr2_register.html')


@preview_bp.get('/clubs')
def clubs():
    now = _now()
    ctx = _preview_clubs_context(now)
    if ctx is None:
        # Empty local DB — fall back to sample fixtures so the preview renders.
        active_only = request.args.get('active') == '1'
        query = (request.args.get('q') or '').strip()
        base = _CLUBS
        if query:
            ql = query.lower()
            base = [c for c in base
                    if ql in c['name'].lower()
                    or ql in (c.get('tagline') or '').lower()]
        clubs_out = [] if active_only else [
            {'id': f'sample-{i}', 'name': c['name'],
             'description': c.get('tagline') or '',
             'owner_name': c.get('owner') or '',
             'members': c['members'], 'join_policy': 'open'}
            for i, c in enumerate(base)
        ]
        ctx = {'clubs': clubs_out, 'query': query,
               'logged_in': bool(session.get('user_id')),
               'event_by_club': {}, 'active': active_only, 'tiles': [], 'roles': {}}
    return render_template('dr2_clubs.html', **ctx)


@preview_bp.get('/club')
def club_index():
    """Bare club detail — bounce to the first visible club (or sample-0)."""
    try:
        from .db import db
        from .models import Club, User
        from .clubs import club_is_visible_to
        user = db.session.get(User, session.get('user_id')) if session.get('user_id') else None
        clubs = [c for c in Club.query.all() if club_is_visible_to(c, user)]
        if clubs:
            return redirect(url_for('preview.club', club_id=clubs[0].id))
    except Exception:
        pass
    return redirect(url_for('preview.club', club_id='sample-0'))


@preview_bp.get('/club/<path:club_id>')
def club(club_id):
    out = _preview_club_detail_context(club_id)
    if out.get('status') == 'ok':
        return render_template('dr2_club.html', **out['ctx'])
    return render_template('dr2_club.html', **_sample_club_context(club_id))


@preview_bp.get('/club/<path:club_id>/event-board')
def club_event_board(club_id):
    """Preview twin of the live event-board JSON (driver/car links point at
    the preview pages). Query args mirror the live endpoint."""
    try:
        from .db import db
        from .models import Club, User
        from .clubs import club_is_visible_to
        from .events import get_event
        from .results_view import event_board
    except Exception:
        abort(404)
    club = db.session.get(Club, club_id)
    if club is None:
        abort(404)
    user_id = session.get('user_id')
    user = db.session.get(User, user_id) if user_id else None
    if not club_is_visible_to(club, user):
        abort(404)

    event_id = request.args.get('event', '')
    event = get_event(event_id) if event_id else None
    if event is None or event.get('club_id') != club_id:
        abort(404)

    try:
        round_index = int(request.args.get('round', '0'))
    except ValueError:
        round_index = 0
    mode = request.args.get('mode', 'overall')
    if mode not in ('overall', 'stage'):
        mode = 'overall'
    try:
        stage_local_index = int(request.args.get('stage', '0'))
    except ValueError:
        stage_local_index = 0

    board = event_board(event, round_index, mode, stage_local_index)
    if board is None:
        return jsonify({'rows': []})
    _preview_board_assets(board)
    return jsonify(board)


@preview_bp.get('/club/<path:club_id>/championship-standings')
def club_championship_standings(club_id):
    """Preview twin of the live championship-standings JSON."""
    try:
        from .db import db
        from .models import Club, User
        from .clubs import club_is_visible_to
        from .events import entries_for_event, get_event
        from .results_view import championship_points_table
    except Exception:
        abort(404)
    club = db.session.get(Club, club_id)
    if club is None:
        abort(404)
    user_id = session.get('user_id')
    user = db.session.get(User, user_id) if user_id else None
    if not club_is_visible_to(club, user):
        abort(404)

    event_id = request.args.get('event', '')
    event = get_event(event_id) if event_id else None
    if event is None or event.get('club_id') != club_id:
        abort(404)

    table = championship_points_table(event, entries_for_event(event['id']))
    _preview_standings_assets(table)
    return jsonify(table)


# ── Championship builder (preview twin of the live clubs.championship_* flow) ──
# Mirrors the live builder 1:1 (same helpers, same validation, same side
# effects — drafts and events are real, admin-gated rows) so the DR2 restyle
# can be reviewed against the actual flow.

def _preview_champ_admin(f):
    """Login + verified-email + club-admin gate for the preview builder."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = _preview_current_user()
        if user is None:
            return redirect(url_for('preview.login', next=request.script_root + request.path))
        from .clubs import user_is_admin
        from .db import db
        from .models import Club

        club = db.session.get(Club, kwargs['club_id'])
        if club is None:
            abort(404)
        if not user.email_verified:
            flash('Please verify your email before managing championships.', 'warning')
            return redirect(url_for('preview.account'))
        if not user_is_admin(club, user.username):
            abort(403)
        g.preview_user = user
        g.preview_club = club
        return f(*args, **kwargs)
    return wrapper


def _preview_require_draft(club_id: str, draft_id: str) -> dict:
    from .clubs import get_draft

    draft = get_draft(draft_id)
    if not draft or draft.get('club_id') != club_id:
        abort(404)
    return draft


@preview_bp.route('/club/<path:club_id>/championship/new', methods=['GET'])
@_preview_champ_admin
def champ_new(club_id):
    from .leaderboard import physics_options
    from .scoring import SCORING_WRC
    from .tables import (CHAMP_MODES, CHAMP_MODE_SEASON, MAX_CHAMP_EVENTS,
                         MAX_STAGES_PER_EVENT)

    club = g.preview_club
    mode = (request.args.get('mode') or CHAMP_MODE_SEASON).strip().lower()
    if mode not in CHAMP_MODES:
        mode = CHAMP_MODE_SEASON
    return render_template(
        'dr2_championship_new.html', club=club, mode=mode,
        scoring=SCORING_WRC, power_stage=False,
        physics_options=physics_options(),
        default_events=3, default_stages=5,
        max_events=MAX_CHAMP_EVENTS, max_stages=MAX_STAGES_PER_EVENT)


@preview_bp.route('/club/<path:club_id>/championship/new', methods=['POST'])
@_preview_champ_admin
def champ_generate(club_id):
    import secrets

    from .clubs import save_draft
    from .lo_api import PHYSICS_VALUES
    from .scoring import SCORING_SYSTEMS, SCORING_WRC
    from .tables import (CHAMP_MODES, CHAMP_MODE_SEASON, DEFAULT_CHAMP_SETTINGS,
                         MAX_CHAMP_EVENTS, MAX_STAGES_PER_EVENT,
                         random_championship_events, to_int_or_zero)

    club = g.preview_club
    user = g.preview_user
    num_events = to_int_or_zero(request.form.get('num_events'))
    num_stages = to_int_or_zero(request.form.get('num_stages'))
    mode = (request.form.get('mode') or CHAMP_MODE_SEASON).strip().lower()
    if mode not in CHAMP_MODES:
        mode = CHAMP_MODE_SEASON
    scoring = (request.form.get('scoring') or SCORING_WRC).strip().lower()
    if scoring not in SCORING_SYSTEMS:
        scoring = SCORING_WRC
    power_stage = request.form.get('power_stage') == '1'
    selected_physics = set(request.form.getlist('physics'))
    physics = [v for v in PHYSICS_VALUES if v in selected_physics]
    errors = []
    if not (1 <= num_events <= MAX_CHAMP_EVENTS):
        errors.append(f'Number of events must be between 1 and {MAX_CHAMP_EVENTS}.')
    if not (1 <= num_stages <= MAX_STAGES_PER_EVENT):
        errors.append(f'Number of stages must be between 1 and {MAX_STAGES_PER_EVENT}.')
    if not physics:
        errors.append('Select at least one physics model.')
    if errors:
        for e in errors:
            flash(e, 'error')
        return redirect(url_for('preview.champ_new', club_id=club.id))

    settings = dict(DEFAULT_CHAMP_SETTINGS)
    settings['scoring'] = scoring
    settings['power_stage'] = power_stage
    settings['physics'] = [] if len(physics) == len(PHYSICS_VALUES) else physics
    draft = {
        'id': f'champ-draft-{secrets.token_hex(4)}',
        'club_id': club.id,
        'owner': user.username,
        'mode': mode,
        'start_at': '',
        'settings': settings,
        'events': random_championship_events(num_events, num_stages),
    }
    save_draft(draft)
    return redirect(url_for('preview.champ_edit', club_id=club.id, draft_id=draft['id']))


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>', methods=['GET'])
@_preview_champ_admin
def champ_edit(club_id, draft_id):
    from .pages.clubs import _championship_edit_context

    club = g.preview_club
    draft = _preview_require_draft(club_id, draft_id)
    return render_template('dr2_championship_edit.html', **_championship_edit_context(club, draft))


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>', methods=['POST'])
@_preview_champ_admin
def champ_action(club_id, draft_id):
    from .clubs import save_draft
    from .tables import (CHAMP_MODE_MULTI, MAX_CHAMP_EVENTS, MAX_STAGES_PER_EVENT,
                         blank_event, blank_stage, parse_championship_form, to_int_or_zero)

    club = g.preview_club
    draft = _preview_require_draft(club_id, draft_id)

    # Always persist the whole editor form first so nothing is lost on a bounce.
    parsed = parse_championship_form(request.form)
    draft['events'] = parsed['events'] or [blank_event()]

    action = request.form.get('action', 'save')
    anchor = ''
    if action == 'add_event':
        if len(draft['events']) < MAX_CHAMP_EVENTS:
            draft['events'].append(blank_event(1))
            anchor = f'#event-{len(draft["events"]) - 1}'
        else:
            flash(f'A championship can have at most {MAX_CHAMP_EVENTS} events.', 'error')
    elif action.startswith('delete_event:'):
        i = to_int_or_zero(action.split(':', 1)[1])
        if len(draft['events']) > 1 and 0 <= i < len(draft['events']):
            draft['events'].pop(i)
    elif action.startswith('add_stage:'):
        i = to_int_or_zero(action.split(':', 1)[1])
        if 0 <= i < len(draft['events']):
            stages_i = draft['events'][i]['stages']
            if len(stages_i) < MAX_STAGES_PER_EVENT:
                stages_i.append(blank_stage(len(stages_i)))
            else:
                flash(f'An event can have at most {MAX_STAGES_PER_EVENT} stages.', 'error')
            anchor = f'#event-{i}'
    elif action.startswith('delete_stage:'):
        parts = action.split(':')
        i = to_int_or_zero(parts[1]) if len(parts) > 1 else 0
        j = to_int_or_zero(parts[2]) if len(parts) > 2 else 0
        if 0 <= i < len(draft['events']):
            st = draft['events'][i]['stages']
            if len(st) > 1 and 0 <= j < len(st):
                st.pop(j)
            anchor = f'#event-{i}'

    # Multi-Location Rally: only the first event carries a duration (the
    # shared window), so zero out any later-event durations — the editor form
    # doesn't even render them, and a stale value would inflate the total.
    # Likewise only the first event's vehicle class select is rendered; later
    # rallies inherit it (car damage/tyre state carry over between events).
    if draft.get('mode', CHAMP_MODE_MULTI) == CHAMP_MODE_MULTI:
        first_class = draft['events'][0].get('car_class') or ''
        for ev in draft['events'][1:]:
            ev['duration'] = {'days': 0, 'hours': 0, 'mins': 0}
            ev['car_class'] = first_class

    save_draft(draft)
    if action == 'preview':
        return redirect(url_for('preview.champ_preview', club_id=club.id, draft_id=draft_id))
    return redirect(url_for('preview.champ_edit', club_id=club.id, draft_id=draft_id) + anchor)


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>/preview', methods=['GET'])
@_preview_champ_admin
def champ_preview(club_id, draft_id):
    from datetime import datetime, timedelta

    from .clubs import club_busy_until
    from .leaderboard import PHYSICS_LABELS
    from .lo_api import PHYSICS_VALUES
    from .pages.clubs import _offset_label, countdown_text
    from .scoring import SCORING_SYSTEMS, SCORING_WRC, duration_label
    from .tables import (CHAMP_MODE_MULTI, CHAMP_MODE_SEASON, RX_LOCATIONS,
                         TYRE_COMPOUNDS, TYRE_COMPOUND_IDS, championship_duration,
                         leg_duration)

    club = g.preview_club
    draft = _preview_require_draft(club_id, draft_id)
    mode = draft.get('mode') or CHAMP_MODE_MULTI
    rows = []
    offset = timedelta(0)
    has_rx = False
    for ev in draft.get('events', []):
        d = leg_duration(ev)
        pool_text = ', '.join(f'{cid} {lbl}'
                              for cid, lbl, _f in TYRE_COMPOUNDS
                              if cid in (ev.get('tyre_compounds') or [])) or 'default'
        td = ev.get('tyre_default') or {}
        td_bits = [f'{axis} {td[axis]}' for axis in ('dry', 'wet')
                   if td.get(axis) in TYRE_COMPOUND_IDS]
        row = {
            'location': ev.get('location') or '(none)',
            'stages': len(ev.get('stages', [])),
            'car_class': ev.get('car_class') or '',
            'duration_label': duration_label(ev.get('duration', {})),
            # Per-rally allowed compounds + default dry/wet tyres (LO tyre
            # rules): empty pool / blank default = the game's defaults for
            # the location.
            'tyres': pool_text + (f' · default {" / ".join(td_bits)}'
                                  if td_bits else ''),
        }
        if ev.get('location') in RX_LOCATIONS:
            has_rx = True
            row['rx'] = True
            laps = ev.get('rx_laps')
            row['laps'] = str(laps) if laps else 'default'
        if mode == CHAMP_MODE_SEASON:
            row['window'] = f'{_offset_label(offset)} → {_offset_label(offset + d)}'
        rows.append(row)
        offset += d
    total = championship_duration(draft.get('events', []))
    now = _now()
    busy_until = club_busy_until(club.id, now)
    earliest = max(now, busy_until) if busy_until else now
    start_ref = earliest
    if draft.get('start_at'):
        try:
            start_ref = datetime.fromisoformat(draft['start_at'])
        except ValueError:
            start_ref = earliest
    end_display = ''
    if total.total_seconds() > 0:
        end_display = (start_ref + total).strftime('%a %d %b %Y, %H:%M')
    dsettings = draft.get('settings') or {}
    scoring = dsettings.get('scoring')
    if scoring not in SCORING_SYSTEMS:
        scoring = SCORING_WRC
    physics = [p for p in (dsettings.get('physics') or []) if p in PHYSICS_VALUES]
    physics_text = ', '.join(PHYSICS_LABELS[p] for p in physics) if physics else 'all models'
    return render_template(
        'dr2_championship_preview.html', club=club, draft=draft, mode=mode,
        scoring=scoring, power_stage=bool(dsettings.get('power_stage', False)),
        physics_text=physics_text, tyre_compounds=TYRE_COMPOUNDS,
        summary_rows=rows, has_rx=has_rx, end_display=end_display,
        total_label=duration_label({
            'days': total.days,
            'hours': total.seconds // 3600,
            'mins': (total.seconds % 3600) // 60,
        }),
        total_seconds=int(total.total_seconds()),
        busy_for=countdown_text(busy_until.isoformat()) if busy_until else '',
        min_iso=earliest.strftime('%Y-%m-%dT%H:%M'),
        min_epoch=int(earliest.timestamp()),
        start_epoch=int(start_ref.timestamp()),
    )


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>/submit', methods=['POST'])
@_preview_champ_admin
def champ_submit(club_id, draft_id):
    import json
    import secrets
    from datetime import timedelta

    from .clubs import club_event_conflict, delete_draft, save_draft
    from .db import db
    from .lo_api import PHYSICS_VALUES
    from .models import Event, utcnow
    from .pages.clubs import _parse_start, countdown_text
    from .scoring import SCORING_SYSTEMS, SCORING_WRC
    from .tables import (CHAMP_MODE_MULTI, CHAMP_MODES, LOCATION_SURFACE,
                         MAX_CHAMP_DURATION, RX_LOCATIONS, TYRE_COMPOUND_IDS,
                         bucket_for_duration, championship_duration,
                         enrich_stage, validate_championship)

    club = g.preview_club
    draft = _preview_require_draft(club_id, draft_id)

    mode = (draft.get('mode') or CHAMP_MODE_MULTI).strip().lower()
    if mode not in CHAMP_MODES:
        mode = CHAMP_MODE_MULTI
    draft['mode'] = mode

    # No separate championship name: the club is the identity, so the event
    # carries the club's name (shown on the site and as the in-game challenge).
    name = club.name
    start_at, start_dt_parsed = _parse_start(request.form)
    dsettings = draft.get('settings') or {}
    scoring = dsettings.get('scoring')
    if scoring not in SCORING_SYSTEMS:
        scoring = SCORING_WRC
    settings = {
        'hardcore_damage': request.form.get('adv_hardcore_damage') == '1',
        'unexpected_moments': request.form.get('adv_unexpected_moments') == '1',
        'force_cockpit_camera': request.form.get('adv_force_cockpit') == '1',
        'allow_assists': request.form.get('adv_allow_assists') == '1',
        'mode': mode,
        'scoring': scoring,
        'power_stage': bool(dsettings.get('power_stage', False)),
        'physics': [p for p in (dsettings.get('physics') or []) if p in PHYSICS_VALUES],
        # LO tyre rules (dr3_club_tyre_setup_rules_2026-12-28): tuning False =
        # locked.  Both tyre picks (allowed compounds + default dry/wet) moved
        # to the per-event Tyres section — stored per leg below; this empty
        # dict stays as the serving fallback for legacy legs.
        'tyre_default': {},
        'tuning': request.form.get('adv_lock_tuning') != '1',
    }
    draft['start_at'] = start_at
    draft['settings'] = settings
    save_draft(draft)

    events = draft.get('events', [])
    if mode == CHAMP_MODE_MULTI:
        first_class = events[0].get('car_class') or '' if events else ''
        for ev in events[1:]:
            ev['duration'] = {'days': 0, 'hours': 0, 'mins': 0}
            ev['car_class'] = first_class
    errors = validate_championship(events, mode=mode)

    now = utcnow()
    start_dt = start_dt_parsed or now
    if start_dt_parsed is None and start_at:
        errors.append('Invalid start date/time.')
    if start_dt < now - timedelta(minutes=5):
        errors.append('Start time cannot be in the past.')
    total = championship_duration(events)
    if total.total_seconds() <= 0:
        errors.append('Total championship duration must be greater than zero.')
    if total > MAX_CHAMP_DURATION:
        errors.append('Total championship duration is too long.')

    # One championship per club at a time: the game has a single event cursor
    # per club, so an overlapping one would be unreachable in game.
    if total.total_seconds() > 0:
        clash = club_event_conflict(club.id, start_dt, start_dt + total)
        if clash:
            errors.append(
                f'"{clash.get("name", "Another event")}" is running in this club '
                f'until {countdown_text(clash.get("end_time") or "")}. The game only '
                'shows one championship per club, so start this one after that.')

    if errors:
        for e in errors:
            flash(e, 'error')
        return redirect(url_for('preview.champ_preview', club_id=club.id, draft_id=draft_id))

    end_dt = start_dt + total
    v2_events = []
    for ev in events:
        leg = {
            'location': ev['location'],
            'car_class': ev['car_class'],
            'surface': LOCATION_SURFACE.get(ev['location'], 'Gravel'),
            'duration': ev.get('duration', {}),
            # Rallycross lap option: stored per event; the game server applies
            # it to every stage of the leg. Stripped for rally locations so a
            # stale form value can never leak into the served shape.
            'rx_laps': ev.get('rx_laps') if ev['location'] in RX_LOCATIONS else None,
            # Per-leg allowed tyre compounds (LO): [] = no restriction (the
            # game's default tyres for the location); the dispatcher emits the
            # key only when the pool is non-empty.
            'tyre_compounds': [c for c in (ev.get('tyre_compounds') or [])
                               if c in TYRE_COMPOUND_IDS],
            # Per-leg default dry/wet tyres (LO): empty dict = game defaults
            # (the dispatcher emits the key only when a leg restricts it);
            # invalid/blank picks are dropped like the compound pool.
            'tyre_default': {k: c for k, c in (
                ('dry', (ev.get('tyre_default') or {}).get('dry')),
                ('wet', (ev.get('tyre_default') or {}).get('wet')),
            ) if isinstance(c, int) and c in TYRE_COMPOUND_IDS},
            'stages': [enrich_stage(ev['location'], s) for s in ev.get('stages', [])],
        }
        v2_events.append(leg)
    first = v2_events[0]
    event = Event(
        id=f'evt-{secrets.token_hex(4)}',
        schema_version=2,
        name=name,
        type=bucket_for_duration(total),
        club_id=club.id,
        start_time=start_dt, end_time=end_dt,
        active=True, featured=False, system=False,
        settings_json=json.dumps(settings),
        location=first['location'],
        car_class=first['car_class'],
        surface=first['surface'],
        conditions=first['stages'][0]['conditions'] if first['stages'] else '',
        stages_json=json.dumps(first['stages']),
        legs_json=json.dumps(v2_events),
    )
    db.session.add(event)
    # Permanent drafts are reusable templates: they survive submit so the
    # same championship can be recreated from them later. Regular drafts are
    # one-shot and go away with the created event.
    if not draft.get('permanent'):
        delete_draft(draft_id)
    db.session.commit()
    flash('Championship created!', 'success')
    return redirect(url_for('preview.club', club_id=club.id))


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>/discard', methods=['POST'])
@_preview_champ_admin
def champ_discard(club_id, draft_id):
    from .clubs import delete_draft

    club = g.preview_club
    _preview_require_draft(club_id, draft_id)
    delete_draft(draft_id)
    flash('Draft discarded.', 'info')
    return redirect(url_for('preview.club', club_id=club.id))


@preview_bp.route('/club/<path:club_id>/championship/load-previous', methods=['POST'])
@_preview_champ_admin
def champ_load_previous(club_id):
    """Seed a fresh draft from the club's most recent championship."""
    from .clubs import draft_from_event, save_draft
    from .pages.clubs import _latest_club_event

    club = g.preview_club
    user = g.preview_user
    prev = _latest_club_event(club.id)
    if prev is None:
        flash('This club has no championship to load.', 'error')
        return redirect(url_for('preview.club', club_id=club.id))
    draft = draft_from_event(prev, club.id, user.username)
    save_draft(draft)
    flash(f'Loaded "{prev.get("name", prev["id"])}" as a new draft.', 'info')
    return redirect(url_for('preview.champ_edit', club_id=club.id, draft_id=draft['id']))


@preview_bp.route('/club/<path:club_id>/championship/load-draft', methods=['POST'])
@_preview_champ_admin
def champ_load_draft(club_id):
    """Load one of the user's drafts. A draft of this club is resumed as-is;
    a draft from another club is cloned into this one as a fresh working
    copy (the original stays where it was)."""
    import secrets

    from .clubs import get_draft, save_draft
    from .db import db
    from .models import ChampionshipDraft, Club

    club = g.preview_club
    user = g.preview_user
    draft_id = (request.form.get('draft_id') or '').strip()
    d = db.session.get(ChampionshipDraft, draft_id) if draft_id else None
    if d is None or d.owner != user.username:
        flash('That draft is not available.', 'error')
        return redirect(url_for('preview.club', club_id=club.id))
    if d.club_id == club.id:
        return redirect(url_for('preview.champ_edit', club_id=club.id, draft_id=draft_id))
    clone = dict(get_draft(draft_id))
    clone['id'] = f'champ-draft-{secrets.token_hex(4)}'
    clone['club_id'] = club.id
    clone['permanent'] = False
    save_draft(clone)
    src = db.session.get(Club, d.club_id)
    flash(f'Loaded a draft from "{src.name if src else d.club_id}" as a new draft.', 'info')
    return redirect(url_for('preview.champ_edit', club_id=club.id, draft_id=clone['id']))


@preview_bp.route('/club/<path:club_id>/championship/<draft_id>/save-permanent', methods=['POST'])
@_preview_champ_admin
def champ_save_permanent(club_id, draft_id):
    """Mark a draft permanent so it survives submit and can be reloaded."""
    from .db import db
    from .models import ChampionshipDraft

    club = g.preview_club
    _preview_require_draft(club_id, draft_id)
    d = db.session.get(ChampionshipDraft, draft_id)
    d.permanent = True
    db.session.commit()
    flash('Draft saved as permanent — it stays available to reload after submit.', 'success')
    return redirect(url_for('preview.champ_preview', club_id=club.id, draft_id=draft_id))


@preview_bp.get('/event')
def event():
    ctx = _event_context(_now())
    if ctx is None:
        ctx = {'event_name': 'Test Club', 'mode': 'Multi-Location Rally',
               'window': 'Fri 18:00 → Sun 22:00 UTC', 'rounds': _round_rows(),
               'standings': _STANDINGS, 'stage': _STAGE, 'entries': len(_STAGE)}
    return render_template('dr2_event.html', **ctx)


@preview_bp.get('/leaderboard')
def leaderboard():
    return render_template('dr2_leaderboard.html', **_leaderboard_context())


# ── Ghost viewer ────────────────────────────────────────────────────────────
# Public, read-only. A TT ghost is already public in-game data (anyone on a TT
# board can pull any row's blob via GhostCar.Download), so these need no auth —
# the same stance as /api/vehicles/data below.

def _ghost_board_rows(track, *, vehicle_id=None, vehicle_ids=None,
                      conditions=None, physics=None):
    """One row per driver + car + physics model — the site's ghost board.

    Mirrors best_times_board's grouping (fastest stored run per
    username+vehicle_id+model) so a leaderboard Ghost link and an /ghost picker
    point at the same stored blob. No 'all' merge: comparing one driver across
    models is a feature, not a collapse."""
    from .db import db
    from .leaderboard import PHYSICS_VALUES
    from .models import TimeTrialEntry
    from .scoring import vehicle_meta

    q = db.session.query(TimeTrialEntry).filter(
        TimeTrialEntry.track == str(track)[:8])
    if vehicle_ids is not None:
        q = q.filter(TimeTrialEntry.vehicle_id.in_(list(vehicle_ids)))
    elif vehicle_id is not None:
        q = q.filter(TimeTrialEntry.vehicle_id == int(vehicle_id))
    if conditions is not None:
        q = q.filter(TimeTrialEntry.conditions == str(conditions))
    if physics in PHYSICS_VALUES:   # 'all'/None -> every model
        q = q.filter(TimeTrialEntry.physics == physics)

    by_group = {}
    for e in q.all():
        key = (e.username, e.vehicle_id, e.physics or 'orig')
        cur = by_group.get(key)
        if cur is None or (e.stage_time_ms or 0) < (cur.stage_time_ms or 0):
            by_group[key] = e

    rows = []
    for name, vid, phy in by_group:
        e = by_group[(name, vid, phy)]
        car_name, car_class = vehicle_meta(vid)
        rows.append({
            'username': name,
            'vehicle_id': vid,
            'car_name': car_name,
            'physics': phy,
            'time_ms': e.stage_time_ms or 0,
            'has_ghost': bool(e.ghost_data_b64),
        })
    rows.sort(key=lambda r: (r['time_ms'], r['username']))
    return rows


def _ghost_car_arg():
    """(vehicle_id, vehicle_ids) from the shared `car` query arg — a bare id or
    class-<id>; mirrors the leaderboard's two-select car handling."""
    from .scoring import VEHICLES

    raw = (request.args.get('car') or '').strip()
    if raw.isdigit():
        return int(raw), None
    if raw.startswith('class-'):
        tail = raw[len('class-'):]
        if tail.isdigit():
            cid = int(tail)
            return None, sorted(vid for vid, meta in VEHICLES.items()
                                if int(meta['class']) == cid)
    return None, None


def _ghost_physics_arg():
    from .leaderboard import PHYSICS_VALUES

    raw = (request.args.get('physics') or request.args.get('phy') or '').strip()
    return raw if raw in set(PHYSICS_VALUES) else None


@preview_bp.get('/api/ghosts/board')
def ghosts_board():
    """The site ghost board for a stage (+ optional car/class, conditions,
    physics): the fastest stored run per driver+car+model, each flagged with
    whether a ghost blob is stored — the /ghost picker list."""
    from .leaderboard import stage_options

    def _int_arg(name):
        raw = (request.args.get(name) or '').strip()
        return int(raw) if raw.isdigit() else None

    track = _int_arg('stage')
    if track is None:
        stages = stage_options()
        track = stages[0][1][0][0] if stages else None
    if track is None:
        return jsonify({'ok': False, 'error': 'no catalog stages'}), 400

    vehicle_id, vehicle_ids = _ghost_car_arg()
    conditions = _int_arg('conditions')
    physics = _ghost_physics_arg()
    try:
        rows = _ghost_board_rows(track, vehicle_id=vehicle_id,
                                 vehicle_ids=vehicle_ids, conditions=conditions,
                                 physics=physics)
    except Exception:
        rows = []
    return jsonify({'ok': True, 'stage': track, 'entries': rows,
                    'total': len(rows)})


@preview_bp.get('/api/ghosts/data')
def ghosts_data():
    """The stored ghost blob (base64) for one board row.

    Identified by the exact coordinates a leaderboard Ghost link carries: stage +
    car scope + conditions + physics + the driver's username + that driver's
    vehicle_id. Returns the exact GHST wrapper base64 stored from their fastest
    run in scope — 404 when no row or no ghost is stored."""
    from .db import db
    from .models import TimeTrialEntry
    from .scoring import vehicle_meta

    def _int_arg(name):
        raw = (request.args.get(name) or '').strip()
        return int(raw) if raw.isdigit() else None

    track = _int_arg('stage')
    username = (request.args.get('u') or '').strip()
    vid = _int_arg('vid')
    if track is None or not username or vid is None:
        return jsonify({'ok': False, 'error': 'missing stage/u/vid'}), 400

    vehicle_id, vehicle_ids = _ghost_car_arg()
    conditions = _int_arg('conditions')
    physics = _ghost_physics_arg()

    q = db.session.query(TimeTrialEntry).filter(
        TimeTrialEntry.track == str(track)[:8],
        TimeTrialEntry.username == username,
        TimeTrialEntry.vehicle_id == vid)
    if vehicle_ids is not None:
        q = q.filter(TimeTrialEntry.vehicle_id.in_(vehicle_ids))
    elif vehicle_id is not None:
        q = q.filter(TimeTrialEntry.vehicle_id == int(vehicle_id))
    if conditions is not None:
        q = q.filter(TimeTrialEntry.conditions == str(conditions))
    if physics is not None:
        q = q.filter(TimeTrialEntry.physics == physics)

    best = None
    for e in q.all():
        if best is None or (e.stage_time_ms or 0) < (best.stage_time_ms or 0):
            best = e
    if best is None or not best.ghost_data_b64:
        return jsonify({'ok': False, 'error': 'no ghost stored for that entry'}), 404

    car_name, car_class = vehicle_meta(vid)
    return jsonify({
        'ok': True,
        'username': username,
        'vehicle_id': vid,
        'car_name': car_name,
        'physics': best.physics or 'orig',
        'time_ms': best.stage_time_ms or 0,
        'ghost_b64': best.ghost_data_b64,
    })


def _ghost_context():
    """Picker + header context for the /ghost viewer page.

    Reuses the leaderboard's catalog-driven selects (location/stage, car,
    conditions, physics) so the two pickers feel identical; the board itself is
    fetched client-side from /api/ghosts/board."""
    from .leaderboard import (
        PHYSICS_VALUES, car_options, physics_options, stage_info, stage_options,
    )
    from .scoring import VEHICLES, vehicle_meta
    from dr2server.game_data import (
        Location, Track, VEHICLE_CLASSES, stage_conditions_options_for_location,
    )

    stages = stage_options()
    cars = car_options()

    def _int_arg(name):
        raw = (request.args.get(name) or '').strip()
        return int(raw) if raw.isdigit() else None

    track = _int_arg('stage')
    vehicle_id, vehicle_ids = _ghost_car_arg()
    conditions = _int_arg('conditions')
    physics = _ghost_physics_arg()

    # Same two-select location/stage resolution as the leaderboard: a just-picked
    # Location still carries the previous Stage; on conflict the picked location
    # wins (its first stage is auto-selected).
    _loc_by_name = {l.display_name: l for l in Location}
    loc_sel = None
    raw_loc = (request.args.get('loc') or '').strip()
    if raw_loc.isdigit():
        try:
            loc_sel = Location(int(raw_loc))
        except ValueError:
            loc_sel = None
    track_loc = None
    if track is not None:
        try:
            track_loc = Track(int(track)).location
        except (ValueError, TypeError):
            pass
    if track_loc is not None and loc_sel is not None and track_loc is not loc_sel:
        track = None
    if track is not None and track_loc is not None:
        loc_sel = track_loc
    elif loc_sel is not None:
        opts = next((o for n, o in stages if _loc_by_name.get(n) is loc_sel), [])
        track = opts[0][0] if opts else None
    if track is None and stages:
        track = stages[0][1][0][0]

    try:
        cur_loc = Track(int(track)).location if track is not None else None
    except (ValueError, TypeError):
        cur_loc = None

    rally_locs, rx_locs, stage_opts = [], [], []
    for name, opts in stages:
        l = _loc_by_name.get(name)
        if l is None:
            continue
        (rx_locs if l.discipline == 'rallycross' else rally_locs).append((int(l), name))
        if cur_loc is not None and l is cur_loc:
            stage_opts = opts
    loc_groups = [('Rally', rally_locs), ('Rallycross', rx_locs)]

    conditions_options = []
    if track is not None:
        try:
            conditions_options = stage_conditions_options_for_location(
                Track(int(track)).location)
        except (ValueError, TypeError):
            conditions_options = []
    if conditions is not None and \
            conditions not in {cid for cid, _ in conditions_options}:
        conditions = None

    car_arg = (request.args.get('car') or '').strip()
    car_class_id = None
    if car_arg.startswith('class-') and car_arg[len('class-'):].isdigit():
        car_class_id = int(car_arg[len('class-'):])

    car_name, car_class = ('', '')
    if vehicle_id is not None and vehicle_id in VEHICLES:
        car_name, car_class = vehicle_meta(vehicle_id)
    elif car_class_id is not None:
        car_name = VEHICLE_CLASSES.get(car_class_id, f'Class {car_class_id}')

    return {
        'loc_groups': loc_groups,
        'cur_loc': int(cur_loc) if cur_loc is not None else None,
        'stage_opts': stage_opts,
        'cars': cars,
        'class_ids': {label: int(cid) for cid, label in VEHICLE_CLASSES.items()},
        'track': track,
        'vehicle_id': vehicle_id,
        'car_class_id': car_class_id,
        'stage_info': stage_info(track) if track else {},
        'car_name': car_name,
        'car_class': car_class,
        'conditions_options': conditions_options,
        'physics_options': physics_options(),
        'sel_conditions': conditions,
        'sel_physics': physics,
        # Leaderboard deep-link: pre-add this one ghost on load.
        'auto_u': (request.args.get('u') or '').strip(),
        'auto_vid': _int_arg('vid'),
        'auto_phy': ((request.args.get('phy') or '').strip() or None),
    }


@preview_bp.get('/ghost')
def ghost():
    return render_template('dr2_ghost.html', **_ghost_context())


@preview_bp.get('/vehicles')
def vehicles():
    return render_template('dr2_vehicles.html', **_vehicles_context())


@preview_bp.get('/api/vehicles/data')
def vehicles_data():
    from .scoring import VEHICLES

    raw = (request.args.get('vehicle') or request.args.get('car') or '').strip()
    if not raw:
        return jsonify({'ok': False, 'error': 'missing vehicle'}), 400
    if not raw.isdigit() or int(raw) not in VEHICLES:
        return jsonify({'ok': False, 'error': 'Unknown vehicle.'}), 404
    d = _car_payload(int(raw))
    return jsonify({'ok': True, **{k: d[k] for k in (
        'title', 'class_label', 'class_id', 'image_url', 'class_icon',
        'drive_icon', 'specs', 'terminal', 'stats', 'fastest_class',
        'fastest_overall', 'distance', 'liveries')}})


@preview_bp.get('/drivers')
def drivers():
    ctx = _drivers_context()
    if ctx is None:
        ctx = {'drivers': _DRIVERS, 'total': len(_DRIVERS)}
    return render_template('dr2_drivers.html', **ctx)


@preview_bp.get('/profile/<username>')
def profile(username):
    from .cars_data import driver_stage_records
    from .models import User
    from .pages.views import _profile_stats

    user = User.query.filter_by(username=username).first()
    if user is None:
        return render_template('dr2_profile.html', target=None, stats={}), 404
    stats = _profile_stats(user)
    try:
        records = driver_stage_records(user.username)
    except Exception:
        records = {'overall': [], 'in_class': []}
    record_totals = {
        'overall': sum(row['count'] for row in records.get('overall', ())),
        'in_class': sum(row['count'] for row in records.get('in_class', ())),
    }
    stat_tiles = [
        {'value': f"{stats.get('runs', 0):,}", 'label': 'Stages driven'},
        {'value': f"{stats.get('distance_km', 0):,.1f} km", 'label': 'Distance via DR3'},
        {'value': f"{stats.get('pct_completed', 0)}%", 'label': 'Stages completed'},
    ]
    if user.show_sessions and stats.get('sessions'):
        stat_tiles.append({'value': f"{stats['sessions']:,}", 'label': 'Sessions'})
    return render_template(
        'dr2_profile.html', target=user, stats=stats, records=records,
        record_totals=record_totals, stat_tiles=stat_tiles)


def _preview_current_user():
    from .db import db
    from .models import User

    uid = session.get('user_id')
    if not uid:
        return None
    user = db.session.get(User, uid)
    if user is None:
        session.clear()
    return user


def _preview_login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = _preview_current_user()
        if user is None:
            return redirect(url_for('preview.login', next=request.script_root + request.path))
        g.preview_user = user
        return f(*args, **kwargs)
    return wrapper


def _notification_rows(user):
    """Account-page notification list, newest first (capped at 50).

    A row is actionable — and keeps its inline buttons + unread state — only
    while the underlying thing is still pending: an invite the user actually
    holds, or a join request that is still in the club's queue AND the user
    can review it. Everything else renders as an informational line and is
    marked read on this render (actionable rows are dropped by their own
    endpoints via clear_invite_notification / clear_join_request_notification).
    """
    import json

    from markupsafe import Markup, escape

    from .db import db
    from .models import Club, Notification
    from .clubs import (
        club_reviewers, pending_requests, user_has_invite,
    )

    rows = []
    to_mark_read = []
    notifs = (Notification.query
              .filter_by(user_id=user.id)
              .order_by(Notification.created_at.desc(), Notification.id.desc())
              .limit(50)
              .all())
    for n in notifs:
        try:
            payload = json.loads(n.payload_json or '{}')
        except (TypeError, ValueError):
            payload = {}
        club_id = str(payload.get('club_id') or '')
        from_username = str(payload.get('from_username') or '')
        club_name = str(payload.get('club_name') or '')
        club_url = ''
        club = db.session.get(Club, club_id) if club_id else None
        if club is not None:
            club_name = club.name
            club_url = url_for('preview.club', club_id=club.id)
        name_html = (f'<a href="{club_url}">{escape(club_name)}</a>'
                     if club_url else escape(club_name or 'the club'))
        who = f'from {escape(from_username)}' if from_username else ''

        actions = []
        kind = n.kind
        if kind == 'club_invite':
            if club is not None and user_has_invite(club, user.username):
                message = f'Invite to join {name_html} {who}.'
                actions = [
                    {'label': 'Accept',
                     'url': url_for('clubs.accept_invite', club_id=club.id),
                     'danger': False},
                    {'label': 'Decline',
                     'url': url_for('clubs.decline_invite', club_id=club.id),
                     'danger': True},
                ]
            else:
                message = f'Your invite to {name_html} {who} is no longer active.'
        elif kind == 'club_join_request':
            actionable = (
                club is not None
                and user.username in club_reviewers(club)
                and any(r.get('username') == from_username
                        for r in pending_requests(club))
            )
            message = f'{escape(from_username)} requested to join {name_html}.'
            if actionable:
                actions = [
                    {'label': 'Approve',
                     'url': url_for('clubs.approve_join_request', club_id=club.id,
                                    username=from_username),
                     'danger': False},
                    {'label': 'Deny',
                     'url': url_for('clubs.deny_join_request', club_id=club.id,
                                    username=from_username),
                     'danger': True},
                ]
        elif kind == 'club_join_approved':
            message = f'Your request to join {name_html} was approved.'
        elif kind == 'club_join_denied':
            message = f'Your request to join {name_html} was denied.'
        elif kind == 'club_admin_granted':
            message = f'You were made an admin of {name_html} {who}.'
        elif kind == 'club_admin_revoked':
            message = f'You were removed from admins of {name_html} {who}.'
        else:
            message = n.kind or 'Notification.'

        if not actions and not n.read:
            to_mark_read.append(n)
        rows.append({
            'message': Markup(message),
            'created_at': n.created_at,
            'read': bool(n.read),
            'actions': actions,
        })
    if to_mark_read:
        for n in to_mark_read:
            n.read = True
        db.session.commit()
    return rows


def _account_context(user):
    from .models import ClubMember, Notification
    from .scoring import VEHICLES
    from .pages.views import _profile_stats, _vehicle_class_groups
    from .clubs import club_role
    from dr2server.game_data import Location

    active_token = next((t for t in user.tokens if t.revoked_at is None), None)
    stats = _profile_stats(user)
    stat_tiles = [
        {'value': f"{stats.get('runs', 0):,}", 'label': 'Stages driven'},
        {'value': f"{stats.get('distance_km', 0):,.1f} km", 'label': 'Distance via DR3'},
        {'value': f"{stats.get('pct_completed', 0)}%", 'label': 'Stages completed'},
        {'value': f"{stats.get('sessions', 0):,}", 'label': 'Sessions'},
    ]
    clubs = []
    for m in ClubMember.query.filter_by(user_id=user.id).all():
        if m.club is None:
            continue
        role = club_role(m.club, user.username) or 'member'
        if role not in {'owner', 'admin'}:
            continue
        clubs.append({
            'name': m.club.name,
            'role': role.capitalize(),
            'url': url_for('preview.club', club_id=m.club.id),
        })
    vehicle_ids = set(VEHICLES)
    locations = sorted(Location, key=lambda loc: loc.display_name.lower())
    location_ids = {int(loc) for loc in locations}
    notifications = _notification_rows(user)
    return {
        'user': user,
        'verified': user.email_verified,
        'token': active_token.token if active_token else '',
        'masked_token': (active_token.token[:4] + '•' * 20) if active_token else '',
        # Counted after _notification_rows marked informational rows read:
        # the badge shows what still needs the user's action.
        'unread': Notification.query.filter_by(user_id=user.id, read=False).count(),
        'notifications': notifications,
        'stat_tiles': stat_tiles,
        'clubs': clubs,
        'vehicle_ids': vehicle_ids,
        'car_groups': _vehicle_class_groups(),
        'location_ids': location_ids,
        'location_groups': [
            ('Rally', [loc for loc in locations if loc.discipline != 'rallycross']),
            ('RX', [loc for loc in locations if loc.discipline == 'rallycross']),
        ],
    }


@preview_bp.route('/account', methods=['GET', 'POST'])
@_preview_login_required
def account():
    from .db import db
    from .models import utcnow
    from .auth import (
        PBKDF2_ITERATIONS, check_password, hash_password, issue_game_token,
        revoke_game_tokens, send_email,
    )

    user = g.preview_user
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'profile':
            user.display_name = (request.form.get('display_name') or '').strip() or user.username
            user.country = (request.form.get('country') or '').strip()
            user.bio = (request.form.get('bio') or '').strip()

            def _opt_id(key: str):
                raw = (request.form.get(key) or '').strip()
                try:
                    return int(raw) if raw else None
                except ValueError:
                    return None

            user.favorite_car_id = _opt_id('favorite_car_id')
            user.favorite_location_id = _opt_id('favorite_location_id')
            user.show_device_name = request.form.get('show_device_name') == 'on'
            user.show_days_played = request.form.get('show_days_played') == 'on'
            user.show_seconds_played = request.form.get('show_seconds_played') == 'on'
            user.show_sessions = request.form.get('show_sessions') == 'on'
            db.session.commit()
            flash('Profile updated.', 'success')
            if request.form.get('view_profile'):
                return redirect(url_for('preview.profile', username=user.username))
        elif action == 'password':
            current = request.form.get('current') or ''
            new = request.form.get('new') or ''
            if not check_password(current, user):
                flash('Current password is incorrect.', 'error')
            elif len(new) < 8:
                flash('New password must be at least 8 characters.', 'error')
            else:
                import secrets as _s

                salt = _s.token_bytes(16)
                user.salt = salt.hex()
                user.password_hash = hash_password(new, salt.hex())
                user.password_iterations = PBKDF2_ITERATIONS
                revoke_game_tokens(user)
                issue_game_token(user)
                db.session.commit()
                session.clear()
                session['user_id'] = user.id
                flash('Password changed. Your game token was reset — copy the new one below.', 'success')
        elif action == 'resend':
            if not user.email_verified:
                import secrets as _s

                from .pages.views import _verify_link

                user.verify_token = _s.token_urlsafe(32)
                user.verify_token_created_at = utcnow()
                db.session.commit()
                send_email(
                    user.email,
                    'Verify your DR3 account',
                    f"Confirm your email to activate your account:\n\n{_verify_link(user)}\n",
                )
                flash('Verification email sent.', 'info')
        elif action in {'token_revoke', 'token_replace', 'token_generate'}:
            revoke_game_tokens(user)
            if action == 'token_revoke':
                db.session.commit()
                flash('Game token revoked.', 'success')
            else:
                issue_game_token(user)
                db.session.commit()
                flash(
                    'Game token replaced — copy the new one below.'
                    if action == 'token_replace'
                    else 'Game token generated — copy it below.',
                    'success',
                )
        return redirect(url_for('preview.account'))

    return render_template('dr2_account.html', **_account_context(user))


def _delete_preview_account(user):
    from .db import db
    from .models import (
        ChampionshipDraft, Club, ClubInvite, ClubMember, ClubStageState, Result,
        StageRun, TimeTrialEntry,
    )
    from .clubs import (
        club_admins, clear_cooldown, club_invites, pending_requests,
        set_club_admins, set_club_invites, set_pending_requests,
    )

    owned = Club.query.filter_by(created_by=user.id).all()
    if owned:
        names = ', '.join(c.name for c in owned)
        flash(
            f'You still own {len(owned)} club{"s" if len(owned) != 1 else ""} '
            f'({names}) — delete those clubs first.',
            'error',
        )
        return redirect(url_for('preview.account_delete'))
    for club in Club.query.all():
        admins = club_admins(club)
        if user.username in admins:
            set_club_admins(club, [a for a in admins if a != user.username])
        reqs = pending_requests(club)
        if any(r.get('username') == user.username for r in reqs):
            set_pending_requests(
                club, [r for r in reqs if r.get('username') != user.username])
        invs = club_invites(club)
        if any(i.get('username') == user.username for i in invs):
            set_club_invites(
                club, [i for i in invs if i.get('username') != user.username])
        clear_cooldown(club, user.username)
    for m in ClubMember.query.filter_by(user_id=user.id).all():
        db.session.delete(m)
    for r in Result.query.filter_by(username=user.username).all():
        db.session.delete(r)
    for s in ClubStageState.query.filter_by(username=user.username).all():
        db.session.delete(s)
    for t in TimeTrialEntry.query.filter_by(username=user.username).all():
        db.session.delete(t)
    for s in StageRun.query.filter_by(username=user.username).all():
        db.session.delete(s)
    for d in ChampionshipDraft.query.filter_by(owner=user.username).all():
        db.session.delete(d)
    for inv in ClubInvite.query.filter_by(created_by=user.id).all():
        db.session.delete(inv)
    session.pop('user_id', None)
    db.session.delete(user)
    db.session.commit()
    flash('Your account has been deleted.', 'success')
    return redirect(url_for('preview.login'))


@preview_bp.route('/account/delete', methods=['GET', 'POST'])
@_preview_login_required
def account_delete():
    from .models import Club, ClubMember, Result

    user = g.preview_user
    if request.method == 'POST':
        return _delete_preview_account(user)
    memberships = ClubMember.query.filter_by(user_id=user.id).all()
    owned_ids = {c.id for c in Club.query.filter_by(created_by=user.id).all()}
    member_clubs = [m.club for m in memberships if m.club is not None]
    return render_template(
        'dr2_account_delete.html',
        user=user,
        owned_clubs=[c for c in member_clubs if c.id in owned_ids],
        other_clubs=[c for c in member_clubs if c.id not in owned_ids],
        result_count=Result.query.filter_by(username=user.username).count(),
        token_count=len([t for t in user.tokens if t.revoked_at is None]),
    )


# ── Versioned LO download area (2026-12-27 spec, Filipe) ──────────────
# One row per uploaded release; "latest" = the highest version among the
# PUBLISHED rows (sort key in app/lo_versioning.py — the same integer the mod
# DLL compares), so unpublishing a broken release rolls players back. The mod's
# in-game update check calls /api/lo/version once per game start; only the
# latest is ever reported there.

def _lo_releases():
    """All LO rows, highest version first (versionless legacy rows last)."""
    from .lo_versioning import lo_version_sort_key
    from .models import DownloadAsset

    def sortkey(a):
        return (a.version is not None,
                lo_version_sort_key(a.version) if a.version else 0)
    return sorted(DownloadAsset.query.filter_by(key=LO_ASSET_KEY).all(),
                  key=sortkey, reverse=True)


def _lo_latest():
    """The release the mod should be told about — highest version among the
    published rows that carry a version (spec §2.5/§2.6)."""
    from .lo_versioning import lo_version_sort_key

    cands = [a for a in _lo_releases() if a.published and a.version]
    return max(cands, key=lambda a: lo_version_sort_key(a.version), default=None)


def _lo_disk_path(version):
    from pathlib import Path

    return Path(current_app.config['UPLOAD_DIR']) / f'lo-{version}.zip'


def _lo_file_url(version):
    """Absolute URL of a release file on the nginx static location.

    In production the byagersi.com vhost serves /rally/files/lo-<ver>.zip
    straight from /opt/dr3/uploads (dr3-static snippet) so the multi-GB
    transfer never occupies a gunicorn worker; these 302s land there. Local
    dev has no such location, so the Flask fallback route below serves the
    same path."""
    from .config import split_site_url

    base, root = split_site_url(current_app.config['SITE_URL'], request.script_root)
    return f'{base}{root}/files/lo-{version}.zip'


@preview_bp.get('/install')
def install():
    # The Download button goes live once a whitelisted account has published
    # a release on /upload (its file is on disk).
    latest = _lo_latest()
    ready = bool(latest is not None and _lo_disk_path(latest.version).is_file())
    return render_template('dr2_install.html',
                           download_url=url_for('preview.download_lo') if ready else None,
                           latest=latest if ready else None)


def _upload_gate(user):
    """Whitelist check for the /upload page — 403 for logged-in outsiders."""
    if user is None or user.username.lower() not in UPLOAD_ALLOWED_USERS:
        abort(403)


@preview_bp.route('/upload', methods=['GET'])
@_preview_login_required
def upload():
    _upload_gate(g.preview_user)
    # A staged file only "exists" while both the session flag and the disk
    # file agree — a server restart or a deleted file clears the review step.
    from pathlib import Path

    staged_name = session.get('lo_staged_name')
    staged_file = Path(current_app.config['UPLOAD_DIR']) / LO_STAGING_NAME
    if not (staged_name and staged_file.is_file()):
        staged_name = None
        staged_file.unlink(missing_ok=True)
        for k in ('lo_staged_name', 'lo_staged_size', 'lo_staged_version', 'lo_staged_label'):
            session.pop(k, None)
    return render_template(
        'dr2_upload.html', user=g.preview_user, releases=_lo_releases(),
        latest=_lo_latest(), staged_name=staged_name,
        staged_size=session.get('lo_staged_size'),
        staged_version=session.get('lo_staged_version'),
        staged_label=session.get('lo_staged_label'))


@preview_bp.route('/upload/file', methods=['POST'])
@_preview_login_required
def upload_file():
    """Step 1 of the two-step flow: take the zip, sniff it, stage it, and
    detect the version (package json first, file-name tail second — spec §2.2)
    so step 2 can review it."""
    import os
    import zipfile
    from pathlib import Path

    from .lo_versioning import suggest_lo_version

    user = g.preview_user
    _upload_gate(user)
    f = request.files.get('file')
    if f is None or not f.filename:
        flash('Choose a zip file first.', 'error')
        return redirect(url_for('preview.upload'))
    name = os.path.basename(f.filename)   # strip any client-side path
    if not name.lower().endswith('.zip'):
        flash('Only .zip files are accepted.', 'error')
        return redirect(url_for('preview.upload'))

    upload_dir = Path(current_app.config['UPLOAD_DIR'])
    upload_dir.mkdir(parents=True, exist_ok=True)
    staging = upload_dir / LO_STAGING_NAME
    tmp = upload_dir / (LO_STAGING_NAME + '.part')   # partial upload never serves
    f.save(tmp)
    try:
        if not zipfile.is_zipfile(tmp):
            flash('That file is not a valid zip archive.', 'error')
            return redirect(url_for('preview.upload'))
        size = tmp.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            flash(f'File too large (max {MAX_UPLOAD_BYTES // (1024 ** 3)} GB).', 'error')
            return redirect(url_for('preview.upload'))
        os.replace(tmp, staging)
    finally:
        tmp.unlink(missing_ok=True)

    version, label = suggest_lo_version(staging, name)
    session['lo_staged_name'] = name
    session['lo_staged_size'] = size
    session['lo_staged_version'] = version
    session['lo_staged_label'] = label
    flash(f'Uploaded {name} ({size:,} bytes) — review the version, then save.',
          'success')
    return redirect(url_for('preview.upload'))


@preview_bp.route('/upload/save', methods=['POST'])
@_preview_login_required
def upload_save():
    """Step 2: validate the reviewed version (spec §2.3/§2.4) and publish it."""
    import os
    from pathlib import Path

    from .db import db
    from .lo_versioning import lo_version_sort_key, normalize_lo_version
    from .models import DownloadAsset, utcnow

    user = g.preview_user
    _upload_gate(user)
    staged_name = session.get('lo_staged_name')
    staging = Path(current_app.config['UPLOAD_DIR']) / LO_STAGING_NAME
    if not (staged_name and staging.is_file()):
        flash('Upload a zip first — nothing is staged.', 'error')
        return redirect(url_for('preview.upload'))

    version = normalize_lo_version(request.form.get('version'))
    if version is None:
        flash('Version must look like 0.96, 0.96.1 or 0.96a — a number, a dot, '
              'two digits, optional third number and optional lowercase letter.',
              'error')
        return redirect(url_for('preview.upload'))

    latest = _lo_latest()
    if latest is not None and lo_version_sort_key(version) <= lo_version_sort_key(latest.version):
        flash(f'{version} is not higher than the current latest ({latest.version}) — '
              f'unpublish that release first or use a new number.', 'error')
        return redirect(url_for('preview.upload'))

    label = (request.form.get('label') or '').strip()[:120] or None
    asset = DownloadAsset.query.filter_by(key=LO_ASSET_KEY, version=version).first()
    if asset is None:
        asset = DownloadAsset(key=LO_ASSET_KEY, version=version, published=True)
        db.session.add(asset)
    # Re-saving an earlier (unpublished) number replaces its file and puts it
    # back out — the fixed-release flow.
    asset.published = True
    asset.published_at = utcnow()
    asset.label = label
    asset.filename = staged_name
    asset.size_bytes = session.get('lo_staged_size')
    asset.uploaded_by = user.username
    asset.uploaded_at = utcnow()

    dest = _lo_disk_path(version)
    os.replace(staging, dest)   # atomic — a partial file never serves
    db.session.commit()
    for k in ('lo_staged_name', 'lo_staged_size', 'lo_staged_version', 'lo_staged_label'):
        session.pop(k, None)
    flash(f'v{version} is now the latest release.', 'success')
    return redirect(url_for('preview.upload'))


@preview_bp.route('/upload/discard', methods=['POST'])
@_preview_login_required
def upload_discard():
    from pathlib import Path

    _upload_gate(g.preview_user)
    (Path(current_app.config['UPLOAD_DIR']) / LO_STAGING_NAME).unlink(missing_ok=True)
    for k in ('lo_staged_name', 'lo_staged_size', 'lo_staged_version', 'lo_staged_label'):
        session.pop(k, None)
    flash('Staged upload discarded.', 'success')
    return redirect(url_for('preview.upload'))


@preview_bp.route('/upload/toggle', methods=['POST'])
@_preview_login_required
def upload_toggle():
    """Publish / unpublish one release. Unpublishing the latest rolls the mod's
    update check back to the previous number (spec §2.5)."""
    from .db import db
    from .models import DownloadAsset, utcnow

    _upload_gate(g.preview_user)
    asset = db.session.get(DownloadAsset, request.form.get('id', type=int)) \
        if request.form.get('id', '').isdigit() else None
    if asset is None or asset.key != LO_ASSET_KEY:
        flash('Unknown release.', 'error')
        return redirect(url_for('preview.upload'))
    asset.published = not asset.published
    asset.published_at = utcnow() if asset.published else asset.published_at
    db.session.commit()
    state = 'published' if asset.published else 'unpublished'
    flash(f'v{asset.version or "?"} is now {state}.', 'success')
    return redirect(url_for('preview.upload'))


@preview_bp.get('/download/lo')
def download_lo():
    """The latest published release — what the install page's button links to.

    Does only the DB lookup + file check, then 302s to the nginx static
    location: the ~4 GB zip used to stream through a gunicorn worker and two
    concurrent downloads parked both workers for minutes (2026-12-27 outage)."""
    asset = _lo_latest()
    if asset is None:
        abort(404)
    path = _lo_disk_path(asset.version)
    if not path.is_file():
        abort(404)
    return redirect(_lo_file_url(asset.version))


@preview_bp.get('/download/lo/<path:version>')
def download_lo_version(version):
    """A specific published release (the /downloads page links here)."""
    from .lo_versioning import normalize_lo_version

    version = normalize_lo_version(version)
    if version is None:
        abort(404)
    from .models import DownloadAsset

    asset = DownloadAsset.query.filter_by(key=LO_ASSET_KEY, version=version).first()
    if asset is None or not asset.published:
        abort(404)
    path = _lo_disk_path(version)
    if not path.is_file():
        abort(404)
    return redirect(_lo_file_url(version))


@preview_bp.get('/files/lo-<path:fname>')
def lo_file(fname):
    """The release file URL the /download/lo 302s land on.

    In production nginx serves this path straight from /opt/dr3/uploads (the
    dr3-static snippet) and it never reaches gunicorn; this route keeps local
    dev working and is the single source of truth for what a release file URL
    resolves to (published row + file on disk, attachment name from the row).
    Only lo-<version>.zip names in the LO version format match — anything
    else (staging, other uploads) 404s."""
    import re

    from .lo_versioning import normalize_lo_version

    m = re.match(r'^(.+)\.zip$', fname or '')
    if m is None or normalize_lo_version(m.group(1)) is None:
        abort(404)
    version = m.group(1)
    from .models import DownloadAsset

    asset = DownloadAsset.query.filter_by(key=LO_ASSET_KEY, version=version).first()
    if asset is None or not asset.published:
        abort(404)
    path = _lo_disk_path(version)
    if not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, mimetype='application/zip',
                     download_name=asset.filename or f'LegacyOverhaul-v{version}.zip',
                     conditional=True)


@preview_bp.get('/api/lo/version')
def lo_version_api():
    """Public update check the LO mod DLL calls once per game start (spec §3).

    Contract: 200 + application/json, UTF-8; "version" is a JSON string and
    appears exactly once in the body; body < 4 KB; no redirect. Nothing
    published -> {"ok": false} (the mod then shows nothing)."""
    latest = _lo_latest()
    if latest is None or not _lo_disk_path(latest.version).is_file():
        payload = {'ok': False}
    else:
        payload = {'ok': True, 'version': latest.version}
        if latest.label:
            payload['label'] = latest.label
        if latest.published_at is not None:
            payload['published'] = latest.published_at.strftime('%Y-%m-%dT%H:%M:%SZ')
        # Direct file URL on the nginx static location — the DLL downloads it
        # with no redirect hop and without touching a gunicorn worker.
        payload['url'] = _lo_file_url(latest.version)
    resp = jsonify(payload)
    resp.headers['Content-Type'] = 'application/json; charset=utf-8'
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp


@preview_bp.get('/downloads')
def downloads():
    """Public list of the published releases — older versions stay available
    even though the mod's update check only ever names the latest."""
    releases = [a for a in _lo_releases() if a.published and a.version]
    return render_template('dr2_downloads.html', releases=releases)


@preview_bp.get('/about')
def about():
    return render_template('dr2_about.html')


# ── DR2 twins for old-design confirm/landing pages ───────
# The mutations stay in clubs_bp (now under /old); these routes only re-render
# the confirmation screens in the DR2 design. Their forms post back to the
# real handlers with a ``next`` field so the final redirect lands on the DR2
# page instead of its /old twin.

@preview_bp.get('/club/<path:club_id>/join/<token>')
def club_invite_landing(club_id: str, token: str):
    """DR2 twin of the shareable-invite landing page."""
    from .clubs import club_visibility, find_invite_link
    from .db import db
    from .models import Club, User

    club = db.session.get(Club, club_id)
    if club is None or find_invite_link(club.id, token) is None:
        abort(404)
    user_id = session.get('user_id')
    user = db.session.get(User, user_id) if user_id else None
    return render_template(
        'dr2_club_invite_landing.html', club=club, token=token,
        current_user_obj=user, visibility=club_visibility(club),
    )


@preview_bp.get('/club/<path:club_id>/championship/<event_id>/delete')
def champ_delete_confirm(club_id: str, event_id: str):
    """DR2 twin of the championship delete confirm."""
    from .clubs import user_is_admin
    from .db import db
    from .events import entries_for_event, event_is_active, get_event
    from .models import Club

    club = db.session.get(Club, club_id)
    if club is None:
        abort(404)
    user = _preview_current_user()
    if user is None:
        return redirect(url_for('preview.login', next=request.script_root + request.path))
    if not user.email_verified:
        flash('Please verify your email before managing championships.', 'warning')
        return redirect(url_for('preview.account'))
    if not user_is_admin(club, user.username):
        abort(403)
    event = get_event(event_id)
    if not event or event.get('club_id') != club_id:
        abort(404)
    entries = entries_for_event(event_id)
    drivers = {e.get('username') for e in entries if e.get('username')}
    return render_template(
        'dr2_championship_delete.html', club=club, event=event,
        driver_count=len(drivers), is_live=event_is_active(event),
    )


@preview_bp.get('/club/<path:club_id>/delete')
def club_delete_confirm(club_id: str):
    """DR2 twin of the club delete confirm."""
    from .clubs import user_is_owner
    from .db import db
    from .events import entries_for_event, event_is_active, get_all_events
    from .models import Club

    club = db.session.get(Club, club_id)
    if club is None:
        abort(404)
    user = _preview_current_user()
    if user is None:
        return redirect(url_for('preview.login', next=request.script_root + request.path))
    if not user.email_verified:
        flash('Please verify your email before managing clubs.', 'warning')
        return redirect(url_for('preview.account'))
    if not user_is_owner(club, user.username):
        abort(403)
    events = [e for e in get_all_events() if e.get('club_id') == club_id]
    drivers: set[str] = set()
    for e in events:
        for entry in entries_for_event(e['id']):
            if entry.get('username'):
                drivers.add(entry['username'])
    return render_template(
        'dr2_club_delete.html', club=club,
        member_count=len(club.members),
        event_count=len(events),
        driver_count=len(drivers),
        is_live=any(event_is_active(e) for e in events),
    )


# ── Root-level email links ───────────────────────────────
# _verify_link/_reset_link build raw SITE_URL + '/verify_email/<token>' /
# '/reset_password/<token>' strings (no blueprint prefix), so the DR2 site
# must serve them at the root. The legacy copies stay under /old via the
# pages_bp prefix.

@preview_bp.get('/verify_email/<token>')
def verify_email(token: str):
    from .db import db
    from .models import User
    from .pages.views import _token_expired, _VERIFY_TOKEN_TTL

    user = User.query.filter_by(verify_token=token).first()
    if (user is None or user.email_verified
            or _token_expired(user.verify_token_created_at, _VERIFY_TOKEN_TTL)):
        flash('That verification link is invalid, expired or already used.', 'error')
        return redirect(url_for('preview.login'))
    user.email_verified = True
    user.verify_token = None
    db.session.commit()
    session['user_id'] = user.id
    flash('Email verified — welcome!', 'success')
    return redirect(url_for('preview.account'))


@preview_bp.route('/reset_password/<token>', methods=['GET', 'POST'])
def reset_password(token: str):
    from .auth import PBKDF2_ITERATIONS, hash_password, revoke_game_tokens
    from .db import db
    from .models import User
    from .pages.views import _token_expired, _RESET_TOKEN_TTL

    user = User.query.filter_by(reset_token=token).first()
    if user is None or _token_expired(user.reset_token_created_at, _RESET_TOKEN_TTL):
        flash('That reset link is invalid or expired.', 'error')
        return redirect(url_for('preview.login'))
    if request.method == 'POST':
        password = request.form.get('password') or ''
        confirm = request.form.get('confirm') or ''
        if len(password) < 8:
            flash('Password must be at least 8 characters.', 'error')
            return render_template('dr2_reset_password.html')
        if password != confirm:
            flash('Passwords do not match.', 'error')
            return render_template('dr2_reset_password.html')
        import secrets as _s

        salt = _s.token_bytes(16)
        user.salt = salt.hex()
        user.password_hash = hash_password(password, salt.hex())
        user.password_iterations = PBKDF2_ITERATIONS
        user.reset_token = None
        user.reset_token_created_at = None
        # A password reset assumes the old credentials are compromised — kill
        # every active game token (same contract as the legacy handler).
        revoke_game_tokens(user)
        db.session.commit()
        flash('Password updated. Sign in with your new password.', 'success')
        return redirect(url_for('preview.login'))
    return render_template('dr2_reset_password.html')


# ── SEO (root site) ──────────────────────────────────────

@preview_bp.get('/robots.txt')
def robots_txt():
    from .config import split_site_url

    base, root = split_site_url(current_app.config['SITE_URL'], request.script_root)
    body = ('User-agent: *\nAllow: /\n\n'
            f'Sitemap: {base}{root}/sitemap.xml\n')
    return Response(body, mimetype='text/plain')


@preview_bp.get('/sitemap.xml')
def sitemap_xml():
    """Indexable pages of the DR2 site: the static ones, every publicly
    visible club and every catalog vehicle (?vehicle= views carry unique
    content)."""
    from .clubs import club_is_visible_to
    from .config import split_site_url
    from .models import Club
    from .scoring import VEHICLES

    base, root = split_site_url(current_app.config['SITE_URL'], request.script_root)
    urls = ['/', '/clubs', '/leaderboard', '/vehicles', '/drivers',
            '/install', '/downloads', '/about']
    urls += [f'/club/{c.id}' for c in Club.query.all()
             if club_is_visible_to(c, None)]
    urls += [f'/vehicles?vehicle={vid}' for vid in sorted(VEHICLES)]
    body = ''.join(f'<url><loc>{base}{root}{u}</loc></url>\n' for u in urls)
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                    + body + '</urlset>', mimetype='application/xml')
