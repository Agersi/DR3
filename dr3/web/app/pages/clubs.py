"""Club action handlers (POST) + shared club helpers.

The DR2 blueprint (app/preview.py) owns every page; this module keeps the
club action forms' POST endpoints — endpoint names unchanged so the dr2_*
templates keep working — plus the helpers preview.py borrows."""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    request,
    url_for,
)

from ..auth import verified_required
from ..clubs import (
    COOLDOWN_AFTER_CANCEL,
    COOLDOWN_AFTER_DENY,
    add_member,
    add_notification,
    clear_cooldown,
    clear_invite_notification,
    clear_join_request_notification,
    club_invites,
    club_is_visible_to,
    club_join_policy,
    club_reviewers,
    email_invite,
    email_join_approved,
    email_join_denied,
    email_join_request,
    enqueue_request,
    find_invite_link,
    get_user_by_name,
    pending_requests,
    remove_member,
    REQ_ALREADY_MEMBER,
    REQ_ALREADY_PENDING,
    REQ_COOLDOWN,
    REQ_OK,
    set_club_admins,
    set_club_invites,
    set_cooldown,
    set_pending_requests,
    user_has_invite,
    user_is_admin,
    user_is_member,
    user_is_owner,
)
from ..db import db
from ..events import event_is_active, event_is_upcoming, get_all_events
from ..models import (
    ChampionshipDraft,
    Club,
    ClubInvite,
    ClubStageState,
    Event,
    Result,
    utcnow,
)
from ..results_view import effective_end
from ..tables import (
    CAR_CLASS_ORDER,
    CAR_CLASSES,
    CONDITIONS_BY_LOCATION,
    MAX_CHAMP_EVENTS,
    MAX_EVENT_DAYS,
    MAX_RX_LAPS,
    MAX_STAGES_PER_EVENT,
    MIN_RX_LAPS,
    RX_CAR_CLASSES,
    RX_LOCATIONS,
    SERVICE_AREA_OPTIONS,
    STAGE_CAPS,
    STAGE_ROUTES,
    STAGES,
    SURFACE_DEG_OPTIONS,
    TYRE_COMPOUNDS,
    blank_stage,
    default_conditions_id_for_location,
)

clubs_bp = Blueprint('clubs', __name__)

_SAFE_USER_RE = re.compile(r'^[A-Za-z0-9_]{3,32}$')


def _load_club(club_id: str) -> Club:
    club = db.session.get(Club, club_id)
    if club is None:
        abort(404)
    return club


def _require_club_admin(club_id: str) -> Club:
    club = _load_club(club_id)
    if not user_is_admin(club, g.user.username):
        abort(403)
    return club


def _require_club_owner(club_id: str) -> Club:
    club = _load_club(club_id)
    if not user_is_owner(club, g.user.username):
        abort(403)
    return club


def _latest_club_event(club_id: str) -> dict | None:
    """The club's most recent championship (latest start_time, id tiebreak)."""
    events = [e for e in get_all_events()
              if e.get('club_id') == club_id and e.get('start_time')]

    def _ts(e):
        try:
            return datetime.fromisoformat(e['start_time']).timestamp()
        except (TypeError, ValueError):
            return 0.0

    return max(events, key=lambda e: (_ts(e), e['id'])) if events else None


def _championship_edit_context(club: Club, draft: dict) -> dict:
    return dict(
        club=club, draft=draft,
        rally_locs=sorted(loc for loc in STAGES if loc not in RX_LOCATIONS),
        rx_locs=sorted(loc for loc in STAGES if loc in RX_LOCATIONS),
        # All classes (rally + rallycross) are selectable for every event; the
        # editor lists them in Rally / Rallycross optgroups like locations.
        rally_car_classes=[c for c in CAR_CLASS_ORDER if c in CAR_CLASSES],
        rx_car_classes=[c for c in CAR_CLASS_ORDER if c in RX_CAR_CLASSES],
        conditions_by_location=CONDITIONS_BY_LOCATION,
        # Per-location fallback pick for the conditions dropdown (closest to
        # Daytime / Clear / Dry that the location ships lighting for).
        default_condition_by_location={
            loc: default_conditions_id_for_location(loc) for loc in STAGES
        },
        surface_deg_options=SURFACE_DEG_OPTIONS,
        service_area_options=SERVICE_AREA_OPTIONS,
        # Per-event allowed tyre compound pools (LO tyre rules).
        tyre_compounds=TYRE_COMPOUNDS,
        # RX circuits run several lapped stages on their single verified route,
        # so the route-count cap (and its editor hint) doesn't apply to them.
        stage_routes=STAGE_ROUTES,
        stage_caps={k: v for k, v in STAGE_CAPS.items() if k not in RX_LOCATIONS},
        blank_stage=blank_stage(),
        max_events=MAX_CHAMP_EVENTS, max_stages=MAX_STAGES_PER_EVENT,
        max_event_days=MAX_EVENT_DAYS,
        min_rx_laps=MIN_RX_LAPS, max_rx_laps=MAX_RX_LAPS,
    )


