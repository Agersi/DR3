"""Shared view helpers for the DR2 blueprint (app/preview.py).

The pages themselves live in preview.py; this module keeps the pure data
helpers it borrows (home stats, recent times, profile stats, car page data,
email-link builders) so they stay importable from one place."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import timedelta

from flask import current_app

from ..db import db
from ..events import event_is_active, event_is_upcoming
from ..models import (
    Club,
    ClubStageState,
    Event,
    Result,
    StageRun,
    User,
    utcnow,
)

_USERNAME_RE = re.compile(r'^[A-Za-z0-9_]{3,32}$')


_VERIFY_TOKEN_TTL = timedelta(days=7)
_RESET_TOKEN_TTL = timedelta(hours=24)


def _verify_link(user: User) -> str:
    base = current_app.config['SITE_URL'].rstrip('/')
    return f"{base}/verify_email/{user.verify_token}"


def _reset_link(user: User) -> str:
    base = current_app.config['SITE_URL'].rstrip('/')
    return f"{base}/reset_password/{user.reset_token}"


def _token_expired(created_at, ttl: timedelta) -> bool:
    """Tokens issued before expiry tracking (created_at NULL) are grandfathered."""
    if created_at is None:
        return False
    return utcnow() - created_at > ttl


def _vehicle_class_groups() -> list[tuple[str, list[tuple[int, str]]]]:
    """Every catalog car grouped by class label, builder order (rally then RX),
    cars sorted by name within each group."""
    from ..scoring import VEHICLES
    from ..tables import ALL_CAR_CLASSES
    from dr2server.game_data import VEHICLE_CLASSES, vehicle_class_id_for_label

    vehicles = sorted(VEHICLES.items(), key=lambda kv: kv[1]['name'].lower())
    by_class: dict[str, list] = {}
    for vid, meta in vehicles:
        label = VEHICLE_CLASSES.get(int(meta['class']), f"Class {meta['class']}")
        by_class.setdefault(label, []).append((vid, meta['name']))
    # Builder class order (rally then RX), mapped to canonical enum labels.
    ordered_labels: list[str] = []
    for key in ALL_CAR_CLASSES:
        cid = vehicle_class_id_for_label(key)
        if cid is not None:
            label = VEHICLE_CLASSES[cid]
            if label not in ordered_labels:
                ordered_labels.append(label)
    groups = [(label, by_class[label]) for label in ordered_labels if label in by_class]
    groups += [(label, by_class[label]) for label in sorted(by_class)
               if label not in ordered_labels]
    return groups


def _recent_stage_times(offset: int = 0, limit: int | None = None) -> list[dict]:
    """Every posted stage time as one row, newest first (backlog #42).

    Each row is a single submitted stage slot (the latest submission for that
    stage), so the front page's recent-times box can page through all of them."""
    from dr2server.game_data import STAGE_CONDITIONS_LABELS
    from ..countries import flag_url
    from ..results_view import _run_attrs, _spare_tyres, format_ms
    from ..scoring import (
        car_label,
        fresh_damage_indices,
        fresh_tyre_start,
        tyre_set_changed,
    )

    club_name = {c.id: c.name for c in Club.query.all()}
    users = User.query.all()
    display_name = {u.username: u.display_name for u in users}
    country_of = {u.username: (u.country or '') for u in users}
    event_of = {e.id: e for e in Event.query.all()}

    # Latest StageRun per (event, driver, flat stage) — the same source the
    # club board reads tyre/input/camera/assists from.
    runs_of = {}
    for run in StageRun.query.all():
        key = (run.event_id, run.username, run.flat_stage_index)
        if None in key:
            continue
        cur = runs_of.get(key)
        if cur is None or (run.received_at, run.id) > (cur.received_at, cur.id):
            runs_of[key] = run
    # Tuning blobs + damage snapshots per slot — the spares fallback for
    # pre-v0.1.74 clients and the tyre-click popup payload.
    tuning_of = {}
    damage_of = {}
    for st in ClubStageState.query.all():
        if st.tuning_setup_b64:
            tuning_of[(st.event_id, st.username, st.flat_stage_index)] = \
                st.tuning_setup_b64
        if st.comp_damage_json:
            damage_of[(st.event_id, st.username, st.flat_stage_index)] = \
                json.loads(st.comp_damage_json)

    # Flat ordinals where damage starts from zero per event (first stage +
    # each rally-season round — rounds are separate in-game events).
    fresh_of: dict[str, set[int]] = {}

    def _fresh(eid: str) -> set[int]:
        rs = fresh_of.get(eid)
        if rs is None:
            ev = event_of.get(eid)
            rs = fresh_damage_indices(ev.to_dict() if ev else {})
            fresh_of[eid] = rs
        return rs

    rows = []
    for r in Result.query.all():
        ev = event_of.get(r.event_id)
        club = club_name.get(ev.club_id, '') if ev and ev.club_id else ''
        car = car_label({'vehicle_id': r.vehicle_id, 'car': r.car})
        stages = json.loads(r.stages_json or '[]')
        for i, s in enumerate(stages):
            t = int(s.get('time_ms', 0) or 0)
            sa = s.get('submitted_at')
            # A missing submitted_at is the cron round-expiry DNF marker —
            # those never happened on stage and are not listed; game-flow
            # close-outs (incl. terminal damage, stored at the stage limit)
            # count as driven.
            if t <= 0 or not sa:
                continue
            run = runs_of.get((r.event_id, r.username, i))
            a = _run_attrs(run)
            d = damage_of.get((r.event_id, r.username, i))
            d0 = None
            if i not in _fresh(r.event_id):
                d0 = damage_of.get((r.event_id, r.username, i - 1))
                # A set fitted at the service before this stage starts with
                # fresh per-tyre state (wear + impact zeroed; the rest of the
                # car keeps its carried-over damage).
                if d0 is not None and i > 0 \
                        and tyre_set_changed(stages[i - 1], s):
                    d0 = fresh_tyre_start(d0)
            rows.append({
                'driver': display_name.get(r.username, r.username),
                'driver_username': r.username,
                'driver_flag': flag_url(country_of.get(r.username, '')),
                'club': club,
                'club_id': ev.club_id if ev and ev.club_id else '',
                'event_id': r.event_id,
                'flat_stage_index': i,
                'track_id': s.get('track_id'),
                'car': car,
                'vehicle_id': r.vehicle_id,
                'time_text': format_ms(t),
                'at': sa,
                'tyres': [a['tyre']] if a['tyre'] is not None else [],
                # Parallel to tyres: the stage-state damage snapshot for this
                # slot (null when never captured — the popup shows its
                # no-data fallback, same as the club board) plus the start
                # state from the previous stage of the same run — except at
                # a fresh-damage ordinal (event start / season round start).
                'tyre_damage': ([{'s': i, 'd': d, 'd0': d0}]
                                if a['tyre'] is not None else []),
                'spares': _spare_tyres({
                    'spare_tyres': s.get('spare_tyres'),
                    'tuning_setup_b64':
                        tuning_of.get((r.event_id, r.username, i)),
                }),
                'input': a['input'],
                'vr': a['vr'],
                'camera': a['camera'],
                'assists': a['assists'],
                # Weather condition of the producing run — footer line of the
                # tyre-click popup (leaderboard parity); '' when unmapped.
                'conditions_label': (STAGE_CONDITIONS_LABELS.get(
                    run.conditions_id, '')
                    if run is not None and run.conditions_id else ''),
            })
    rows.sort(key=lambda x: x['at'], reverse=True)
    if limit is not None:
        return rows[offset:offset + limit]
    return rows[offset:]


def _home_stats(now) -> dict:
    """Site-wide stats for the front page (backlog #29): driver/club counts,
    total completed stages, and the most recent stage times players posted."""
    events = Event.query.all()

    active_clubs = set()
    for e in events:
        if not e.club_id:
            continue
        ed = e.to_dict()
        if event_is_active(ed, now) or event_is_upcoming(ed, now):
            active_clubs.add(e.club_id)

    from sqlalchemy import func

    # Same definitions as /drivers + the profile pages: every recorded run
    # (club, official, time trial) counts as driven; only clean finishes count
    # toward the survival rate — DNF markers stored at their stage limit are
    # driven but not finished.
    stages_done = StageRun.query.filter(StageRun.player_finished.is_(True)).count()
    stages_driven = StageRun.query.count()
    survival_rate = (f'{stages_done / stages_driven * 100:.1f}%'
                     if stages_driven else '—')
    total_distance_m = int(db.session.query(func.sum(StageRun.distance_m))
                           .scalar() or 0)

    # Any non-zero race_status is a terminal close-out (wreck / retirement —
    # the game has sent 4, 5 and 6). The submitted_at requirement keeps cron
    # round-expiry DNFs out: those are flagged by events_generator without a
    # timestamp because the car was never destroyed.
    last_terminal_at = None
    last_terminal_user = None
    for r in Result.query.all():
        for s in json.loads(r.stages_json or '[]'):
            if int(s.get('race_status', 0) or 0) == 0:
                continue
            sa = s.get('submitted_at')
            if sa and (last_terminal_at is None or sa > last_terminal_at):
                last_terminal_at, last_terminal_user = sa, r.username

    last_terminal = None
    if last_terminal_at:
        from datetime import datetime

        at = datetime.fromisoformat(last_terminal_at)
        owner = User.query.filter_by(username=last_terminal_user).first()
        last_terminal = {
            'days': max((now - at).days, 0),
            'driver': owner.display_name if owner else last_terminal_user,
        }

    return {
        'drivers': User.query.count(),
        'clubs': Club.query.count(),
        'active_clubs': len(active_clubs),
        'stages_driven': stages_driven,
        'survival_rate': survival_rate,
        'total_distance_km': total_distance_m / 1000.0,
        'total_distance_miles': total_distance_m / 1000.0 * 0.621371,
        'last_terminal': last_terminal,
        'recent': _recent_stage_times(0, 10),
    }


def _device_label_values(library, device, name) -> str:
    """Human input-device name (wheel name, else library/device fallback)."""
    if name:
        return name
    if library == 'lib_keyboard':
        return 'Keyboard'
    if library == 'lib_direct_input':
        return 'Wheel'
    return device or 'Unknown'


def _device_label(run: StageRun) -> str:
    """Human input-device name for a stage run (wheel name, else fallback)."""
    return _device_label_values(run.input_library, run.input_device, run.input_name)


def _format_play_seconds(total_s: int) -> str:
    h, rem = divmod(int(total_s or 0), 3600)
    m = rem // 60
    return f'{h}h {m}m' if h else f'{m}m'


def _profile_stats(user: User) -> dict:
    """Per-stage run stats aggregated from stage_runs.

    Empty dict when the driver has no recorded runs yet (the profile page then
    shows nothing). Values are computed, not stored — favorites aside, the
    profile always reflects the driver's full driving history on DR3."""
    from sqlalchemy import func, or_

    from ..scoring import vehicle_meta
    from dr2server.game_data import Location

    q = StageRun.query.filter_by(username=user.username)
    total = q.count()
    if not total:
        return {}

    finished = q.filter(StageRun.player_finished.is_(True)).count()
    distance_m = int(db.session.query(func.sum(StageRun.distance_m))
                     .filter_by(username=user.username).scalar() or 0)

    def _car_label(vid) -> str:
        """Car name; the class in parentheses only when another catalog car
        shares the same name."""
        from ..scoring import VEHICLES

        title, class_label = vehicle_meta(vid)
        if not class_label:
            return title
        same_name = sum(1 for m in VEHICLES.values() if str(m['name']) == title)
        return f'{title} ({class_label})' if same_name > 1 else title

    def _loc_label(lid) -> str:
        try:
            return Location(int(lid)).display_name
        except ValueError:
            return f'Location {lid}'

    def _top_driven(column, n=10):
        """Top cars/locations by total distance, only entries with >0 km."""
        rows = (db.session.query(column, func.sum(StageRun.distance_m),
                                 func.count(StageRun.id))
                .filter(StageRun.username == user.username, column.isnot(None))
                .group_by(column).all())
        scored = [(v, int(d or 0), int(c or 0)) for v, d, c in rows if int(d or 0) > 0]
        scored.sort(key=lambda r: (-r[1], -r[2]))
        return [(v, d) for v, d, _c in scored[:n]]

    top_cars = [{'label': _car_label(v), 'car': v, 'km': d / 1000.0}
                for v, d in _top_driven(StageRun.vehicle_id)]
    top_locations = [{'label': _loc_label(v), 'km': d / 1000.0}
                     for v, d in _top_driven(StageRun.location_id)]

    # Device + play counters come from the newest run that actually reported
    # them (half-merged rows carry none and must not blank the panel).
    latest_input = (q.filter(StageRun.input_library.isnot(None))
                    .order_by(StageRun.received_at.desc(), StageRun.id.desc()).first())
    latest_play = (q.filter(or_(StageRun.g_days_played > 0,
                                StageRun.g_seconds_played > 0,
                                StageRun.g_session_count > 0))
                   .order_by(StageRun.received_at.desc(), StageRun.id.desc()).first())

    # Per-device distance share (#57): group by hardware (library + device id),
    # label = the most common wheel name seen on that hardware. DNF/half rows
    # carry no trusted distance and drop out naturally.
    devices: dict[tuple, dict] = {}
    for lib, dev, name, dist in (
            db.session.query(StageRun.input_library, StageRun.input_device,
                             StageRun.input_name, StageRun.distance_m)
            .filter(StageRun.username == user.username,
                    StageRun.input_library.isnot(None),
                    StageRun.distance_m.isnot(None)).all()):
        g = devices.setdefault((lib, dev or ''), {'names': Counter(), 'dist': 0})
        if name:
            g['names'][name] += 1
        g['dist'] += int(dist)
    device_list = []
    total_dev_dist = sum(g['dist'] for g in devices.values())
    if total_dev_dist > 0:
        for (lib, dev), g in sorted(devices.items(), key=lambda kv: -kv[1]['dist']):
            label = (g['names'].most_common(1)[0][0] if g['names']
                     else _device_label_values(lib, dev or None, None))
            device_list.append({
                'label': label,
                'pct': round(g['dist'] / total_dev_dist * 100),
                'km': g['dist'] / 1000.0,
            })

    fav_car = _car_label(user.favorite_car_id) if user.favorite_car_id else ''
    fav_loc = _loc_label(user.favorite_location_id) if user.favorite_location_id else ''

    return {
        'runs': total,
        'pct_completed': round(finished / total * 100),
        'distance_km': distance_m / 1000.0,
        'top_cars': top_cars,
        'top_locations': top_locations,
        'fav_car': fav_car, 'fav_location': fav_loc,
        # Device + play counters from the newest run that reported them.
        'device': _device_label(latest_input) if latest_input else '',
        'devices': device_list,
        'days_played': int(latest_play.g_days_played or 0) if latest_play else 0,
        'seconds_played': (_format_play_seconds(latest_play.g_seconds_played or 0)
                           if latest_play else ''),
        'sessions': int(latest_play.g_session_count or 0) if latest_play else 0,
    }


def _car_page_data(vid: int) -> dict:
    """Everything the car page renders for one catalog vehicle id."""
    from ..cars_data import (
        car_image_url,
        car_specs,
        distance_driven_by_user,
        fastest_stages_by_location,
        terminal_stats,
    )
    from ..scoring import VEHICLES, vehicle_meta

    title, class_label = vehicle_meta(vid)
    specs = car_specs(vid)
    terminal = terminal_stats(vid)

    stats: list[list] = [['Car Class', class_label]]
    if specs:
        if specs.get('year'):
            stats.append(['Year', specs['year']])
        if specs.get('power') is not None:
            stats.append(['Power', f"{specs['power']} hp"])
        if specs.get('weight') is not None:
            stats.append(['Weight', f"{specs['weight']:,} kg"])
        if specs.get('engine_cc') is not None:
            cyl = f" · {specs['cyl']} cyl" if specs.get('cyl') else ''
            stats.append(['Engine', f"{specs['engine_cc']:,} cc{cyl}"])
        if specs.get('aspiration'):
            stats.append(['Aspiration', specs['aspiration']])
        if specs.get('transmission'):
            stats.append(['Gearbox', specs['transmission']])
    if terminal['total']:
        pct = terminal['dnf'] / terminal['total'] * 100
        stats.append(['Terminal damage',
                      f"{pct:.1f}% ({terminal['dnf']} of {terminal['total']})"])

    distance = distance_driven_by_user(vid)
    for row in distance:
        row['km_text'] = f"{row['km']:,.1f}"
    fastest = fastest_stages_by_location(vid)
    return {
        'vehicle_id': int(vid),
        'title': title,
        'class_label': class_label,
        'class_id': VEHICLES.get(vid, {}).get('class'),
        'image_url': car_image_url(vid),
        'specs': specs,
        'terminal': terminal,
        'stats': stats,
        'fastest_class': fastest['in_class'],
        'fastest_overall': fastest['overall'],
        'distance': distance,
    }