def _club_event_maps(clubs: list[Club], now: datetime) -> dict[str, dict]:
    """Per visible club, the live/upcoming championship that expires soonest.

    Returns {club_id: {'event': event_dict, 'live': bool}} — one pass over all
    events so the list page stays a single query per table."""
    ids = {c.id for c in clubs}
    best: dict[str, tuple[dict, datetime]] = {}
    for e in get_all_events():
        cid = e.get('club_id')
        if not cid or cid not in ids:
            continue
        if not (event_is_active(e, now) or event_is_upcoming(e, now)):
            continue
        # Live seasons count by their current leg's window end, not the last
        # leg's stored end_time (effective_end).
        end = effective_end(e, now)
        if end is None:
            continue
        cur = best.get(cid)
        if cur is None or end < cur[1]:
            best[cid] = (e, end)
    return {cid: {'event': e, 'live': event_is_active(e, now),
                  'end': e2.isoformat()}
            for cid, (e, e2) in best.items()}


def _onoff(value: str | None) -> bool | None:
    """Tri-state filter value: 'on' → True, 'off' → False, else not set."""
    v = (value or '').strip().lower()
    if v == 'on':
        return True
    if v == 'off':
        return False
    return None


@clubs_bp.route('/clubs', methods=['POST'])
@verified_required
def create_club():
    name = (request.form.get('name') or '').strip()
    desc = (request.form.get('description') or '').strip()
    visibility = (request.form.get('visibility') or 'public').strip().lower()
    join_policy = (request.form.get('join_policy') or 'open').strip().lower()
    if visibility not in ('public', 'private'):
        visibility = 'public'
    if join_policy not in ('open', 'approval'):
        join_policy = 'open'
    if not name:
        flash('Club name is required.', 'error')
        return redirect(_back_to_next() or url_for('preview.clubs'))
    if len(name) > 40:
        flash('Club name must be under 40 characters.', 'error')
        return redirect(_back_to_next() or url_for('preview.clubs'))

    cid = f'club-{secrets.token_hex(4)}'
    club = Club(id=cid, name=name, description=desc, created_by=g.user.id,
                visibility=visibility, join_policy=join_policy)
    db.session.add(club)
    db.session.flush()
    add_member(club, g.user)
    db.session.commit()
    flash(f'Club "{name}" created!', 'success')
    return redirect(_back_to_next() or url_for('preview.club', club_id=cid))


@clubs_bp.route('/clubs/<club_id>/edit', methods=['POST'])
@verified_required
def edit_club(club_id: str):
    club = _load_club(club_id)
    if not user_is_admin(club, g.user.username):
        abort(403)
    name = (request.form.get('name') or '').strip()
    desc = (request.form.get('description') or '').strip()
    visibility = (request.form.get('visibility') or 'public').strip().lower()
    join_policy = (request.form.get('join_policy') or 'open').strip().lower()
    if visibility not in ('public', 'private'):
        visibility = 'public'
    if join_policy not in ('open', 'approval'):
        join_policy = 'open'
    if not name:
        flash('Club name is required.', 'error')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    if len(name) > 40:
        flash('Club name must be under 40 characters.', 'error')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))

    club.name = name
    club.description = desc
    # Visibility decides who can find the club at all, so it stays with the
    # owner; an admin's submission leaves it as it was.
    if user_is_owner(club, g.user.username):
        club.visibility = visibility
    club.join_policy = join_policy
    db.session.commit()
    flash('Club updated.', 'success')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


# ── Join / request flow ──────────────────────────────────

def _back_to_next() -> str | None:
    """Return the form-submitted ``next`` field as a safe local redirect
    target, or None. Only same-origin paths are accepted (single leading
    slash, no scheme/backslash), with the SITE_URL subpath prefix restored
    when missing so raw redirects work under /rally on the VPS."""
    nxt = request.form.get('next') or ''
    if not nxt.startswith('/') or nxt.startswith('//') or '\\' in nxt or '://' in nxt:
        return None
    root = request.script_root.rstrip('/')
    if root and not nxt.startswith(root + '/'):
        nxt = root + nxt
    return nxt


@clubs_bp.route('/clubs/<club_id>/join', methods=['POST'])
@verified_required
def join_club(club_id: str):
    club = _load_club(club_id)
    if not club_is_visible_to(club, g.user):
        abort(404)
    uname = g.user.username
    outcome = ''
    if club_join_policy(club) == 'approval' and not user_is_admin(club, uname):
        outcome = enqueue_request(club, uname)
    else:
        if add_member(club, g.user):
            outcome = 'joined'
        else:
            outcome = 'already_member'
    db.session.commit()

    if outcome == 'joined':
        flash(f'Joined {club.name}!', 'success')
    elif outcome == REQ_OK:
        _post_request_notify(club, uname)
        flash(f'Requested to join {club.name}. A club admin will review your request.', 'success')
    elif outcome in (REQ_ALREADY_MEMBER, 'already_member'):
        flash('You are already a member of this club.', 'info')
    elif outcome == REQ_ALREADY_PENDING:
        flash('Your request is already pending approval.', 'info')
    elif outcome == REQ_COOLDOWN:
        flash('Please wait before requesting to join again.', 'warning')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


def _post_request_notify(club: Club, requester_username: str) -> None:
    """Notify + email every reviewer after a request was enqueued. Email only
    fires when add_notification wrote a fresh row, so a request/cancel/request
    loop produces at most one alert per cycle per reviewer."""
    requester = get_user_by_name(requester_username)
    for reviewer_name in club_reviewers(club):
        notif = add_notification(reviewer_name, {
            'type': 'club_join_request',
            'club_id': club.id,
            'from_username': requester_username,
        })
        # Commit before any email side-effect: a rollback in the except below
        # must not discard an already-written alert row.
        db.session.commit()
        if notif is None:
            continue
        reviewer = get_user_by_name(reviewer_name)
        if reviewer is None or requester is None:
            continue
        try:
            email_join_request(reviewer, requester, club)
        except Exception:
            db.session.rollback()


@clubs_bp.route('/clubs/<club_id>/request', methods=['POST'])
@verified_required
def request_join_club(club_id: str):
    club = _load_club(club_id)
    if not club_is_visible_to(club, g.user):
        abort(404)
    uname = g.user.username
    if user_is_owner(club, uname):
        flash('You already own this club.', 'info')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    outcome = enqueue_request(club, uname)
    db.session.commit()
    if outcome == REQ_OK:
        _post_request_notify(club, uname)
        flash(f'Requested to join {club.name}. A club admin will review your request.', 'success')
    elif outcome == REQ_ALREADY_MEMBER:
        flash('You are already a member of this club.', 'info')
    elif outcome == REQ_ALREADY_PENDING:
        flash('Your request is already pending approval.', 'info')
    elif outcome == REQ_COOLDOWN:
        flash('Please wait before requesting to join again.', 'warning')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/request/cancel', methods=['POST'])
@verified_required
def cancel_join_request(club_id: str):
    club = _load_club(club_id)
    uname = g.user.username
    reviewers = club_reviewers(club)
    reqs = pending_requests(club)
    new_pending = [r for r in reqs if r.get('username') != uname]
    canceled = len(new_pending) != len(reqs)
    if canceled:
        set_pending_requests(club, new_pending)
        set_cooldown(club, uname, COOLDOWN_AFTER_CANCEL)
        db.session.commit()
        for reviewer_name in reviewers:
            clear_join_request_notification(reviewer_name, club.id, uname)
        db.session.commit()
        flash('Join request canceled.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/requests/<username>/approve', methods=['POST'])
@verified_required
def approve_join_request(club_id: str, username: str):
    if not _SAFE_USER_RE.match(username):
        abort(400)
    club = _require_club_admin(club_id)
    reqs = pending_requests(club)
    if not any(r.get('username') == username for r in reqs):
        flash('No pending request from that user.', 'warning')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    reviewers = club_reviewers(club)
    set_pending_requests(club, [r for r in reqs if r.get('username') != username])
    clear_cooldown(club, username)
    requester = get_user_by_name(username)
    if requester is not None:
        add_member(club, requester)
    db.session.commit()

    add_notification(username, {'type': 'club_join_approved', 'club_id': club.id})
    if requester is not None:
        try:
            email_join_approved(requester, club)
        except Exception:
            db.session.rollback()
    for reviewer_name in reviewers:
        clear_join_request_notification(reviewer_name, club.id, username)
    db.session.commit()
    flash(f'Approved {username}.', 'success')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/requests/<username>/deny', methods=['POST'])
@verified_required
def deny_join_request(club_id: str, username: str):
    if not _SAFE_USER_RE.match(username):
        abort(400)
    club = _require_club_admin(club_id)
    reqs = pending_requests(club)
    if not any(r.get('username') == username for r in reqs):
        flash('No pending request from that user.', 'warning')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    reviewers = club_reviewers(club)
    set_pending_requests(club, [r for r in reqs if r.get('username') != username])
    set_cooldown(club, username, COOLDOWN_AFTER_DENY)
    db.session.commit()

    add_notification(username, {'type': 'club_join_denied', 'club_id': club.id})
    requester = get_user_by_name(username)
    if requester is not None:
        try:
            email_join_denied(requester, club)
        except Exception:
            db.session.rollback()
    for reviewer_name in reviewers:
        clear_join_request_notification(reviewer_name, club.id, username)
    db.session.commit()
    flash(f'Denied request from {username}.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/leave', methods=['POST'])
@verified_required
def leave_club(club_id: str):
    club = _load_club(club_id)
    uname = g.user.username
    if user_is_owner(club, uname):
        flash("You can't leave a club you own.", 'warning')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    left = remove_member(club, uname)
    admins = [a for a in json.loads(club.admins_json or '[]') if a != uname]
    if len(admins) != len(json.loads(club.admins_json or '[]')):
        set_club_admins(club, admins)
    db.session.commit()
    if left:
        flash(f'Left {club.name}.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


# ── Roles (owner / admin) ────────────────────────────────

@clubs_bp.route('/clubs/<club_id>/admins/<username>/promote', methods=['POST'])
@verified_required
def promote_club_admin(club_id: str, username: str):
    """Only the owner makes a member an admin."""
    if not _SAFE_USER_RE.match(username):
        abort(400)
    club = _load_club(club_id)
    if not user_is_owner(club, g.user.username):
        abort(403)
    if user_is_owner(club, username):
        outcome = 'owner'
    elif not user_is_member(club, username):
        outcome = 'not_member'
    elif username in json.loads(club.admins_json or '[]'):
        outcome = 'already'
    else:
        set_club_admins(club, json.loads(club.admins_json or '[]') + [username])
        db.session.commit()
        add_notification(username, {
            'type': 'club_admin_granted', 'club_id': club.id,
            'club_name': club.name, 'from_username': g.user.username,
        })
        db.session.commit()
        flash(f'{username} is now an admin of {club.name}.', 'success')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))

    if outcome == 'owner':
        flash('The club owner is already an admin.', 'info')
    elif outcome == 'already':
        flash(f'{username} is already an admin.', 'info')
    else:
        flash(f'{username} is not a member of this club.', 'warning')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/admins/<username>/demote', methods=['POST'])
@verified_required
def demote_club_admin(club_id: str, username: str):
    """Only the owner removes the admin role."""
    if not _SAFE_USER_RE.match(username):
        abort(400)
    club = _load_club(club_id)
    if not user_is_owner(club, g.user.username):
        abort(403)
    admins = json.loads(club.admins_json or '[]')
    demoted = username in admins
    if demoted:
        set_club_admins(club, [a for a in admins if a != username])
        db.session.commit()
        add_notification(username, {
            'type': 'club_admin_revoked', 'club_id': club.id,
            'club_name': club.name, 'from_username': g.user.username,
        })
        db.session.commit()
        flash(f'{username} is no longer an admin.', 'info')
    else:
        flash(f'{username} is not an admin of this club.', 'warning')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


# ── Invites (direct + shareable link) ────────────────────

@clubs_bp.route('/clubs/<club_id>/invite', methods=['POST'])
@verified_required
def invite_to_club(club_id: str):
    """Admin invites a specific user by username."""
    club = _require_club_admin(club_id)
    invitee_name = (request.form.get('username') or '').strip()
    if not invitee_name:
        flash('Username is required.', 'error')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    if not _SAFE_USER_RE.match(invitee_name):
        flash('Invalid username.', 'error')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    invitee = get_user_by_name(invitee_name)
    if invitee is None:
        flash(f'No user named {invitee_name}.', 'error')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))

    outcome = ''
    if invitee_name == g.user.username:
        outcome = 'self'
    elif user_is_member(club, invitee_name):
        outcome = 'already_member'
    elif user_has_invite(club, invitee_name):
        outcome = 'already_invited'
    else:
        invs = club_invites(club)
        invs.append({
            'username': invitee_name,
            'invited_by': g.user.username,
            'created_at': utcnow().isoformat(),
        })
        set_club_invites(club, invs)
        # An invite is admin-driven, so any prior cooldown the user had is moot.
        clear_cooldown(club, invitee_name)
        db.session.commit()
        outcome = 'invited'

    if outcome == 'invited':
        notif = add_notification(invitee_name, {
            'type': 'club_invite', 'club_id': club.id,
            'from_username': g.user.username,
        })
        db.session.commit()
        if notif is not None:
            try:
                email_invite(invitee, g.user, club)
            except Exception:
                db.session.rollback()
        flash(f'Invited {invitee_name}.', 'success')
    elif outcome == 'self':
        flash('You cannot invite yourself.', 'warning')
    elif outcome == 'already_member':
        flash(f'{invitee_name} is already a member.', 'info')
    else:
        flash(f'{invitee_name} has already been invited.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/invites/<username>/cancel', methods=['POST'])
@verified_required
def cancel_invite(club_id: str, username: str):
    if not _SAFE_USER_RE.match(username):
        abort(400)
    club = _require_club_admin(club_id)
    invs = club_invites(club)
    new_invs = [i for i in invs if i.get('username') != username]
    if len(new_invs) != len(invs):
        set_club_invites(club, new_invs)
        db.session.commit()
        clear_invite_notification(username, club.id)
        db.session.commit()
        flash(f'Invite to {username} canceled.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/invite/accept', methods=['POST'])
@verified_required
def accept_invite(club_id: str):
    club = _load_club(club_id)
    uname = g.user.username
    if not user_has_invite(club, uname):
        flash('You do not have a pending invite to this club.', 'warning')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    set_club_invites(club, [i for i in club_invites(club) if i.get('username') != uname])
    set_pending_requests(club, [r for r in pending_requests(club) if r.get('username') != uname])
    clear_cooldown(club, uname)
    add_member(club, g.user)
    db.session.commit()
    clear_invite_notification(uname, club.id)
    db.session.commit()
    flash(f'Joined {club.name}.', 'success')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/invite/decline', methods=['POST'])
@verified_required
def decline_invite(club_id: str):
    club = _load_club(club_id)
    uname = g.user.username
    invs = club_invites(club)
    new_invs = [i for i in invs if i.get('username') != uname]
    if len(new_invs) != len(invs):
        set_club_invites(club, new_invs)
        db.session.commit()
        clear_invite_notification(uname, club.id)
        db.session.commit()
        flash('Invite declined.', 'info')
    return redirect(_back_to_next() or url_for('preview.clubs'))


@clubs_bp.route('/clubs/<club_id>/invite-link', methods=['POST'])
@verified_required
def create_invite_link(club_id: str):
    club = _require_club_admin(club_id)
    active = (ClubInvite.query.filter_by(club_id=club.id)
              .filter(ClubInvite.revoked_at.is_(None)).first())
    if active is not None:
        flash('This club already has an active invite link.', 'info')
        return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))
    link = ClubInvite(token=secrets.token_urlsafe(24), club_id=club.id, created_by=g.user.id)
    db.session.add(link)
    db.session.commit()
    flash('Invite link created.', 'success')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/invite-link/<token>/revoke', methods=['POST'])
@verified_required
def revoke_invite_link(club_id: str, token: str):
    """Mark revoked rather than drop the row so the audit history is preserved."""
    club = _require_club_admin(club_id)
    link = ClubInvite.query.filter_by(club_id=club.id, token=token).first()
    if link is not None and link.revoked_at is None:
        link.revoked_at = utcnow()
        db.session.commit()
        flash('Invite link revoked.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club_id))


@clubs_bp.route('/clubs/<club_id>/join/<token>', methods=['POST'])
@verified_required
def join_via_invite_link(club_id: str, token: str):
    """Accept a shareable invite link and join (the "you've been invited"
    landing page is the DR2 blueprint's club_invite_landing twin)."""
    club = _load_club(club_id)
    if find_invite_link(club.id, token) is None:
        abort(404)
    joined = add_member(club, g.user)
    set_pending_requests(club, [r for r in pending_requests(club) if r.get('username') != g.user.username])
    set_club_invites(club, [i for i in club_invites(club) if i.get('username') != g.user.username])
    clear_cooldown(club, g.user.username)
    db.session.commit()
    if joined:
        flash(f'Joined {club.name}.', 'success')
    else:
        flash('You are already a member of this club.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club.id))


# ── Championship / club deletion ─────────────────────────

def _offset_label(offset: timedelta) -> str:
    """Offset from the championship start, e.g. 'Day 2' or '36h 30m'."""
    total_h = int(offset.total_seconds() // 3600)
    days, hours = divmod(total_h, 24)
    if days:
        return f'Day {days}' + (f', {hours}h' if hours else '')
    if hours:
        mins = int(offset.total_seconds() % 3600 // 60)
        return f'{hours}h' + (f' {mins:02d}m' if mins else '')
    return f'{int(offset.total_seconds() // 60)}m'


def countdown_text(dt_str: str) -> str:
    try:
        dt = datetime.fromisoformat(dt_str)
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
    except Exception:
        return dt_str


def _parse_start(form) -> tuple[str, datetime | None]:
    """Resolve the picked start instant to a naive-UTC datetime.

    The preview page posts the picked instant as epoch seconds so the viewer's
    timezone survives the trip; fall back to the raw ISO field (treated as UTC)
    when JS is unavailable."""
    start_at = (form.get('start_at') or '').strip()
    start_epoch = (form.get('start_at_epoch') or '').strip()
    if start_epoch:
        try:
            return start_at, datetime.fromtimestamp(float(start_epoch), tz=timezone.utc).replace(tzinfo=None)
        except (ValueError, OSError, OverflowError):
            pass
    if not start_at:
        return '', None
    try:
        dt = datetime.fromisoformat(start_at)
    except ValueError:
        return start_at, None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return start_at, dt


def _require_club_event(club_id: str, event_id: str) -> dict:
    from ..events import get_event

    event = get_event(event_id)
    if not event or event.get('club_id') != club_id:
        abort(404)
    return event


@clubs_bp.route('/clubs/<club_id>/championship/<event_id>/delete', methods=['POST'])
@verified_required
def championship_delete(club_id: str, event_id: str):
    club = _require_club_admin(club_id)
    event = _require_club_event(club_id, event_id)
    # Children first: club_stage_states points at the event with a plain FK.
    for s in ClubStageState.query.filter_by(event_id=event_id).all():
        db.session.delete(s)
    for r in Result.query.filter_by(event_id=event_id).all():
        db.session.delete(r)
    e = db.session.get(Event, event_id)
    if e is not None:
        db.session.delete(e)
    db.session.commit()
    flash(f'Championship "{event.get("name", event_id)}" deleted.', 'info')
    return redirect(_back_to_next() or url_for('preview.club', club_id=club.id))


@clubs_bp.route('/clubs/<club_id>/delete', methods=['POST'])
@verified_required
def club_delete(club_id: str):
    club = _require_club_owner(club_id)
    # Children first: results, events, drafts and invite links point at the
    # club (or its events) with plain FKs; members cascade via Club.members.
    event_ids = [e.id for e in Event.query.filter_by(club_id=club.id).all()]
    if event_ids:
        for s in ClubStageState.query.filter(ClubStageState.event_id.in_(event_ids)).all():
            db.session.delete(s)
        for r in Result.query.filter(Result.event_id.in_(event_ids)).all():
            db.session.delete(r)
    for e in Event.query.filter_by(club_id=club.id).all():
        db.session.delete(e)
    for d in ChampionshipDraft.query.filter_by(club_id=club.id).all():
        db.session.delete(d)
    for inv in ClubInvite.query.filter_by(club_id=club.id).all():
        db.session.delete(inv)
    db.session.delete(club)
    db.session.commit()
    flash(f'Club "{club.name}" deleted.', 'info')
    return redirect(_back_to_next() or url_for('preview.clubs'))
