"""End-to-end smoke test: register -> verify -> login -> token -> game API -> cron.

Run:  .venv\\Scripts\\python.exe smoke_test.py   (from dr3/web)
Uses a throwaway SQLite DB; wipes it first.
"""
from __future__ import annotations

import base64
import html as _html
import json
import os
import re
import shutil
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / 'smoke.db'
if DB_PATH.exists():
    DB_PATH.unlink()
UPLOAD_DIR_PATH = HERE / 'smoke_uploads'   # /upload page scratch (gitignored)
if UPLOAD_DIR_PATH.exists():
    shutil.rmtree(UPLOAD_DIR_PATH)

os.environ['SECRET_KEY'] = 'smoke-test-key'
os.environ['DATABASE_URL'] = f'sqlite:///{DB_PATH}'
os.environ['CRON_API_KEY'] = 'smoke-cron-key'
os.environ['DR3_DISABLE_CSRF'] = '1'
os.environ['UPLOAD_DIR'] = str(UPLOAD_DIR_PATH)
os.environ['AUTO_JOIN_CLUB_ID'] = 'club-autojoin-test'
# The suite logs in/registers far more than the production brute-force budget
# allows from one IP — raise the limits (the dedicated rate-limit check lowers
# them again via app.config for its own requests).
os.environ['DR3_RL_LOGIN_MAX'] = '100000'
os.environ['DR3_RL_REGISTER_MAX'] = '100000'
os.environ['DR3_RL_FORGOT_MAX'] = '100000'
os.environ.pop('SESSION_COOKIE_SECURE', None)

sys.path.insert(0, str(HERE))

from app import create_app  # noqa: E402
from app.auth import create_user  # noqa: E402
from app.db import db  # noqa: E402
from app.models import Club as _AjClub, ClubMember as _AjMember, User, utcnow  # noqa: E402


def main() -> int:
    app = create_app()
    client = app.test_client()
    failures: list[str] = []

    def check(name: str, cond: bool, extra: str = '') -> None:
        status = 'ok' if cond else 'FAIL'
        print(f'[{status}] {name}' + (f' — {extra}' if extra and not cond else ''))
        if not cond:
            failures.append(name)

    import struct as _struct
    import zlib as _zlib

    def _make_ghost_b64(sectors_ms, total_ms, penalty_ms=0):
        """Build a minimal valid GHST v7 blob (meta TLV only, no samples)."""
        # TLV: tag 0x03 (sector_times), tag 0x04 (total), tag 0x10 (penalty)
        sector_bytes = _struct.pack('<%dI' % len(sectors_ms), *sectors_ms)
        tlv = b''
        tlv += bytes([0x03, len(sector_bytes)]) + sector_bytes
        tlv += bytes([0x04, 4]) + _struct.pack('<I', total_ms)
        if penalty_ms:
            tlv += bytes([0x10, 4]) + _struct.pack('<I', penalty_ms)
        meta_size = len(tlv)
        # GHST: magic(4) + u32 body_size(4) + version(1) + track_mask varint(1=0) + meta_size(2) + tlv
        body = bytes([7]) + bytes([0]) + _struct.pack('<H', meta_size) + tlv
        ghst = b'GHST' + _struct.pack('<I', len(body)) + body
        # Wrapper: u64 LE size + zlib compressed
        comp = _zlib.compress(ghst)
        return base64.b64encode(_struct.pack('<Q', len(ghst)) + comp).decode()

    # 0. fixture club for the signup auto-join check
    with app.app_context():
        owner = create_user('autojoinowner', 'autojoinowner@example.com', 'password123',
                            email_verified=True)
        db.session.add(_AjClub(id='club-autojoin-test', name='Auto Join Test',
                               description='', visibility='public', join_policy='open',
                               created_by=owner.id))
        db.session.commit()

    # 1. register
    r = client.post('/register', data={
        'username': 'smokedriver', 'email': 'smoke@example.com',
        'password': 'password123', 'confirm': 'password123',
        'display_name': 'Smoke Driver', 'country': 'Sweden',
    }, follow_redirects=False)
    check('register redirects to login', r.status_code == 302, f'status={r.status_code}')

    # 1b. register page offers a country select menu (backlog #40)
    r = client.get('/register')
    reg_html = r.get_data(as_text=True)
    check('register page has country select menu',
          '<select id="register-country"' in reg_html
          and 'value="Denmark"' in reg_html and 'value="United States"' in reg_html
          and 'value="Wales"' in reg_html and 'value="Scotland"' in reg_html,
          f'status={r.status_code}')

    with app.app_context():
        user = User.query.filter_by(username='smokedriver').first()
        check('user row created', user is not None)
        verify_token = user.verify_token if user else ''
        m = (_AjMember.query.filter_by(club_id='club-autojoin-test')
             .filter_by(user_id=user.id).first()) if user else None
        check('new signup auto-joined the configured club',
              m is not None and m.role == 'member')

    # 2. verify email (root DR2 twin — lands on the account page)
    r = client.get(f'/verify_email/{verify_token}', follow_redirects=True)
    check('verify email lands on account', '/account' in r.request.path, r.request.path)

    # 3. login (fresh session; root DR2 handler redirects to home)
    client.post('/logout')
    r = client.post('/login', data={'username': 'smokedriver', 'password': 'password123'},
                    follow_redirects=False)
    check('login redirects to home', r.status_code == 302 and r.headers.get('Location', '').rstrip('/') in ('', '/'),
          f"loc={r.headers.get('Location')}")

    # 3b. account page: country select preselects the stored value (backlog #40)
    r = client.get('/account')
    acc_html = r.get_data(as_text=True)
    check('account page country select preselects current country',
          '<option value="Sweden" selected' in acc_html, f'status={r.status_code}')

    r = client.get('/profile/smokedriver')
    prof_html = r.get_data(as_text=True)
    check('profile page shows country flag',
          'sweden-flag.png' in prof_html and 'Sweden' in prof_html,
          f'status={r.status_code}')

    # 4. generate game token
    r = client.post('/api/token/generate', follow_redirects=False)
    check('token generate redirects', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        u = User.query.filter_by(username='smokedriver').first()
        from app.models import GameToken
        gt = GameToken.query.filter_by(user_id=u.id, revoked_at=None).first()
        token = gt.token if gt else ''
    check('token issued with dr3_ prefix', token.startswith('dr3_'), token[:8])

    # Legacy df_-prefixed tokens (issued before the dr3_ rename) must keep working
    legacy_token = 'df_' + 'a' * 43
    with app.app_context():
        db.session.add(GameToken(user_id=u.id, token=legacy_token))
        db.session.commit()
    r = client.get('/api/game/token-test', headers={'Authorization': f'Bearer {legacy_token}'})
    j = r.get_json() or {}
    check('legacy df_ token still authenticates',
          j.get('ok') is True and j.get('username') == 'smokedriver', str(j))

    headers = {'Authorization': f'Bearer {token}'}

    # 5. game API: token-test, profile
    r = client.get('/api/game/token-test', headers=headers)
    j = r.get_json() or {}
    check('token-test ok', j.get('ok') is True and j.get('username') == 'smokedriver', str(j))

    r = client.get('/api/game/profile', headers=headers)
    j = r.get_json() or {}
    check('profile ok + currency seeded',
          j.get('ok') is True and j.get('soft_currency') == 500000 and j.get('garage_slots') == 8, str(j))

    # 5b. in-game account endpoints (LO sign-in / registration)
    r = client.post('/api/game/register', json={
        'username': 'ingamedriver', 'email': 'InGame@Example.com',
        'password': 'password123',
    })
    j = r.get_json() or {}
    check('game register 201 + token',
          r.status_code == 201 and j.get('ok') is True
          and str(j.get('token', '')).startswith('dr3_')
          and j.get('username') == 'ingamedriver', f'{r.status_code} {j}')
    game_token = j.get('token', '')

    with app.app_context():
        gu = User.query.filter_by(username='ingamedriver').first()
        check('game register: email lowercased + unverified',
              gu is not None and gu.email == 'ingame@example.com'
              and gu.email_verified is False)
        gts = GameToken.query.filter_by(user_id=gu.id).all() if gu else []
        check('game register: exactly one active token, matches response',
              len(gts) == 1 and gts[0].token == game_token and gts[0].revoked_at is None)
        gm = (_AjMember.query.filter_by(club_id='club-autojoin-test')
              .filter_by(user_id=gu.id).first()) if gu else None
        check('game register: auto-joined the configured club',
              gm is not None and gm.role == 'member')

    # The token is drivable before the email is verified (game auth ignores it)
    r = client.get('/api/game/token-test', headers={'Authorization': f'Bearer {game_token}'})
    j = r.get_json() or {}
    check('game token valid before email verification',
          j.get('ok') is True and j.get('username') == 'ingamedriver', str(j))

    # Login by email (the DLL's field name) returns the SAME active token
    r = client.post('/api/game/login', json={
        'email': 'INGAME@example.com', 'password': 'password123'})
    j = r.get_json() or {}
    check('game login by email 200 + same token',
          r.status_code == 200 and j.get('ok') is True
          and j.get('token') == game_token
          and j.get('username') == 'ingamedriver', f'{r.status_code} {j}')

    # Login by username (no '@') works too
    r = client.post('/api/game/login', json={
        'email': 'InGameDriver', 'password': 'password123'})
    j = r.get_json() or {}
    check('game login by username 200 + same token',
          r.status_code == 200 and j.get('token') == game_token, f'{r.status_code} {j}')

    with app.app_context():
        gu = User.query.filter_by(username='ingamedriver').first()
        gts = GameToken.query.filter_by(user_id=gu.id).all() if gu else []
        check('game login did not mint extra tokens', len(gts) == 1, str(len(gts)))

    r = client.post('/api/game/login', json={
        'email': 'ingame@example.com', 'password': 'wrong-password'})
    j = r.get_json() or {}
    check('game login wrong password 401 invalid_credentials',
          r.status_code == 401 and j.get('error') == 'invalid_credentials', f'{r.status_code} {j}')

    r = client.post('/api/game/login', json={'email': 'ingame@example.com'})
    check('game login missing password 401 invalid_credentials',
          r.status_code == 401 and (r.get_json() or {}).get('error') == 'invalid_credentials',
          str(r.status_code))

    # Register conflicts + validation
    r = client.post('/api/game/register', json={
        'username': 'ingamedriver', 'email': 'other@example.com',
        'password': 'password123'})
    j = r.get_json() or {}
    check('game register duplicate username 409 username_taken',
          r.status_code == 409 and j.get('error') == 'username_taken', f'{r.status_code} {j}')

    r = client.post('/api/game/register', json={
        'username': 'freshdriver1', 'email': 'InGame@Example.com',
        'password': 'password123'})
    j = r.get_json() or {}
    check('game register duplicate email 409 email_taken',
          r.status_code == 409 and j.get('error') == 'email_taken', f'{r.status_code} {j}')

    for payload, err in (
        ({'username': 'ab', 'email': 'x@example.com', 'password': 'password123'}, 'invalid_username'),
        ({'username': 'a' * 33, 'email': 'x@example.com', 'password': 'password123'}, 'invalid_username'),
        ({'username': 'has space', 'email': 'x@example.com', 'password': 'password123'}, 'invalid_username'),
        ({'username': 'validname1', 'email': 'nope', 'password': 'password123'}, 'invalid_email'),
        ({'username': 'validname1', 'email': 'a@b.co.uk', 'password': 'short'}, 'weak_password'),
    ):
        r = client.post('/api/game/register', json=payload)
        j = r.get_json() or {}
        check(f'game register {err} -> 422 + message',
              r.status_code == 422 and j.get('error') == err and bool(j.get('message')),
              f'{r.status_code} {j}')

    # 6. cron no longer generates official dailies/weeklies/monthlies
    r = client.post('/api/cron', headers={'X-Cron-Key': 'smoke-cron-key'})
    j = r.get_json() or {}
    check('cron ok + no generated events',
          j.get('ok') is True and j.get('created') == [], str(j))

    # 7. stage API on a temporary non-system event
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        stage = {
            'name': 'Smoke Stage', 'track_id': 10, 'distance_km': 10.0,
            'conditions_id': 5, 'conditions': 'Wet',
            'surface_deg': 'Medium', 'service_area': 'Medium',
        }
        # Two stages so flat indices 0 AND 1 are in-bounds — W1 bounds-checks
        # submissions against the leg layout (the old code accepted any index).
        stage2 = dict(stage, name='Smoke Stage 2', track_id=11)
        db.session.add(Event(
            id='smoke-stage-event', schema_version=2, name='Smoke Stage Event',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([stage, stage2]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [stage, stage2],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid = 'smoke-stage-event'
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid, 'stage_index': 0, 'event_index': 0,
        'livery_id': 1, 'tuning_setup_b64': 'dHVuaW5n', 'tyre_compound': 2,
        'tyres_remaining': 3, 'nationality_id': 1, 'vehicle_id': 1,
    })
    check('stage-begin ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 421234, 'penalties_ms': 5000,
        'vehicle_id': 1, 'race_status': 0,
    })
    j = r.get_json() or {}
    check('stage-complete ok + position 1',
          j.get('ok') is True and j.get('position') == 1, str(j))

    # partial re-submit must not clobber tuning from stage-begin
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 419000,
    })
    j = r.get_json() or {}
    check('partial stage-complete ok', j.get('ok') is True, str(j))

    # 7b. DNF fallback (LO 0.7.43): race_status != 0 + partial splits + percent
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        dstage = {
            'name': 'DNF Stage', 'track_id': 12, 'distance_km': 8.0,
            'conditions_id': 5, 'conditions': 'Wet',
            'surface_deg': 'Medium', 'service_area': 'Medium',
        }
        db.session.add(Event(
            id='smoke-dnf-percent-event', schema_version=2, name='Smoke DNF Percent Event',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([dstage]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [dstage],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-dnf-percent-event', 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'splits': [41.25, 97.8],
        'percent_of_stage_completed': 63.27,
    })
    j = r.get_json() or {}
    check('DNF stage-complete ok (race_status=5 + partial splits)',
          j.get('ok') is True, str(j))

    with app.app_context():
        from app.models import Result as DnfClubResult
        raw = db.session.query(DnfClubResult).filter_by(
            event_id='smoke-dnf-percent-event', username='smokedriver').first()
        st0 = (json.loads(raw.stages_json or '[]') or [{}])[0] if raw else {}
        check('DNF: percent stored as sent (63.27)',
              st0.get('percent_of_stage_completed') == 63.27, str(st0))
        check('DNF: partial splits stored',
              st0.get('splits') == [41.25, 97.8], str(st0.get('splits')))
        check('DNF: race_status stored', st0.get('race_status') == 5, str(st0))

    # Out-of-range percent is rejected (and the run is not stored)
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-dnf-percent-event', 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 185000, 'race_status': 5,
        'percent_of_stage_completed': 150,
    })
    j = r.get_json() or {}
    check('DNF: out-of-range percent rejected',
          r.status_code == 400 and j.get('error') == 'invalid percent_of_stage_completed',
          f'{r.status_code} {j}')

    with app.app_context():
        from app.models import Event as DnfPercentEvent
        from app.models import Result as DnfClubResult2
        raw = db.session.query(DnfClubResult2).filter_by(
            event_id='smoke-dnf-percent-event', username='smokedriver').first()
        st0 = (json.loads(raw.stages_json or '[]') or [{}])[0] if raw else {}
        check('DNF: rejected run did not clobber stored percent',
              st0.get('percent_of_stage_completed') == 63.27, str(st0))
        # Drop the synthetic run so later sections see a pristine DB — its
        # submitted_at slot would otherwise surface in /api/home/recent-times.
        db.session.query(DnfClubResult2).filter_by(
            event_id='smoke-dnf-percent-event', username='smokedriver').delete()
        db.session.query(DnfPercentEvent).filter_by(
            id='smoke-dnf-percent-event').delete()
        db.session.commit()

    # 7c. DNF fallback guard (LO < 0.7.47 keys the fallback on the leg's
    # close-out stage instead of the wrecked one): re-key over a fresh marker,
    # reject when unidentifiable, accept provably-correct keying.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event
        from dr2server.stage_limits import stage_limit_ms
        now = utcnow()
        gstage = lambda n, tid: {  # noqa: E731
            'name': f'Guard Stage {n}', 'track_id': tid, 'distance_km': 8.0,
            'conditions_id': 5, 'conditions': 'Wet',
            'surface_deg': 'Medium', 'service_area': 'Medium'}
        # Real catalog tracks (stage_time_limits.csv) so the bogey-aware
        # completion check has known limits to compare against.
        gstages = [gstage(1, 507), gstage(2, 511), gstage(3, 513)]
        limits = {tid: stage_limit_ms(tid) for tid in (507, 511, 513)}
        check('guard fixture: known stage limits',
              all(v > 0 for v in limits.values()), str(limits))
        db.session.add(Event(
            id='smoke-dnf-guard-event', schema_version=2, name='Smoke DNF Guard Event',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps(gstages), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': gstages,
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    geid = 'smoke-dnf-guard-event'
    # Stage 0 genuinely finished; stage 1 got the post-wreck pre-persist
    # (exactly the limit, rs=0); the close-out marker flags 1..2 and stamps
    # submitted_at on the wrecked stage (1).
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 421000, 'vehicle_id': 1, 'race_status': 0,
    })
    check('guard: stage 0 clean finish ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': limits[511],
    })
    check('guard: stage 1 pre-persist ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'mark_dnf': True, 'race_status': 5,
        'dnf_stages': [{'stage_index': 1, 'time_ms': limits[511]},
                       {'stage_index': 2, 'time_ms': limits[513]}],
    })
    check('guard: close-out marker ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # Mis-keyed fallback (LO < 0.7.47): keyed on the leg's last stage (2) but
    # the wreck was stage 1 — must be re-keyed onto 1, leaving slot 2 as the
    # marker fill-in, and burn exactly one attempt.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid, 'username': 'smokedriver', 'stage_index': 2,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'percent_of_stage_completed': 63.27,
    })
    j = r.get_json() or {}
    check('guard: mis-keyed fallback accepted (re-keyed)',
          j.get('ok') is True, str(j))
    with app.app_context():
        from app.models import Result as GuardResult
        raw = db.session.query(GuardResult).filter_by(
            event_id=geid, username='smokedriver').first()
        g = json.loads(raw.stages_json or '[]')
        check('guard: partial data landed on the wrecked stage (1)',
              g[1].get('percent_of_stage_completed') == 63.27
              and g[1].get('time_ms') == 185000
              and g[1].get('race_status') == 5, str(g[1]))
        check('guard: close-out slot (2) kept its marker fill-in',
              g[2].get('time_ms') == limits[513]
              and 'percent_of_stage_completed' not in g[2], str(g[2]))
        check('guard: exactly one attempt burned',
              raw.attempts_used == 1, str(raw.attempts_used))

    # Unidentifiable keying (no marker, a pre-persist limit sits before the
    # claimed stage) must be rejected without touching any slot.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event
        now = utcnow()
        db.session.add(Event(
            id='smoke-dnf-guard-event-2', schema_version=2, name='Smoke DNF Guard Event 2',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps(gstages), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': gstages,
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    geid2 = 'smoke-dnf-guard-event-2'
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid2, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 421000, 'vehicle_id': 1, 'race_status': 0,
    })
    check('guard2: stage 0 clean finish ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid2, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': limits[511],
    })
    check('guard2: stage 1 pre-persist ok (no marker follows)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid2, 'username': 'smokedriver', 'stage_index': 2,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'percent_of_stage_completed': 63.27,
    })
    j = r.get_json() or {}
    check('guard2: unidentifiable mis-keyed fallback rejected',
          r.status_code == 422 and j.get('error') == 'dnf fallback stage mismatch',
          f'{r.status_code} {j}')
    with app.app_context():
        from app.models import Result as GuardResult2
        raw = db.session.query(GuardResult2).filter_by(
            event_id=geid2, username='smokedriver').first()
        g = json.loads(raw.stages_json or '[]')
        # A rejected POST is never committed — slot 2 may not exist at all.
        slot2 = g[2] if len(g) > 2 else {}
        check('guard2: close-out slot (2) untouched by the reject',
              (slot2.get('time_ms') or 0) == 0 and raw.attempts_used in (0, None),
              f'{str(slot2)} attempts={raw.attempts_used}')

    # Provably-correct keying without any marker: every earlier slot of the
    # leg is a real finish, so the fallback may land where it claims.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid2, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'percent_of_stage_completed': 47.07,
    })
    j = r.get_json() or {}
    check('guard2: correctly-keyed fallback accepted (no marker needed)',
          j.get('ok') is True, str(j))
    with app.app_context():
        from app.models import Result as GuardResult3
        raw = db.session.query(GuardResult3).filter_by(
            event_id=geid2, username='smokedriver').first()
        g = json.loads(raw.stages_json or '[]')
        check('guard2: percent stored on the claimed stage (1)',
              g[1].get('percent_of_stage_completed') == 47.07
              and g[1].get('time_ms') == 185000, str(g[1]))

    # Partial-splits hand-off (LO 0.7.47+ DNF fallback): the fallback POST may
    # carry the wrecked stage's completed-segment splits, and the /lo/ merge
    # flush is an independent channel — row and POST can land in either order.
    # Both must end with the splits on the run's stage_runs row.

    # Ordering A — flush first: a splitless row already sits at the wrecked
    # slot; the fallback POST's splits must be copied onto it.
    with app.app_context():
        from app.models import StageRun as GuardStageRun
        db.session.add(GuardStageRun(
            username='smokedriver', event_id=geid2, source_type='club',
            event_index=0, stage_index=1, flat_stage_index=1,
            track_id=511, time_ms=185000, player_finished=False,
            player_end_status=4))
        db.session.commit()
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid2, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'percent_of_stage_completed': 47.07,
        'splits': [95.5, 89.5],
    })
    check('dnf-splits: flush-first fallback POST accepted',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        from app.models import StageRun as GuardStageRun2
        _row = db.session.query(GuardStageRun2).filter_by(
            username='smokedriver', event_id=geid2,
            flat_stage_index=1).first()
        check('dnf-splits: flush-first row patched with the POSTed splits',
              _row is not None
              and json.loads(_row.splits_json or '[]') == [95.5, 89.5],
              f'row={_row}')

    # Ordering B — POST first: no stage_runs row yet; the flush that follows
    # must backfill its splits from the results entry the POST stored.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event as GuardEvent3
        now = utcnow()
        db.session.add(GuardEvent3(
            id='smoke-dnf-guard-event-3', schema_version=2,
            name='Smoke DNF Guard Event 3', type='daily',
            location='Lydden Hill', car_class='Gravel 1', surface='Gravel',
            conditions='Wet', stages_json=json.dumps(gstages),
            settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': gstages}]),
            start_time=now - timedelta(minutes=5),
            end_time=now + timedelta(hours=1), active=True, featured=False,
            club_id=None, system=False))
        db.session.commit()
    geid3 = 'smoke-dnf-guard-event-3'
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid3, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 421000, 'vehicle_id': 1, 'race_status': 0,
    })
    check('dnf-splits: ordering-B stage 0 clean finish ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': geid3, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 185000, 'penalties_ms': 2000,
        'vehicle_id': 1, 'race_status': 5,
        'percent_of_stage_completed': 47.07,
        'splits': [95.5, 89.5],
    })
    check('dnf-splits: ordering-B fallback POST accepted (no row to patch yet)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'event_id': geid3, 'challenge_id': 910001, 'event_index': 0,
        'stage_index': 1, 'flat_stage_index': 1, 'track_id': 511,
        'vehicle_id': 1, 'time_ms': 185000, 'player_finished': False,
        'race_status': 5, 'player_end_status': 4,
    })
    check('dnf-splits: ordering-B flush accepted',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        from app.models import StageRun as GuardStageRun3
        _row = db.session.query(GuardStageRun3).filter_by(
            username='smokedriver', event_id=geid3,
            flat_stage_index=1).first()
        check('dnf-splits: flush backfilled splits from the results entry',
              _row is not None
              and json.loads(_row.splits_json or '[]') == [95.5, 89.5],
              f'row={_row}')

    # Drop the synthetic guard rows so later sections see a pristine DB.
    with app.app_context():
        from app.models import Event as GuardEvent
        from app.models import Result as GuardResult4
        from app.models import StageRun as GuardStageRun4
        db.session.query(GuardResult4).filter(
            GuardResult4.event_id.in_([geid, geid2, geid3]),
            GuardResult4.username == 'smokedriver').delete(synchronize_session=False)
        db.session.query(GuardEvent).filter(
            GuardEvent.id.in_([geid, geid2, geid3])).delete(synchronize_session=False)
        db.session.query(GuardStageRun4).filter(
            GuardStageRun4.event_id.in_([geid2, geid3]),
            GuardStageRun4.username == 'smokedriver').delete(synchronize_session=False)
        db.session.commit()

    r = client.get(f'/api/game/leaderboard/{eid}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    st0 = (e0.get('stages') or [{}])[0]
    check('leaderboard: tuning preserved from stage-begin',
          st0.get('tuning_setup_b64') == 'dHVuaW5n', str(st0))
    check('leaderboard: best time kept (419000+5000=424000)',
          e0.get('total_time_ms') == 424000, str(e0.get('total_time_ms')))
    check('leaderboard: entry-level nationality_id from stage-begin',
          e0.get('nationality_id') == 1, str(e0.get('nationality_id')))

    # Heavy payloads live in club_stage_states, not the result row's JSON
    with app.app_context():
        from app.models import ClubStageState, Result as ClubResult
        raw = db.session.query(ClubResult).filter_by(
            event_id=eid, username='smokedriver').first()
        check('club_results: no tuning key in stages_json',
              'tuning_setup_b64' not in (raw.stages_json or ''), raw.stages_json)
        check('club_results: in_progress pruned after complete',
              json.loads(raw.in_progress_json or '{}') == {}, raw.in_progress_json)
        st = db.session.query(ClubStageState).filter_by(
            event_id=eid, username='smokedriver', flat_stage_index=0).first()
        check('club_stage_states: tuning blob stored per stage',
              st is not None and st.tuning_setup_b64 == 'dHVuaW5n',
              st.tuning_setup_b64 if st else None)

    # damage/mud round-trip through the side table (my-progress shape intact)
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid, 'stage_index': 1, 'event_index': 0,
        'livery_id': 2, 'tuning_setup_b64': 'c3RhZ2Ux', 'tyre_compound': 3,
        'tyres_remaining': 2, 'nationality_id': 1, 'vehicle_id': 1,
    })
    check('stage-begin stage 1 ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 300000, 'vehicle_id': 1, 'race_status': 0,
        'comp_damage': {'clutch_wear': 0.5}, 'vehicle_mud': {'mud_level': 3},
    })
    check('stage-complete stage 1 ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    evp = next((e for e in j.get('events', []) if e.get('event_id') == eid), {})
    c1 = next((s for s in evp.get('completed_stages', [])
               if s.get('stage_index') == 1), {})
    check('my-progress: damage/mud/tuning re-attached from side table',
          c1.get('vehicle_damage') == {'clutch_wear': 0.5}
          and c1.get('vehicle_mud') == {'mud_level': 3}
          and c1.get('tuning_setup_b64') == 'c3RhZ2Ux', str(c1))
    with app.app_context():
        from app.models import ClubStageState
        st1 = db.session.query(ClubStageState).filter_by(
            event_id=eid, username='smokedriver', flat_stage_index=1).first()
        check('club_stage_states: damage/mud stored per stage',
              st1 is not None
              and json.loads(st1.comp_damage_json or 'null') == {'clutch_wear': 0.5}
              and json.loads(st1.vehicle_mud_json or 'null') == {'mud_level': 3},
              (st1.comp_damage_json, st1.vehicle_mud_json) if st1 else None)

    # Boot migration: simulate a pre-migration row (heavy fields still inline)
    with app.app_context():
        from app import _backfill_club_stage_states
        from app.models import ClubStageState, Result as ClubResult
        raw = db.session.query(ClubResult).filter_by(
            event_id=eid, username='smokedriver').first()
        stages = json.loads(raw.stages_json)
        stages[0]['tuning_setup_b64'] = 'bGVnYWN5'
        stages[0]['comp_damage'] = {'legacy': True}
        ip = json.loads(raw.in_progress_json or '{}')
        ip['7'] = {'tuning_setup_b64': 'aW5wcm9ncmVzcw==', 'vehicle_id': 1}
        raw.stages_json = json.dumps(stages)
        raw.in_progress_json = json.dumps(ip)
        db.session.commit()
        _backfill_club_stage_states(db)
        db.session.expire_all()
        raw2 = db.session.query(ClubResult).filter_by(
            event_id=eid, username='smokedriver').first()
        check('backfill: heavy fields stripped from JSON columns',
              'tuning_setup_b64' not in (raw2.stages_json or '')
              and 'comp_damage' not in (raw2.stages_json or '')
              and json.loads(raw2.in_progress_json or '{}').get('7') == {'vehicle_id': 1},
              raw2.stages_json)
        st0 = db.session.query(ClubStageState).filter_by(
            event_id=eid, username='smokedriver', flat_stage_index=0).first()
        check('backfill: stage-entry values win over begin capture',
              st0.tuning_setup_b64 == 'bGVnYWN5'
              and json.loads(st0.comp_damage_json or 'null') == {'legacy': True},
              (st0.tuning_setup_b64, st0.comp_damage_json))
        st7 = db.session.query(ClubStageState).filter_by(
            event_id=eid, username='smokedriver', flat_stage_index=7).first()
        check('backfill: begin-only capture stored for uncompleted stage',
              st7 is not None and st7.tuning_setup_b64 == 'aW5wcm9ncmVzcw==',
              st7.tuning_setup_b64 if st7 else None)

    # Restore the smoke event's result to its pre-test state so later
    # recent-times checks see exactly one posted stage row.
    with app.app_context():
        from app.models import Result as ClubResult
        raw = db.session.query(ClubResult).filter_by(
            event_id=eid, username='smokedriver').first()
        stages = json.loads(raw.stages_json)
        del stages[1]
        raw.stages_json = json.dumps(stages)
        raw.total_time_ms = 424000
        raw.in_progress_json = '{}'
        db.session.commit()

    # LO EgoNet channel (POST /lo/<physics>/<route>/...): raw EgoNet in/out,
    # the player's token in X-EgoNet-SessionID. The dispatcher's REST calls
    # loop back to 127.0.0.1:8001 — unreachable under the test client, so
    # GetClubs degrades to a valid EMPTY clubs payload; assert shape, not content.
    lo_headers = {
        'Content-Type': 'application/egonet-stream',
        'X-EgoNet-Function': 'Clubs.GetClubs',
        'X-EgoNet-SessionID': token,
    }
    r = client.post('/lo/orig/clubs/0.7.36-cl1/RP17/1.18.0/STEAM/x',
                    headers={k: v for k, v in lo_headers.items()
                             if k != 'X-EgoNet-SessionID'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo: missing token -> 401', r.status_code == 401, f'status={r.status_code}')

    r = client.post('/lo/orig/clubs/0.7.36-cl1/RP17/1.18.0/STEAM/x',
                    headers=lo_headers, data=b'vdic\x00\x00\x00\x00')
    check('lo: GetClubs -> 200 + EgoNet success headers',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and r.headers.get('X-EgoNet-Catalogue-Version') == '1.18.0',
          f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")}')
    check('lo: response body is a vdic stream', r.data[:4] == b'vdic', repr(r.data[:8]))

    r = client.post('/lo/orig/clubs/x', headers=lo_headers,
                    data=b'not-an-egonet-stream')
    check('lo: undecodable body -> 200 + X-EgoNet-Result 1',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '1',
          f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")}')

    # Unhandled methods still answer with a SUCCESS code — the client treats
    # X-EgoNet-Result=1 as a fatal "server unavailable".
    r = client.post('/lo/orig/clubs/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'Foo.Bar'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo: unhandled method -> success stub',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0',
          f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")}')

    # Env-gated body dump: DR3_LO_DEBUG=1 appends one JSON line per /lo/ call
    # (decoded req + resp) so a live session can be inspected offline.
    _dbg_file = HERE / 'smoke_lo_debug.jsonl'
    if _dbg_file.exists():
        _dbg_file.unlink()
    os.environ['DR3_LO_DEBUG'] = '1'
    os.environ['DR3_LO_DEBUG_FILE'] = str(_dbg_file)
    try:
        r = client.post('/lo/orig/clubs/x',
                        headers={**lo_headers, 'X-EgoNet-Function': 'Debug.DumpProbe'},
                        data=b'vdic\x00\x00\x00\x00')
        _dbg_lines = [json.loads(l) for l in
                      _dbg_file.read_text(encoding='utf-8').splitlines()]
    finally:
        del os.environ['DR3_LO_DEBUG']
        del os.environ['DR3_LO_DEBUG_FILE']
        if _dbg_file.exists():
            _dbg_file.unlink()
    check('lo debug dump: DR3_LO_DEBUG=1 logs method+req+resp to the JSONL file',
          r.status_code == 200 and len(_dbg_lines) == 1
          and _dbg_lines[0]['method'] == 'Debug.DumpProbe'
          and _dbg_lines[0]['status'] == '0'
          and _dbg_lines[0]['physics'] == 'orig'
          and _dbg_lines[0]['route'] == 'clubs'
          and _dbg_lines[0].get('resp') is not None, str(_dbg_lines)[:300])

    # The dumper must unwrap EgoNet scalar wrappers (UInt32 & co carry no
    # __str__, so json.dumps(default=str) would emit "<... object at 0x...>")
    # and shrink raw byte blobs to their size.
    from app.lo_api import _lo_debug_dump
    from dr2server.egonet import Int64, Timestamp, UInt32
    _dbg_file2 = HERE / 'smoke_lo_debug_wrap.jsonl'
    if _dbg_file2.exists():
        _dbg_file2.unlink()
    os.environ['DR3_LO_DEBUG'] = '1'
    os.environ['DR3_LO_DEBUG_FILE'] = str(_dbg_file2)
    try:
        _lo_debug_dump('Probe.WrapUnwrap', 'orig', 'mod', 'smoke-user', '0',
                       req={'LeaderboardId': UInt32(14054111),
                            'When': Timestamp(1799999999),
                            'TimeDiff': Int64(-42),
                            'GhostData': b'\x00' * 5000},
                       resp={'Accepted': True, 'TotalEntries': 1})
        _wrap_lines = [json.loads(l) for l in
                       _dbg_file2.read_text(encoding='utf-8').splitlines()]
    finally:
        del os.environ['DR3_LO_DEBUG']
        del os.environ['DR3_LO_DEBUG_FILE']
        if _dbg_file2.exists():
            _dbg_file2.unlink()
    check('lo debug dump: EgoNet wrapper scalars unwrapped + byte blobs shrunk',
          len(_wrap_lines) == 1
          and _wrap_lines[0]['req']['LeaderboardId'] == 14054111
          and _wrap_lines[0]['req']['When'] == 1799999999
          and _wrap_lines[0]['req']['TimeDiff'] == -42
          and _wrap_lines[0]['req']['GhostData'] == '<5000 bytes>'
          and 'object at' not in json.dumps(_wrap_lines), str(_wrap_lines)[:300])

    # LO Tier 2 item F: /lo/ players' StageEnded snapshots flow into the same
    # stage-detail buffer as local-server players (their local server never
    # sees club stages). Buffer mechanics first: the RPC half carries the run's
    # physics model (from the /lo/ path prefix) and it must survive the merge;
    # the emit runs on a daemon thread, so give it a beat before asserting.
    from dr2server.stage_detail import StageDetailBuffer
    _emitted: list = []
    _buf = StageDetailBuffer(_emitted.append)
    _buf.feed_datamining({
        'challenge_id': 300041, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 2, 'track_model_id': 669, 'vehicle_id': 601,
        'tyre_compound_id': 2, 'stage_time_seconds': 42.5,
    })
    _buf.merge_rpc((300041, 0, 0), {
        'challenge_id': 300041, 'event_index': 0, 'stage_index': 0,
        'vehicle_id': 601, 'stage_time_ms': 42500, 'race_status': 0,
        'physics': 'rev',
    })
    time.sleep(0.3)
    check('lo stage-detail: merged record carries both halves + physics',
          len(_emitted) == 1 and _emitted[0].get('physics') == 'rev'
          and _emitted[0].get('stage_time_ms') == 42500
          and _emitted[0].get('track_model_id') == 669, str(_emitted))

    # The /lo/ route itself: a DataMining.DataEvent StageEnded body is ACKed
    # with the usual success shape AND buffered as the snapshot half of the
    # player's per-token dispatcher. UInt32 values prove the EgoNet wrapper
    # unwrap — the buffer's int coercion can't read wrapped ints.
    from dr2server.egonet import UInt32, encode_stream
    _dm_body = encode_stream({
        'Statistics': {'Data': {
            'event': 'StageEnded',
            'keys': ['challenge_id', 'event_index', 'stage_index',
                     'challenge_type', 'track_model_id', 'vehicle_id'],
            'values': [UInt32(300042), UInt32(0), UInt32(1),
                       UInt32(2), UInt32(670), UInt32(602)],
        }},
    })
    r = client.post('/lo/rev/clubs/0.7.39-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers,
                             'X-EgoNet-Function': 'DataMining.DataEvent'},
                    data=_dm_body)
    check('lo DataMining: StageEnded ACKed with the success shape',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and r.data[:4] == b'vdic',
          f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")}')
    from app.lo_api import _cache_lock, _dispatcher_cache
    with _cache_lock:
        _lo_entry = _dispatcher_cache.get(token)
    _lo_disp = _lo_entry[0] if _lo_entry else None
    _pend = _lo_disp.stage_detail._pending if _lo_disp else {}
    check('lo DataMining: snapshot half buffered under the club stage key',
          (300042, 0, 1) in _pend and 'datamining' in _pend[(300042, 0, 1)]
          and _pend[(300042, 0, 1)]['datamining'].get('vehicle_id') == 602,
          str({k: sorted(v) for k, v in _pend.items()}))

    # Mirror handling: mirror copies of official runs are dispatched and
    # recorded like any other route — a copy lands in the same best_times /
    # stage_runs rows as its original, and the web-side dedupe (same-ms best
    # absorption + same-slot stage-run collapse) keeps dual-path players from
    # double-filing. The dispatcher's REST loopback is unreachable under the
    # test client, so assert on the dispatch call itself (spied) + the
    # stage-detail buffer state.
    _lo_calls: list = []
    _lo_real_dispatch = _lo_disp.dispatch
    def _spy_lo_dispatch(method, payload):
        _lo_calls.append(method)
        return _lo_real_dispatch(method, payload)
    _lo_disp.dispatch = _spy_lo_dispatch
    r = client.post('/lo/orig/mirror/0.7.38-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo mirror: PostTime ACKed + dispatched (records like any route)',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and r.data[:4] == b'vdic' and _lo_calls == ['TimeTrial.PostTime'],
          f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")} calls={_lo_calls}')
    # A mirror DataMining buffers the snapshot half AND carries the run's
    # physics model stamped from the path prefix — without it a snapshot-only
    # flush would file its best-time follow-up under 'orig' no matter the mode.
    # LO 0.7.47+ also sends X-LO-Game-Mode on every /mod/ and /mirror/ request;
    # the feed stamps it onto the half too, so the web side can label the run
    # directly (absent here = pre-0.7.47 or the switch off).
    _dm_mirror_body = encode_stream({
        'Statistics': {'Data': {
            'event': 'StageEnded',
            'keys': ['challenge_id', 'event_index', 'stage_index',
                     'challenge_type', 'track_model_id', 'vehicle_id'],
            'values': [UInt32(300055), UInt32(0), UInt32(0),
                       UInt32(1), UInt32(671), UInt32(603)],
        }},
    })
    r = client.post('/lo/rev/mirror/0.7.47-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'DataMining.DataEvent',
                             'X-LO-Game-Mode': 'time_trial'},
                    data=_dm_mirror_body)
    _mirror_half = (_lo_disp.stage_detail._pending.get((300055, 0, 0)) or {}).get('datamining', {})
    check('lo mirror: DataMining ACKed + snapshot half buffered with physics stamped',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and _mirror_half.get('vehicle_id') == 603
          and _mirror_half.get('physics') == 'rev'
          and _mirror_half.get('game_mode') == 'time_trial',
          f'status={r.status_code} half={_mirror_half}')
    # The lobby route stamps source_route onto the snapshot half too — custom-
    # lobby results always carry challenge_type=-1, so without the stamp the
    # web side could never label them (they would file as plain time trials).
    # TT-shaped keying: ct=-1 runs buffer under (0, 0, g_utc_timestamp).
    _dm_lobby_body = encode_stream({
        'Statistics': {'Data': {
            'event': 'StageEnded',
            'keys': ['challenge_id', 'event_index', 'stage_index',
                     'challenge_type', 'track_model_id', 'vehicle_id',
                     'g_utc_timestamp'],
            'values': [UInt32(0), UInt32(0), UInt32(0), -1, UInt32(642),
                       UInt32(604), UInt32(1799999888)],
        }},
    })
    r = client.post('/lo/rev/lobby/0.7.41-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'DataMining.DataEvent'},
                    data=_dm_lobby_body)
    _lobby_half = (_lo_disp.stage_detail._pending.get((0, 0, 1799999888)) or {}).get('datamining', {})
    check('lo lobby: DataMining ACKed + snapshot half stamped with source_route',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and _lobby_half.get('vehicle_id') == 604
          and _lobby_half.get('source_route') == 'lobby'
          and _lobby_half.get('physics') == 'rev',
          f'status={r.status_code} half={_lobby_half}')
    # The mod route records as normal: this is where the 0.7.38 PostTime for
    # LO content lands.
    r = client.post('/lo/epm/mod/0.7.38-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo mod: PostTime still dispatched (records as normal)',
          r.status_code == 200 and _lo_calls == ['TimeTrial.PostTime', 'DataMining.DataEvent', 'DataMining.DataEvent', 'TimeTrial.PostTime'],
          f'status={r.status_code} calls={_lo_calls}')
    # 'sim' (Simulation FFB mode) is accepted as a physics path prefix with the
    # same dispatch/record semantics as the other models.
    r = client.post('/lo/sim/mod/0.7.39-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo sim: PostTime dispatched (sim accepted as a physics path)',
          r.status_code == 200 and _lo_calls == ['TimeTrial.PostTime', 'DataMining.DataEvent', 'DataMining.DataEvent', 'TimeTrial.PostTime', 'TimeTrial.PostTime'],
          f'status={r.status_code} calls={_lo_calls}')
    # The 'lobby' route (custom-lobby results, DLL 0.7.41+) is dispatched
    # and recorded like any other route — the dispatch never branches
    # on it.
    r = client.post('/lo/orig/lobby/0.7.41-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                    data=b'vdic\x00\x00\x00\x00')
    check('lo lobby: PostTime ACKed + dispatched (records like any route)',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and _lo_calls == ['TimeTrial.PostTime', 'DataMining.DataEvent', 'DataMining.DataEvent', 'TimeTrial.PostTime', 'TimeTrial.PostTime', 'TimeTrial.PostTime'],
          f'status={r.status_code} calls={_lo_calls}')
    _lo_disp.dispatch = _lo_real_dispatch

    # ── LO mirror end-to-end (DLL 0.7.43): official CM runs mirrored to /lo/ ──
    # The DLL mirrors official-challenge traffic byte-for-byte under
    # /lo/<physics>/mirror/<dll version>/<game path>: the PostTime (with ghost),
    # the StageEnded snapshot AND the real StageComplete RPC all arrive here —
    # unlike club stages, whose StageComplete is answered upstream. A dedicated
    # user keeps every global count pin intact; the dispatcher's REST loopback
    # is spied (unreachable under the test client) and its payloads are posted
    # to the real endpoints manually, so the full chain /lo/ → dispatcher →
    # api_client payload → web endpoint runs for real. Track 673 + user
    # 'mirpilot' are fixture-only here.
    from dr2server.api_client import UpstreamClient as _UpstreamClient
    with app.app_context():
        from app.auth import issue_game_token
        um = create_user('mirpilot', 'mirror@example.com', 'password123',
                         email_verified=True)
        tokm = issue_game_token(um).token
        db.session.commit()
    mh = {'Authorization': f'Bearer {tokm}'}
    lo_mh = {'X-EgoNet-SessionID': tokm}

    _tt_payloads: list = []
    _sd_records: list = []
    _real_submit_tt = _UpstreamClient.submit_time_trial
    _real_record_sd = _UpstreamClient.record_stage_detail

    def _spy_submit_tt(self, vehicle_class_id, track_model_id, conditions_id,
                       category, vehicle_id, livery_id, stage_time_ms,
                       nationality_id, using_wheel, using_assists,
                       ghost_data_b64, splits=None, physics=None):
        # Capture the exact payload api_client would POST (it builds it from
        # these args) and let the request path continue as if accepted.
        payload = {
            'vehicle_class_id': vehicle_class_id,
            'track_model_id': track_model_id,
            'conditions_id': conditions_id,
            'category': category,
            'vehicle_id': vehicle_id,
            'livery_id': livery_id,
            'stage_time_ms': stage_time_ms,
            'nationality_id': nationality_id,
            'using_wheel': using_wheel,
            'using_assists': using_assists,
            'ghost_data_b64': ghost_data_b64,
        }
        if splits is not None:
            payload['splits'] = splits
        if physics is not None:
            payload['physics'] = physics
        _tt_payloads.append(payload)
        return True

    def _spy_record_sd(self, detail):
        # The real client posts the merged record from a daemon thread; capture
        # it instead and post it manually below (the test client is
        # single-threaded).
        _sd_records.append(detail)
        return True

    _UpstreamClient.submit_time_trial = _spy_submit_tt
    _UpstreamClient.record_stage_detail = _spy_record_sd
    try:
        # (a) Mirrored PostTime: the ghost rides along and the car's class comes
        # from the catalog (VehicleClassId is not in the payload). The loopback
        # POST files a compound=0 placeholder best for the run's physics model.
        _m_ghost1 = base64.b64decode(_make_ghost_b64([15000, 30250], 45250))
        r = client.post('/lo/rev/mirror/0.7.43/x',
                        headers={**lo_mh, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                        data=encode_stream({
                            'VehicleId': 385, 'LiveryId': 0, 'TrackModelId': 673,
                            'NationalityId': 0, 'ConditionsId': 1, 'Category': 0,
                            'UsingWheel': False, 'UsingAssists': True,
                            'StageTime': 45.25, 'GhostData': _m_ghost1,
                        }))
        check('lo mirror e2e: PostTime ACKed + loopback payload built (vclass from catalog, physics rev)',
              r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
              and len(_tt_payloads) == 1
              and _tt_payloads[0]['vehicle_class_id'] == 101
              and _tt_payloads[0]['track_model_id'] == 673
              and _tt_payloads[0]['stage_time_ms'] == 45250
              and _tt_payloads[0]['physics'] == 'rev'
              and _tt_payloads[0]['ghost_data_b64'] == base64.b64encode(_m_ghost1).decode()
              and 'splits' not in _tt_payloads[0],
              f'status={r.status_code} result={r.headers.get("X-EgoNet-Result")} payloads={_tt_payloads}')
        r = client.post('/api/game/time-trial-submit', headers=mh, json=_tt_payloads[0])
        with app.app_context():
            from app.models import TimeTrialEntry as _BestM
            _mb = db.session.query(_BestM).filter_by(
                username='mirpilot', vehicle_id=385, track='673',
                conditions='1').all()
            _mb_rows = [(x.tyre_compound, x.physics, x.stage_time_ms) for x in _mb]
            _mb_sj = json.loads(_mb[0].splits_json) if _mb and _mb[0].splits_json else None
        check('lo mirror e2e: PostTime files a compound=0 placeholder best (ghost splits, rev)',
              r.status_code == 200 and (r.get_json() or {}).get('ok') is True
              and len(_mb) == 1 and _mb_rows == [(0, 'rev', 45250)]
              and _mb_sj == [15.0, 30.25],
              f'status={r.status_code} rows={_mb_rows} splits={_mb_sj}')

        # (b) Mirrored StageEnded snapshot: the CM challenge id keys the buffer
        # (challenge_type=1 is not a TT), and lo_api stamps the run's physics
        # onto the half before feeding.
        r = client.post('/lo/rev/mirror/0.7.43/x',
                        headers={**lo_mh, 'X-EgoNet-Function': 'DataMining.DataEvent'},
                        data=encode_stream({
                            'Statistics': {'Data': {
                                'event': 'StageEnded',
                                'keys': ['challenge_id', 'event_index', 'stage_index',
                                         'challenge_type', 'track_model_id',
                                         'vehicle_id', 'vehicle_class_id',
                                         'stage_conditions_id', 'location_id',
                                         'tyre_compound_id', 'player_finished'],
                                'values': [UInt32(500123), UInt32(0), UInt32(0),
                                           UInt32(1), UInt32(673), UInt32(385),
                                           UInt32(101), UInt32(1), UInt32(48),
                                           UInt32(2), True],
                            }},
                        }))
        with _cache_lock:
            _lo_entry_m = _dispatcher_cache.get(tokm)
        _lo_disp_m = _lo_entry_m[0] if _lo_entry_m else None
        _pend_m = _lo_disp_m.stage_detail._pending if _lo_disp_m else {}
        _m_half = _pend_m.get((500123, 0, 0), {}).get('datamining', {})
        check('lo mirror e2e: StageEnded ACKed + snapshot half buffered under the CM id (physics stamped)',
              r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
              and _m_half.get('challenge_type') == 1
              and _m_half.get('track_model_id') == 673
              and _m_half.get('tyre_compound_id') == 2
              and _m_half.get('player_finished') in (True, 1)
              and _m_half.get('physics') == 'rev',
              f'status={r.status_code} half={_m_half}')

        # (c) Mirrored StageComplete: the game's own RPC, forwarded — not a club
        # close-out. Merges with the snapshot under the same key and emits the
        # combined record; event_id stays absent (unknown CM id → no misrouting)
        # and the RPC ints win over the snapshot's.
        r = client.post('/lo/rev/mirror/0.7.43/x',
                        headers={**lo_mh, 'X-EgoNet-Function': 'RaceNetChallenges.StageComplete'},
                        data=encode_stream({
                            'ChallengeId': UInt32(500123), 'VehicleId': UInt32(385),
                            'LiveryId': 0, 'StageIndex': 0, 'EventIndex': 0,
                            'NationalityId': 0, 'StageTime': 45.25,
                            'MetersDriven': 19476, 'DistanceDriven': 19476,
                            'UsingWheel': False, 'UsingAssists': True,
                            'RaceStatus': UInt32(0), 'RecovToService': False,
                            'CompDamage': {'Bodywork': 850, 'Brakes': 420,
                                           'WheelsWear': 1048576},
                        }))
        time.sleep(0.3)
        _m_rec = _sd_records[0] if _sd_records else {}
        _m_dmg = _m_rec.get('comp_damage') or {}
        check('lo mirror e2e: StageComplete merges + emits (no event_id, RPC ints win, damage kept)',
              r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
              and len(_sd_records) == 1
              and _m_rec.get('physics') == 'rev'
              and 'event_id' not in _m_rec
              and _m_rec.get('stage_time_ms') == 45250
              and isinstance(_m_rec.get('vehicle_id'), int)
              and _m_rec.get('vehicle_id') == 385
              and _m_rec.get('challenge_type') == 1
              and _m_rec.get('track_model_id') == 673
              and _m_rec.get('location_id') == 48
              and _m_rec.get('tyre_compound_id') == 2
              and _m_dmg.get('bodywork') == 850
              and _m_dmg.get('brakes') == 420
              and _m_dmg.get('wheels_wear') == 1048576,
              f'status={r.status_code} records={_sd_records}')

        # (d) The merged record posts to /api/game/stage-detail exactly as the
        # real client would (None values dropped): an official stage-run with
        # no event id, ghost-cache splits, and a best row resolved from the
        # placeholder to the snapshot's compound.
        r = client.post('/api/game/stage-detail', headers=mh,
                        json={k: v for k, v in _m_rec.items() if v is not None})
        with app.app_context():
            from app.models import StageRun as _RunM
            _mr = db.session.query(_RunM).filter_by(
                username='mirpilot', challenge_id=500123,
                event_index=0, stage_index=0).all()
            _mr_f = [(_r.source_type, _r.event_id, _r.time_ms, _r.tyre_compound,
                      _r.track_model_id, _r.distance_m) for _r in _mr]
            _mr_sj = json.loads(_mr[0].splits_json) if _mr and _mr[0].splits_json else None
            _mr_dj = (json.loads(_mr[0].comp_damage_json)
                      if _mr and _mr[0].comp_damage_json else {})
            _mb2 = db.session.query(_BestM).filter_by(
                username='mirpilot', vehicle_id=385, track='673', conditions='1').all()
            _mb2_rows = [(x.tyre_compound, x.stage_time_ms, x.run_id) for x in _mb2]
        check('lo mirror e2e: merged record stores an official stage-run (no event id, ghost splits)',
              r.status_code == 200 and (r.get_json() or {}).get('ok') is True
              and len(_mr) == 1
              and _mr_f == [('official', None, 45250, 2, 673, 19476)]
              and _mr_sj == [15.0, 30.25]
              and _mr_dj.get('bodywork') == 850,
              f'status={r.status_code} run={_mr_f} splits={_mr_sj}')
        check('lo mirror e2e: best row resolved from placeholder to compound=2 (single row)',
              len(_mb2) == 1 and _mb2_rows[0][0] == 2 and _mb2_rows[0][1] == 45250
              and _mb2_rows[0][2] is not None,
              f'rows={_mb2_rows}')

        # (e) A faster mirror PostTime for the same run slot replaces the best
        # in place (strictly-faster rule within tolerance) — no second row.
        _m_ghost2 = base64.b64decode(_make_ghost_b64([14000, 30750], 44750))
        r = client.post('/lo/rev/mirror/0.7.43/x',
                        headers={**lo_mh, 'X-EgoNet-Function': 'TimeTrial.PostTime'},
                        data=encode_stream({
                            'VehicleId': 385, 'LiveryId': 0, 'TrackModelId': 673,
                            'NationalityId': 0, 'ConditionsId': 1, 'Category': 0,
                            'UsingWheel': False, 'UsingAssists': True,
                            'StageTime': 44.75, 'GhostData': _m_ghost2,
                        }))
        check('lo mirror e2e: faster PostTime ACKed + loopback payload built',
              r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
              and len(_tt_payloads) == 2
              and _tt_payloads[1]['stage_time_ms'] == 44750,
              f'status={r.status_code} payload_count={len(_tt_payloads)}')
        r = client.post('/api/game/time-trial-submit', headers=mh, json=_tt_payloads[1])
        with app.app_context():
            _mb3 = db.session.query(_BestM).filter_by(
                username='mirpilot', vehicle_id=385, track='673', conditions='1').all()
            _mb3_rows = [(x.tyre_compound, x.stage_time_ms) for x in _mb3]
            _mb3_sj = json.loads(_mb3[0].splits_json) if _mb3 and _mb3[0].splits_json else None
        check('lo mirror e2e: faster PostTime replaces the best in place (single row)',
              r.status_code == 200 and len(_mb3) == 1
              and _mb3_rows == [(2, 44750)] and _mb3_sj == [14.0, 30.75],
              f'status={r.status_code} rows={_mb3_rows} splits={_mb3_sj}')

        # (f) The run surfaces in the recent-times feed as an Official entry.
        r = client.get('/api/home/recent-times?limit=100')
        _rt = (r.get_json() or {}).get('rows') or []
        _m_rt = [row for row in _rt
                 if row.get('driver') == 'mirpilot'
                 and row.get('event_label') == 'Official']
        check('lo mirror e2e: run listed in recent-times as Official',
              r.status_code == 200 and len(_m_rt) == 1
              and _m_rt[0].get('car'),
              f'status={r.status_code} rows={len(_rt)}')
    finally:
        _UpstreamClient.submit_time_trial = _real_submit_tt
        _UpstreamClient.record_stage_detail = _real_record_sd

    # TT board id -> 4-tuple map: GetLeaderboardId and GetLeaderboardEntries
    # can land in different gunicorn workers (the per-token dispatcher cache is
    # per-process) and the 14M-band ids are non-reversible hashes — the web's
    # mapping table lets any worker decode a board fetch. The id endpoint
    # records the tuple:
    r = client.get('/api/game/time-trial-leaderboard-id?vclass=109&track=672'
                   '&conditions=1&category=0', headers=headers)
    _tt_lb_id = (r.get_json() or {}).get('leaderboard_id')
    with app.app_context():
        from app.models import TTLeaderboardId as _TTMapRow
        _map_row = db.session.query(_TTMapRow).filter_by(
            leaderboard_id=_tt_lb_id).first()
    check('tt lb map: id endpoint records the 4-tuple',
          r.status_code == 200 and _map_row is not None
          and (_map_row.vclass, _map_row.track, _map_row.conditions,
               _map_row.category) == (109, 672, 1, 0),
          f'status={r.status_code} row={_map_row}')
    # ...and a fresh dispatcher (= a different worker) recovers it from the
    # table before dispatching the board fetch instead of falling through to
    # club decoding. The loopback REST is unreachable under the test client, so
    # assert on the map state, not the (empty) board body.
    from dr2server.egonet import Int64
    with _cache_lock:
        _dispatcher_cache.clear()
    r = client.post('/lo/sim/mod/0.7.40-cl1/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers, 'X-EgoNet-Function':
                             'RaceNetLeaderboard.GetLeaderboardEntries'},
                    data=encode_stream({'LeaderboardId': Int64(_tt_lb_id)}))
    with _cache_lock:
        _lo_entry2 = _dispatcher_cache.get(token)
    _lo_disp2 = _lo_entry2[0] if _lo_entry2 else None
    check('tt lb map: fresh-worker board fetch pre-populated from the table',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and _lo_disp2 is not None
          and _lo_disp2._tt_lb_map.get(_tt_lb_id) == (109, 672, 1, 0),
          f'status={r.status_code} map={getattr(_lo_disp2, "_tt_lb_map", None)}')

    # Community liveries: the cap moved 9999 -> 65000 (community-made liveries
    # live in 6001-65000; the game sends them as-is).
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid, 'stage_index': 0, 'event_index': 0,
        'livery_id': 65000, 'vehicle_id': 1,
    })
    check('livery cap: 65000 accepted at stage-begin',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid, 'stage_index': 0, 'event_index': 0,
        'livery_id': 65001, 'vehicle_id': 1,
    })
    check('livery cap: 65001 rejected', r.status_code == 400, f'status={r.status_code}')
    r = client.post('/api/game/garage', headers=headers, json={
        'vehicle_inst_id': 4242, 'livery_id': 65000,
    })
    j = r.get_json() or {}
    check('garage: community livery 65000 stored',
          j.get('ok') is True and j.get('stored') is True, str(j))

    # LO physics restriction: settings.physics lists the allowed models; a run
    # outside the list is accepted + flagged (logged), never rejected, and its
    # model is stored on the stage entry.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event
        now = utcnow()
        lo_stage = {
            'name': 'LO Stage', 'track_id': 20, 'distance_km': 8.0,
            'conditions_id': 1, 'conditions': 'Dry',
            'surface_deg': 'Medium', 'service_area': 'Medium',
        }
        lo_stage2 = dict(lo_stage, name='LO Stage 2', track_id=21)
        db.session.add(Event(
            id='smoke-lo-event', schema_version=2, name='Smoke LO Event',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([lo_stage, lo_stage2]),
            settings_json=json.dumps({'mode': 'multi', 'physics': ['orig']}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [lo_stage, lo_stage2],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid_lo = 'smoke-lo-event'
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid_lo, 'stage_index': 0, 'event_index': 0,
        'livery_id': 6123, 'vehicle_id': 1, 'physics': 'rev',
    })
    check('lo physics: out-of-restriction run accepted (flag, not reject)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid_lo, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 123456, 'vehicle_id': 1, 'race_status': 0,
    })
    check('lo physics: stage-complete ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.get(f'/api/game/leaderboard/{eid_lo}', headers=headers)
    j = r.get_json() or {}
    st0 = ((j.get('entries') or [{}])[0].get('stages') or [{}])[0]
    check('lo physics: run model carried into the stage entry',
          st0.get('physics') == 'rev', str(st0))

    # Unknown physics values are dropped, never rejected (a future model must
    # not lose a real run).
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid_lo, 'stage_index': 1, 'event_index': 0,
        'vehicle_id': 1, 'physics': 'bogus-model',
    })
    check('lo physics: unknown model accepted (dropped)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # Drop the LO fixture so the home recent-times feed below keeps its single
    # pinned row (the LO stage-complete stamped a submitted_at into it).
    with app.app_context():
        from app.models import Event as _LoEvent, Result as _LoResult
        db.session.query(_LoResult).filter_by(
            event_id=eid_lo, username='smokedriver').delete()
        db.session.query(_LoEvent).filter_by(id=eid_lo).delete()
        db.session.commit()

    # LO Tier 2 item C: ?physics= filter on the event leaderboard. A stage
    # counts only when run under the requested model (untagged = vanilla =
    # 'orig'); every other stage scores its bogey (Lydden Hill fixture stages
    # are all short -> 900000 ms each); no-match entries drop out; ranks and
    # totals recompute on the filtered set while points stay official.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event as _CEvent, Result as _CResult
        now = utcnow()
        c_st = {'name': 'C Stage', 'track_id': 30, 'distance_km': 8.0,
                'conditions_id': 1, 'conditions': 'Dry',
                'surface_deg': 'Medium', 'service_area': 'None'}
        c_st2 = dict(c_st, name='C Stage 2', track_id=31)
        db.session.add(_CEvent(
            id='smoke-lb-physics', schema_version=2, name='Smoke LB Physics',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([c_st, c_st2]),
            settings_json=json.dumps({'mode': 'multi'}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [c_st, c_st2],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        # driver A: stage 0 in 'epm' (60 s), stage 1 untagged/vanilla (70 s)
        db.session.add(_CResult(
            event_id='smoke-lb-physics', username='smokedriver',
            car='', vehicle_id=1, total_time_ms=130000, attempts_used=0,
            stages_json=json.dumps([
                {'time_ms': 60000, 'penalties_ms': 0, 'physics': 'epm',
                 'race_status': 0, 'submitted_at': now.isoformat()},
                {'time_ms': 70000, 'penalties_ms': 0, 'race_status': 0,
                 'submitted_at': now.isoformat()},
            ]),
        ))
        # driver B: both stages in 'epm' (90 s + 80 s) — slower overall, but
        # the only one who ran BOTH stages in epm.
        db.session.add(_CResult(
            event_id='smoke-lb-physics', username='smoke-driver-b',
            car='', vehicle_id=1, total_time_ms=170000, attempts_used=0,
            stages_json=json.dumps([
                {'time_ms': 90000, 'penalties_ms': 0, 'physics': 'epm',
                 'race_status': 0, 'submitted_at': now.isoformat()},
                {'time_ms': 80000, 'penalties_ms': 0, 'physics': 'epm',
                 'race_status': 0, 'submitted_at': now.isoformat()},
            ]),
        ))
        db.session.commit()

    eid_cp = 'smoke-lb-physics'
    r = client.get(f'/api/game/leaderboard/{eid_cp}', headers=headers)
    j = r.get_json() or {}
    ent = {e['username']: e for e in (j.get('entries') or [])}
    check('lb physics: unfiltered board keeps both drivers, overall order',
          len(ent) == 2 and ent.get('smokedriver', {}).get('rank') == 1
          and ent.get('smoke-driver-b', {}).get('rank') == 2
          and ent.get('smokedriver', {}).get('total_time_ms') == 130000, str(j)[:300])
    _pts_unfiltered = ent.get('smokedriver', {}).get('points')

    r = client.get(f'/api/game/leaderboard/{eid_cp}?physics=epm', headers=headers)
    j = r.get_json() or {}
    ent = {e['username']: e for e in (j.get('entries') or [])}
    check('lb physics: epm board re-ranks (both-stages driver first)',
          len(ent) == 2 and ent.get('smoke-driver-b', {}).get('rank') == 1
          and ent.get('smokedriver', {}).get('rank') == 2, str(j)[:300])
    check('lb physics: non-matching stage scores its bogey (60000+900000)',
          ent.get('smokedriver', {}).get('total_time_ms') == 960000,
          str(ent.get('smokedriver', {}).get('total_time_ms')))
    check('lb physics: all-matching total is the plain sum (170000)',
          ent.get('smoke-driver-b', {}).get('total_time_ms') == 170000,
          str(ent.get('smoke-driver-b', {}).get('total_time_ms')))
    check('lb physics: points stay the official championship points',
          ent.get('smokedriver', {}).get('points') == _pts_unfiltered,
          f"filtered={ent.get('smokedriver', {}).get('points')} "
          f"unfiltered={_pts_unfiltered}")

    r = client.get(f'/api/game/leaderboard/{eid_cp}?physics=orig', headers=headers)
    j = r.get_json() or {}
    ent = {e['username']: e for e in (j.get('entries') or [])}
    check('lb physics: untagged run counts as orig, no-match driver drops out',
          len(ent) == 1 and 'smoke-driver-b' not in ent
          and ent.get('smokedriver', {}).get('rank') == 1, str(j)[:300])
    check('lb physics: orig total = epm stage bogey + untagged time (970000)',
          ent.get('smokedriver', {}).get('total_time_ms') == 970000,
          str(ent.get('smokedriver', {}).get('total_time_ms')))

    r = client.get(f'/api/game/leaderboard/{eid_cp}?physics=rev', headers=headers)
    j = r.get_json() or {}
    check('lb physics: model nobody ran -> empty board',
          j.get('ok') is True and j.get('entries') == [] and j.get('total') == 0,
          str(j)[:200])

    r = client.get(f'/api/game/leaderboard/{eid_cp}?physics=bogus', headers=headers)
    check('lb physics: unknown model -> 400', r.status_code == 400,
          f'status={r.status_code}')

    with app.app_context():
        from app.models import Event as _CEvent2, Result as _CResult2
        db.session.query(_CResult2).filter_by(event_id=eid_cp).delete()
        db.session.query(_CEvent2).filter_by(id=eid_cp).delete()
        db.session.commit()

    # Personal bests (best_times): every clean finish updates the driver's best
    # for car + track + conditions. Unit-checked directly below (a live submit
    # would add rows to the global recent-times feed).
    from app.models import TimeTrialEntry as _Best
    from app.game_api import _upsert_best
    with app.app_context():
        _upsert_best('smokedriver', 2, '11', '5', 430000, category=1, vclass=97,
                     ghost_b64='Zmlyc3Q=', splits=[108.5, 107.2, 106.9, 107.4])
        # slower time never replaces the stored best (nor its ghost/splits)
        _upsert_best('smokedriver', 2, '11', '5', 500000, category=1, vclass=97,
                     ghost_b64='c2xvd2Vy', splits=[99.0, 99.0])
        b1 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=2, track='11', conditions='5').first()
        _b1_ms = b1.stage_time_ms if b1 else None
        _b1_gh = b1.ghost_data_b64 if b1 else None
        _b1_splits = json.loads(b1.splits_json) if b1 and b1.splits_json else None
        db.session.commit()
    check('bests: slower time never replaces the stored best (unit)',
          _b1_ms == 430000 and _b1_splits == [108.5, 107.2, 106.9, 107.4]
          and _b1_gh == 'Zmlyc3Q=',
          f'ms={_b1_ms} gh={_b1_gh}')

    # strictly faster replaces time + ghost (the ghost belongs to the best run)
    with app.app_context():
        _upsert_best('smokedriver', 2, '11', '5', 400000, category=2, vclass=97,
                     ghost_b64='ZmFzdGVy', splits=[101.0, 100.5])
        b2 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=2, track='11', conditions='5').first()
        _b2_ms = b2.stage_time_ms if b2 else None
        _b2_gh = b2.ghost_data_b64 if b2 else None
        _b2_cat = b2.category if b2 else None
        _b2_splits = json.loads(b2.splits_json) if b2 and b2.splits_json else None
        db.session.commit()
    check('bests: strictly faster replaces time + ghost (unit)',
          _b2_ms == 400000 and _b2_gh == 'ZmFzdGVy'
          and _b2_splits == [101.0, 100.5] and _b2_cat == 2,
          f'ms={_b2_ms} gh={_b2_gh}')

    # equal-ms same-run follow-up absorbs only the missing pieces (the PostTime
    # usually lands first with the ghost; the stage-detail finish follows with
    # the splits at the identical ms)
    with app.app_context():
        _upsert_best('smokedriver', 8, '16', '5', 450000, category=1)
        _upsert_best('smokedriver', 8, '16', '5', 450000, category=2,
                     ghost_b64='c2FtZQ==', splits=[111.1, 111.2])
        b3 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=8, track='16', conditions='5').first()
        _b3_ms = b3.stage_time_ms if b3 else None
        _b3_gh = b3.ghost_data_b64 if b3 else None
        _b3_splits = json.loads(b3.splits_json) if b3 and b3.splits_json else None
        db.session.commit()
    check('bests: equal-ms same-run absorbs missing ghost + splits (unit)',
          _b3_ms == 450000 and _b3_gh == 'c2FtZQ=='
          and _b3_splits == [111.1, 111.2],
          f'ms={_b3_ms} gh={_b3_gh}')

    # the key is per user + car + track + conditions — category no longer splits
    # rows, and distinct cars/conditions keep their own bests
    with app.app_context():
        _upsert_best('smokedriver', 2, '11', '7', 900000, category=1)
        _upsert_best('smokedriver', 9, '11', '5', 900000, category=1)
        n = db.session.query(_Best).filter_by(username='smokedriver').count()
        db.session.commit()
    check('bests: per car + track + conditions rows (unit)',
          n == 4, f'n={n}')

    # Nationality flag for the in-game TT board: recorded from the PostTime's
    # NationalityId and only ever written from a non-zero value — a channel
    # that carried none must not wipe a stored flag.
    with app.app_context():
        _upsert_best('smokedriver', 20, '31', '9', 410000, category=1, vclass=97,
                     nationality_id=31)
        # equal-ms same-run follow-up WITHOUT a nationality keeps the flag
        _upsert_best('smokedriver', 20, '31', '9', 410000, category=1, vclass=97,
                     ghost_b64='bmF0')
        # strictly faster run without a nationality keeps the stored flag too
        _upsert_best('smokedriver', 20, '31', '9', 400000, category=1, vclass=97)
        bnat = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=20, track='31', conditions='9').first()
        _bnat_ms = bnat.stage_time_ms if bnat else None
        _bnat_nat = bnat.nationality_id if bnat else None
        db.session.commit()
    check('bests: nationality never wiped by a value-less channel (unit)',
          _bnat_ms == 400000 and _bnat_nat == 31,
          f'ms={_bnat_ms} nat={_bnat_nat}')

    with app.app_context():
        # a strictly faster run WITH a nationality replaces the stored flag
        _upsert_best('smokedriver', 21, '31', '9', 410000, category=1, vclass=97,
                     nationality_id=5)
        _upsert_best('smokedriver', 21, '31', '9', 400000, category=1, vclass=97,
                     nationality_id=31)
        bnat2 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=21, track='31', conditions='9').first()
        _bnat2_ms = bnat2.stage_time_ms if bnat2 else None
        _bnat2_nat = bnat2.nationality_id if bnat2 else None
        db.session.commit()
    check('bests: strictly faster run replaces the nationality (unit)',
          _bnat2_ms == 400000 and _bnat2_nat == 31,
          f'ms={_bnat2_ms} nat={_bnat2_nat}')

    # The key gains the tyre compound: distinct compounds on the same
    # car + track + conditions keep their own bests, and a slower time on one
    # compound never touches another's row.
    with app.app_context():
        _upsert_best('smokedriver', 12, '21', '9', 300000, category=1, vclass=97,
                     ghost_b64='Y29tcA==', splits=[50.0], tyre_compound=2)
        _upsert_best('smokedriver', 12, '21', '9', 290000, category=1, vclass=97,
                     ghost_b64='Y29tVA==', splits=[49.0], tyre_compound=5)
        # slower time on compound 2 — must not touch either row
        _upsert_best('smokedriver', 12, '21', '9', 350000, category=1, vclass=97,
                     ghost_b64='bG93', tyre_compound=2)
        crows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=12, track='21', conditions='9').all()
        _c_by_compound = {r.tyre_compound: r for r in crows}
        _c2_ms = _c_by_compound.get(2).stage_time_ms if 2 in _c_by_compound else None
        _c2_gh = _c_by_compound.get(2).ghost_data_b64 if 2 in _c_by_compound else None
        _c5_ms = _c_by_compound.get(5).stage_time_ms if 5 in _c_by_compound else None
        db.session.commit()
    check('bests: per tyre compound rows, slower on one leaves the other (unit)',
          len(crows) == 2 and _c2_ms == 300000 and _c2_gh == 'Y29tcA=='
          and _c5_ms == 290000,
          f'rows={len(crows)} c2={_c2_ms}/{_c2_gh} c5={_c5_ms}')

    # Two-step landing: the PostTime (no compound) files a compound=0
    # placeholder; the stage-detail follow-up (compound known, same ms) adopts
    # it — one row, this run's ghost kept, splits absorbed.
    with app.app_context():
        _upsert_best('smokedriver', 13, '22', '9', 500000, category=1, vclass=97,
                     ghost_b64='Z3dob3N0')
        _upsert_best('smokedriver', 13, '22', '9', 500000, category=1, vclass=97,
                     splits=[60.0], tyre_compound=8)
        arows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=13, track='22', conditions='9').all()
        _a = arows[0] if arows else None
        _a_ms = _a.stage_time_ms if _a else None
        _a_comp = _a.tyre_compound if _a else None
        _a_gh = _a.ghost_data_b64 if _a else None
        _a_splits = json.loads(_a.splits_json) if _a and _a.splits_json else None
        db.session.commit()
    check('bests: placeholder adopted by its stage-detail follow-up (unit)',
          len(arows) == 1 and _a_ms == 500000 and _a_comp == 8
          and _a_gh == 'Z3dob3N0' and _a_splits == [60.0],
          f'rows={len(arows)} ms={_a_ms} comp={_a_comp} gh={_a_gh}')

    # A 1 ms skew between the PostTime and its snapshot must still adopt the
    # placeholder (production 2026-11-21: the exact-ms match missed, filed a
    # second row, and the orphaned placeholder later crashed the boot backfill).
    with app.app_context():
        _upsert_best('smokedriver', 14, '23', '9', 500000, category=1, vclass=97,
                     ghost_b64='c2tldw==')
        _upsert_best('smokedriver', 14, '23', '9', 500001, category=1, vclass=97,
                     splits=[61.0], tyre_compound=8)
        srows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=14, track='23', conditions='9').all()
        _s = srows[0] if srows else None
        _s_ms = _s.stage_time_ms if _s else None
        _s_comp = _s.tyre_compound if _s else None
        _s_gh = _s.ghost_data_b64 if _s else None
        db.session.commit()
    check('bests: 1 ms channel skew still adopts the placeholder (unit)',
          len(srows) == 1 and _s_ms == 500000 and _s_comp == 8
          and _s_gh == 'c2tldw==',
          f'rows={len(srows)} ms={_s_ms} comp={_s_comp} gh={_s_gh}')

    # The known-compound path must stamp run_id when the snapshot's ms sits a
    # hair ABOVE the PostTime's (production 2026-11-26: a TT's PostTime filed
    # comp=1 at 157707, its snapshot follow-up carried 157708 — neither the
    # faster nor the equal-ms branch fired, so run_id stayed NULL). A slightly
    # slower attempt filed long after the record was set must NOT re-point it.
    from app.models import StageRun as _SR2
    from datetime import timedelta as _td
    with app.app_context():
        db.session.add(_SR2(username='smokedriver', vehicle_id=16,
                            track_model_id=25, conditions_id=9, time_ms=600001))
        db.session.commit()
        _sr_tt_id = (db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=16).first().id)
        _upsert_best('smokedriver', 16, '25', '9', 600000, category=1, vclass=97,
                     ghost_b64='cG9zdA==', tyre_compound=3)
        # same run's snapshot follow-up, 1 ms slower, moments later:
        _upsert_best('smokedriver', 16, '25', '9', 600001, category=1, vclass=97,
                     splits=[75.0], tyre_compound=3, run_id=_sr_tt_id)
        krows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=16, track='25', conditions='9').all()
        _k = krows[0] if krows else None
        _k_ms = _k.stage_time_ms if _k else None
        _k_run = _k.run_id if _k else None
        # negative: a slightly slower attempt filed long after the record was
        # set must not re-point the pointer nor touch the stored payload.
        db.session.add(_SR2(username='smokedriver', vehicle_id=16,
                            track_model_id=25, conditions_id=9, time_ms=600500))
        if _k is not None:
            _k.submitted_at = utcnow() - _td(hours=1)
        db.session.commit()
        _sr_late_id = (db.session.query(_SR2.id).filter_by(
            username='smokedriver', vehicle_id=16)
            .order_by(_SR2.id.desc()).first()[0])
        _upsert_best('smokedriver', 16, '25', '9', 600500, category=1, vclass=97,
                     ghost_b64='bGF0ZQ==', splits=[76.0], tyre_compound=3,
                     run_id=_sr_late_id)
        krows2 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=16, track='25', conditions='9').all()
        _k2 = krows2[0] if krows2 else None
        _k2_ms = _k2.stage_time_ms if _k2 else None
        _k2_run = _k2.run_id if _k2 else None
        _k2_gh = _k2.ghost_data_b64 if _k2 else None
        # Clean the fixture rows so later sections' global counts stay exact.
        for _r in krows2:
            db.session.delete(_r)
        db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=16).delete()
        db.session.commit()
    check('bests: 1 ms slower snapshot follow-up still stamps run_id (unit)',
          _k_ms == 600000 and _k_run == _sr_tt_id,
          f'ms={_k_ms} run={_k_run}')
    check('bests: later slower attempt does not re-point an older record (unit)',
          _k2_ms == 600000 and _k2_run == _sr_tt_id and _k2_gh == 'cG9zdA==',
          f'ms={_k2_ms} run={_k2_run} gh={_k2_gh}')

    # Cross-worker key collision (production 2026-12-30, DonDiEGO66): a sibling
    # channel on another worker commits this run's key row while we wait on the
    # handler's GET_LOCK, after our pre-lock SELECT pinned its stale snapshot —
    # the lookup misses and the insert violates uq_best_times_key. The retry
    # must roll back, re-read the winner on a fresh snapshot and merge into it;
    # a raw IntegrityError would 500 the POST (in-game: PostTime error).
    with app.app_context():
        db.session.add(_SR2(username='smokedriver', vehicle_id=17,
                            track_model_id=26, conditions_id=9, time_ms=550000))
        db.session.commit()
        _sr_col_id = (db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=17).first().id)
        # The sibling worker's PostTime: committed and present in the DB.
        db.session.add(_Best(vclass='97', track='26', conditions='9',
                             category=1, username='smokedriver',
                             stage_time_ms=550000, vehicle_id=17,
                             livery_id=1, tyre_compound=3, physics='orig',
                             ghost_data_b64='c2libGluZw=='))
        db.session.commit()
        _real_query = db.session.query
        _blind = {'n': 1}

        def _stale_query(*a, **kw):
            # First TimeTrialEntry lookup = the pre-lock SELECT: blind to the
            # committed sibling row (its snapshot predates that commit).
            if _blind['n'] and len(a) == 1 and a[0] is _Best:
                _blind['n'] = 0
                return _real_query(_Best).filter(_Best.id < 0)
            return _real_query(*a, **kw)

        db.session.query = _stale_query
        try:
            _upsert_best('smokedriver', 17, '26', '9', 550000,
                         category=1, vclass=97, splits=[70.0, 71.0],
                         tyre_compound=3, physics='orig', run_id=_sr_col_id)
        finally:
            db.session.query = _real_query
        crows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=17, track='26',
            conditions='9').all()
        _c = crows[0] if crows else None
        _c_ms = _c.stage_time_ms if _c else None
        _c_run = _c.run_id if _c else None
        _c_splits = json.loads(_c.splits_json) if _c and _c.splits_json else None
        _c_gh = _c.ghost_data_b64 if _c else None
        # Clean the fixture rows so later sections' global counts stay exact.
        for _r in crows:
            db.session.delete(_r)
        db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=17).delete()
        db.session.commit()
    check('bests: cross-worker key collision merges into sibling row (unit)',
          len(crows) == 1 and _c_ms == 550000 and _c_run == _sr_col_id
          and _c_splits == [70.0, 71.0] and _c_gh == 'c2libGluZw==',
          f'rows={len(crows)} ms={_c_ms} run={_c_run}')

    # run_id identity: the client buffer can flush one run as TWO records —
    # the full merged half and a degraded RPC-only half (its twin timed out in
    # between). The degraded half carries no snapshot track, so the layout
    # backfill keys it under the event leg's track id — a different key
    # position the group query can never see the other row under (production
    # 2027-01-01: 20 twin run_ids in 24 h; the twins are what show up on the
    # front page without input/tyres/camera). The stub-shaped sibling must
    # collapse into the richer row instead of filing a twin.
    with app.app_context():
        db.session.add(_SR2(username='smokedriver', vehicle_id=33,
                            track_model_id=40, conditions_id=9, time_ms=700000))
        db.session.commit()
        _sr_twin1 = (db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=33).first().id)
        # (a) the full merged half lands first, under the snapshot's track
        _upsert_best('smokedriver', 33, '40', '9', 700000, category=1, vclass=97,
                      ghost_b64='ZnVs', run_id=_sr_twin1)
        # the degraded half lands second: no track content at all, backfilled
        # under a different track id
        _upsert_best('smokedriver', 33, '41', '0', 700000, run_id=_sr_twin1,
                      splits=[40.0, 41.0], livery_id=501)
        tw1 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=33).all()
        _tw1n = len(tw1)
        _tw1_track = tw1[0].track if tw1 else None
        _tw1_splits = json.loads(tw1[0].splits_json) if tw1 and tw1[0].splits_json else None
        _tw1_liv = tw1[0].livery_id if tw1 else None
        for _r in tw1:
            db.session.delete(_r)
        db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=33).delete()
        db.session.commit()
    check('bests: run_id twin — degraded half absorbed by the full row (unit)',
          _tw1n == 1 and _tw1_track == '40' and _tw1_splits == [40.0, 41.0]
          and _tw1_liv == 501,
          f'n={_tw1n} tr={_tw1_track} splits={_tw1_splits}')

    with app.app_context():
        db.session.add(_SR2(username='smokedriver', vehicle_id=34,
                            track_model_id=42, conditions_id=9, time_ms=800000))
        db.session.commit()
        _sr_twin2 = (db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=34).first().id)
        # (b) the degraded half lands FIRST: the stub is filed under the
        # backfilled track; the full half follows under the snapshot's own
        # track and must delete the stub, filing its row on its own key
        _upsert_best('smokedriver', 34, '42', '0', 800000, run_id=_sr_twin2)
        _upsert_best('smokedriver', 34, '43', '9', 800000, category=1, vclass=97,
                      ghost_b64='ZnVs', splits=[60.0], tyre_compound=8,
                      run_id=_sr_twin2)
        tw2 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=34).all()
        _tw2n = len(tw2)
        _tw2 = tw2[0] if tw2 else None
        _tw2_track = _tw2.track if _tw2 else None
        _tw2_cond = _tw2.conditions if _tw2 else None
        _tw2_comp = _tw2.tyre_compound if _tw2 else None
        for _r in tw2:
            db.session.delete(_r)
        db.session.query(_SR2).filter_by(
            username='smokedriver', vehicle_id=34).delete()
        db.session.commit()
    check('bests: run_id twin — late full half deletes the earlier stub (unit)',
          _tw2n == 1 and _tw2_track == '43' and _tw2_cond == '9' and _tw2_comp == 8,
          f'n={_tw2n} tr={_tw2_track}/{_tw2_cond} comp={_tw2_comp}')

    with app.app_context():
        # (c) the guard is strict: when TWO real rows already share the run_id
        # (the RX best-lap stamp's shape) a further arrival must not delete
        # anything — it falls through and files under its own key only.
        _upsert_best('smokedriver', 35, '45', '9', 900000, category=1, vclass=97,
                      ghost_b64='YX==', run_id=990001)
        _upsert_best('smokedriver', 35, '45', '10', 900000, category=1, vclass=97,
                      ghost_b64='YWI=', run_id=990001)
        _upsert_best('smokedriver', 35, '46', '0', 900000, run_id=990001)
        tw3 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=35).all()
        _tw3n = len(tw3)
        _tw3_gh = {r.conditions: r.ghost_data_b64 for r in tw3}
        for _r in tw3:
            db.session.delete(_r)
        db.session.commit()
    check('bests: run_id twin — multiple real rows are never merged (unit)',
          _tw3n == 3 and _tw3_gh.get('9') == 'YX=='
          and _tw3_gh.get('10') == 'YWI=',
          f'n={_tw3n} gh={_tw3_gh}')

    # The boot backfill must merge an orphaned placeholder into its existing
    # per-compound sibling (the production 2026-11-21 crash loop) instead of
    # violating the unique key: keep the strictly faster time, one row remains.
    from app.models import StageRun as _SR
    from app import _ensure_best_times_compound as _ebtc
    with app.app_context():
        db.session.add(_SR(username='smokedriver', vehicle_id=15, track_model_id=24,
                           conditions_id=9, time_ms=500000, tyre_compound=8))
        db.session.add(_Best(vclass='97', track='24', conditions='9', category=1,
                             username='smokedriver', stage_time_ms=500000,
                             vehicle_id=15, livery_id=1, tyre_compound=0))
        db.session.add(_Best(vclass='97', track='24', conditions='9', category=1,
                             username='smokedriver', stage_time_ms=500001,
                             vehicle_id=15, livery_id=1, tyre_compound=8))
        db.session.commit()
        _ebtc(db)
        orows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=15, track='24', conditions='9').all()
        _o = orows[0] if orows else None
        _o_ms = _o.stage_time_ms if _o else None
        _o_comp = _o.tyre_compound if _o else None
        # Clean the fixture rows so later sections' global counts stay exact.
        for _r in orows:
            db.session.delete(_r)
        db.session.query(_SR).filter_by(
            username='smokedriver', vehicle_id=15).delete()
        db.session.commit()
    check('bests: boot backfill merges orphaned placeholder into sibling (unit)',
          len(orows) == 1 and _o_ms == 500000 and _o_comp == 8,
          f'rows={len(orows)} ms={_o_ms} comp={_o_comp}')

    # New best on a known compound: the PostTime placeholder's ghost must ride
    # along into the replace (the stage-detail channel itself carries no ghost),
    # and the placeholder is dropped.
    with app.app_context():
        _upsert_best('smokedriver', 13, '22', '9', 490000, category=1, vclass=97,
                     ghost_b64='bmV3YmVzdA==')
        _upsert_best('smokedriver', 13, '22', '9', 490000, category=1, vclass=97,
                     splits=[59.0], tyre_compound=8)
        mrows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=13, track='22', conditions='9').all()
        _m = mrows[0] if mrows else None
        _m_ms = _m.stage_time_ms if _m else None
        _m_comp = _m.tyre_compound if _m else None
        _m_gh = _m.ghost_data_b64 if _m else None
        _m_splits = json.loads(_m.splits_json) if _m and _m.splits_json else None
        db.session.commit()
    check('bests: faster known-compound run merges placeholder ghost (unit)',
          len(mrows) == 1 and _m_ms == 490000 and _m_comp == 8
          and _m_gh == 'bmV3YmVzdA==' and _m_splits == [59.0],
          f'rows={len(mrows)} ms={_m_ms} comp={_m_comp} gh={_m_gh}')

    # Production 2026-11-28: an old per-compound PB row exists; a new best's
    # PostTime files a comp=0 placeholder (the nearest-row fallback rejects the
    # old PB — over a second slower), then the snapshot follow-up (1 ms over,
    # compound known) updates the old PB in place and orphans the placeholder —
    # the board keeps showing the faster orphan with blank metadata until the
    # next boot backfill. The follow-up must take the fresh skewed-ms
    # placeholder as its vessel: one row, this run's ghost + category, the
    # PostTime's (faster) ms, run_id stamped.
    with app.app_context():
        db.session.add(_Best(vclass='99', track='26', conditions='1', category=1,
                             username='smokedriver', stage_time_ms=145000,
                             vehicle_id=17, livery_id=1, tyre_compound=6))
        db.session.commit()
        _upsert_best('smokedriver', 17, '26', '1', 130588, category=2, vclass=99,
                     livery_id=2897, ghost_b64='bmV3cmVu', splits=[37.3, 31.9])
        _upsert_best('smokedriver', 17, '26', '1', 130589, vclass=99,
                     livery_id=2897, splits=[37.3, 31.9], tyre_compound=6,
                     run_id=42)
        trows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=17, track='26', conditions='1').all()
        _t = trows[0] if trows else None
        _t_ms = _t.stage_time_ms if _t else None
        _t_comp = _t.tyre_compound if _t else None
        _t_gh = _t.ghost_data_b64 if _t else None
        _t_run = _t.run_id if _t else None
        _t_cat = _t.category if _t else None
        # negative: a placeholder filed long ago (its client died between
        # PostTime and snapshot) must NOT be taken as this run's vessel — it
        # keeps waiting for the boot backfill.
        db.session.add(_Best(vclass='99', track='27', conditions='1', category=2,
                             username='smokedriver', stage_time_ms=130588,
                             vehicle_id=18, livery_id=1, tyre_compound=0))
        db.session.add(_Best(vclass='99', track='27', conditions='1', category=1,
                             username='smokedriver', stage_time_ms=145000,
                             vehicle_id=18, livery_id=1, tyre_compound=6))
        db.session.commit()
        _old_ph = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=18, tyre_compound=0).first()
        _old_ph.submitted_at = utcnow() - _td(hours=2)
        db.session.commit()
        _upsert_best('smokedriver', 18, '27', '1', 130589, vclass=99,
                     livery_id=2897, splits=[37.3], tyre_compound=6, run_id=43)
        urows = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=18, track='27', conditions='1').all()
        _u_comps = sorted(r.tyre_compound for r in urows)
        # Clean the fixture rows so later sections' global counts stay exact.
        for _r in trows + urows:
            db.session.delete(_r)
        db.session.commit()
    check('bests: fresh skewed-ms placeholder merged into existing PB row (unit)',
          len(trows) == 1 and _t_ms == 130588 and _t_comp == 6
          and _t_gh == 'bmV3cmVu' and _t_run == 42 and _t_cat == 2,
          f'rows={len(trows)} ms={_t_ms} comp={_t_comp} gh={_t_gh} run={_t_run}')
    check('bests: stale placeholder (crashed run) not taken as vessel (unit)',
          _u_comps == [0, 6], f'comps={_u_comps}')

    # ── Ghost decode at ingest (G1/G4/G5/G6/G7/G8) ─────────────
    from app.ghost import decode_meta as _decode_meta
    from app.models import GhostDecode as _GD

    # decode_meta round-trip
    _gb = _make_ghost_b64([10000, 20000], 30000, penalty_ms=5000)
    _gm = _decode_meta(_gb)
    check('ghost: decode_meta round-trip (unit)',
          _gm is not None and _gm['sector_times_ms'] == [10000, 20000]
          and _gm['total_time_ms'] == 30000 and _gm['penalty_ms'] == 5000,
          f'meta={_gm}')

    # decode_meta returns None for garbage
    check('ghost: decode_meta rejects garbage (unit)',
          _decode_meta('bm90IGEgZ2hvc3Q=') is None)

    # _upsert_best with splits_authoritative + penalties_ms
    from app.game_api import _upsert_best as _ub2, _ghost_cache_store, _ghost_cache_lookup
    with app.app_context():
        _ub2('smokedriver', 50, '41', '9', 300000, category=1, vclass=97,
             ghost_b64=_gb, splits=[10.0, 20.0], penalties_ms=5000,
             splits_authoritative=True)
        _g1 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=50, track='41', conditions='9').first()
        _g1_sj = json.loads(_g1.splits_json) if _g1 and _g1.splits_json else None
        _g1_pm = _g1.penalties_ms if _g1 else None
        db.session.commit()
    check('bests: authoritative ghost splits + penalty stored (unit)',
          _g1_sj == [10.0, 20.0] and _g1_pm == 5000,
          f'splits={_g1_sj} pm={_g1_pm}')

    # non-authoritative same-run absorb: fills missing fields but does NOT
    # overwrite existing splits or penalty
    with app.app_context():
        _ub2('smokedriver', 50, '41', '9', 300000, category=1, vclass=97,
             ghost_b64='bmV3', splits=[99.0], penalties_ms=999)
        _g2 = db.session.query(_Best).filter_by(
            username='smokedriver', vehicle_id=50, track='41', conditions='9').first()
        _g2_sj = json.loads(_g2.splits_json) if _g2 and _g2.splits_json else None
        _g2_pm = _g2.penalties_ms if _g2 else None
        db.session.commit()
    check('bests: non-authoritative same-run keeps existing splits+penalty (unit)',
          _g2_sj == [10.0, 20.0] and _g2_pm == 5000,
          f'splits={_g2_sj} pm={_g2_pm}')

    # ghost cache store + lookup
    with app.app_context():
        _ghost_cache_store('smokedriver', 41, 300000, '[1.0, 2.0]', 500)
        hit = _ghost_cache_lookup('smokedriver', 41, 300500)  # within 1000 ms tol
        miss = _ghost_cache_lookup('smokedriver', 41, 999000)  # too far
        _hit_sj = json.loads(hit.splits_json) if hit else None
        _hit_pm = hit.penalties_ms if hit else None
        db.session.commit()
    check('ghost: cache store + lookup (unit)',
          _hit_sj == [1.0, 2.0] and _hit_pm == 500 and miss is None,
          f'hit_sj={_hit_sj} hit_pm={_hit_pm}')

    # stats-record retired (#56): the endpoint is a no-op (proxied runs now land
    # in stage_runs via /api/game/stage-detail); snapshot the baseline first so
    # the deltas are deterministic regardless of earlier submissions.
    from app.models import User as _User
    with app.app_context():
        _u0 = db.session.query(_User).filter_by(username='smokedriver').first()
        _base_dist = _u0.total_distance_m or 0
        _base_stages = _u0.stages_driven or 0

    r = client.post('/api/game/stats-record', headers=headers, json={
        'source_type': 'timetrial', 'vehicle_id': 5, 'track_id': 90,
        'time_ms': 61234, 'clean': True,
    })
    check('stats-record timetrial ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stats-record', headers=headers, json={
        'source_type': 'official', 'vehicle_id': 7, 'time_ms': 90000,
        'distance_m': 5305, 'clean': True,
    })
    check('stats-record official ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stats-record', headers=headers, json={
        'source_type': 'official', 'vehicle_id': 7, 'distance_m': 0, 'clean': False,
    })
    check('stats-record DNF ok (no-op)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    with app.app_context():
        from app.models import TimeTrialEntry as _Best2
        _bt = db.session.query(_Best2).filter_by(
            username='smokedriver', vehicle_id=5, track='90').first()
        _u1 = db.session.query(_User).filter_by(username='smokedriver').first()
        _dist_delta = (_u1.total_distance_m or 0) - _base_dist
        _stages_delta = (_u1.stages_driven or 0) - _base_stages
    check('stats-record retired: no best_times row written (#56)',
          _bt is None, f'row={_bt}')
    check('stats-record retired: lifetime counters untouched (#56)',
          _dist_delta == 0 and _stages_delta == 0,
          f'dist_delta={_dist_delta} stages_delta={_stages_delta}')

    # ── stage-detail: merged StageEnded + StageComplete (append-only) ───
    r = client.post('/api/game/stage-detail', json={})
    check('stage-detail rejects missing token', r.status_code == 401,
          f'status={r.status_code}')

    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900001, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 2, 'track_id': 636, 'track_model_id': 636,
        'location_id': 4, 'stage_conditions_id': 26,
        'vehicle_class_id': 97, 'vehicle_id': 565, 'event_id': 'evt-smoke',
        'player_finished': True, 'race_position': 1,
        'stage_time_seconds': 155.99, 'stage_time_ms': 155990,
        'distance_driven': 48210, 'using_wheel': True, 'using_assists': False,
        'is_hardcore_damage_enabled': True,
        'library_id': 'lib_direct_input', 'driver_name': 'Simucube 2 Pro',
        'g_separate_days_played_count': 12, 'g_total_seconds_played': 43200,
        'g_session_count': 7,
        'splits': [41.871, 41.021, 39.225, 33.877],
        'flat_stage_index': 2,
        'metres_cam_head': 48210.0,
    })
    check('stage-detail merged record ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # Half-merged record (only the StageEnded snapshot arrived — DNF shape).
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900002, 'event_index': 0, 'stage_index': 1,
        'challenge_type': -1, 'track_id': 630, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5, 'stage_time_seconds': 0.0,
    })
    check('stage-detail half-merged record ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    with app.app_context():
        from app.models import StageRun
        _sr = (db.session.query(StageRun)
               .filter_by(username='smokedriver')
               .order_by(StageRun.id).all())
        _sr0 = _sr[0] if len(_sr) > 0 else None
        _sr1 = _sr[1] if len(_sr) > 1 else None
    check('stage-detail: two append-only rows (no upsert)', len(_sr) == 2,
          f'n={len(_sr)}')
    check('stage-detail: merged row keeps both halves',
          _sr0 is not None and _sr0.time_ms == 155990
          and _sr0.source_type == 'club' and _sr0.event_id == 'evt-smoke'
          and _sr0.input_name == 'Simucube 2 Pro' and _sr0.distance_m == 48210
          and _sr0.using_wheel is True and _sr0.hardcore_damage is True
          and _sr0.g_days_played == 12,
          f'row={_sr0}')
    check('stage-detail: splits/flat index + normalized method/camera stored',
          _sr0 is not None
          and json.loads(_sr0.splits_json) == [41.871, 41.021, 39.225, 33.877]
          and _sr0.flat_stage_index == 2
          and _sr0.input_method == 'wheel'
          and _sr0.camera_position == 'head',
          f'splits={_sr0.splits_json if _sr0 else None} '
          f'flat={_sr0.flat_stage_index if _sr0 else None} '
          f'method={_sr0.input_method if _sr0 else None} '
          f'cam={_sr0.camera_position if _sr0 else None}')
    check('stage-detail: half row stores what it has (ct=-1 without a PostTime files unlabeled)',
          _sr1 is not None and _sr1.source_type == 'unknown'
          and _sr1.player_finished is False and _sr1.time_ms == 0
          and _sr1.input_name is None and _sr1.distance_m is None
          and _sr1.splits_json is None and _sr1.flat_stage_index is None
          and _sr1.input_method is None and _sr1.camera_position is None,
          f'row={_sr1}')

    # Retransmitted RPC for an already-merged stage slot collapses into the
    # existing row (the merged record is richer, so it wins).
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900001, 'event_index': 0, 'stage_index': 0,
        'vehicle_id': 565, 'stage_time_ms': 155990, 'distance_driven': 48210,
    })
    check('stage-detail retransmit ok', (r.get_json() or {}).get('ok') is True)

    # Half row first, merged record second for the same slot: the richer
    # record replaces it in place.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900003, 'event_index': 0, 'stage_index': 2,
        'vehicle_id': 565, 'stage_time_ms': 99000, 'distance_driven': 1200,
    })
    check('stage-detail half-first ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900003, 'event_index': 0, 'stage_index': 2,
        'challenge_type': 2, 'track_id': 636, 'location_id': 4,
        'vehicle_class_id': 97, 'vehicle_id': 565, 'event_id': 'evt-smoke',
        'player_finished': True, 'stage_time_ms': 99000, 'distance_driven': 1200,
        'library_id': 'lib_direct_input', 'driver_name': 'Simucube 2 Pro',
    })
    check('stage-detail merged-after-half ok', (r.get_json() or {}).get('ok') is True)

    # DNF close-out: the per-stage distance + camera are genuine partial
    # values and are kept; unknown source + event_id resolves to club.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900004, 'event_index': 0, 'stage_index': 3,
        'vehicle_id': 565, 'event_id': 'evt-smoke', 'player_finished': False,
        'player_end_status': 5, 'stage_time_ms': 323787, 'distance_driven': 228330,
        'metres_cam_head': 9949.0,
    })
    check('stage-detail DNF close-out ok', (r.get_json() or {}).get('ok') is True)

    with app.app_context():
        from app.models import StageRun
        _sr = (db.session.query(StageRun)
               .filter_by(username='smokedriver')
               .order_by(StageRun.id).all())
        _by_slot = {(s.challenge_id, s.stage_index): s for s in _sr}
    check('stage-detail: retransmit added no row (4 slots, 4 rows)', len(_sr) == 4,
          f'n={len(_sr)}')
    _m = _by_slot.get((900001, 0))
    check('stage-detail: merged row intact after half retransmit',
          _m is not None and _m.input_name == 'Simucube 2 Pro'
          and _m.source_type == 'club' and _m.distance_m == 48210, f'row={_m}')
    _h = _by_slot.get((900003, 2))
    check('stage-detail: merged-after-half replaced the half row',
          _h is not None and _h.track_id == 636 and _h.input_name == 'Simucube 2 Pro'
          and _h.player_finished is True, f'row={_h}')
    _d = _by_slot.get((900004, 3))
    check('stage-detail: DNF row keeps its per-stage distance + camera, club source',
          _d is not None and _d.distance_m == 228330 and _d.source_type == 'club'
          and _d.player_end_status == 5 and _d.camera_position == 'head',
          f'row={_d}')

    # RPC-only DNF half (no snapshot arrived): the RPC's per-stage distance +
    # its camera metres are still genuine partial values.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900005, 'event_index': 1, 'stage_index': 4,
        'vehicle_id': 565, 'event_id': 'evt-smoke', 'race_status': 5,
        'stage_time_ms': 900000, 'distance_driven': 32120,
        'metres_cam_bonnet': 48210.5,
    })
    check('stage-detail rpc-only DNF ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _d2 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900005,
                          stage_index=4).first())
    check('stage-detail: rpc-only DNF keeps its per-stage distance + camera',
          _d2 is not None and _d2.distance_m == 32120
          and _d2.camera_position == 'bonnet' and _d2.player_finished is False,
          f'row={_d2}')

    # Buggy-snapshot shape (observed live 2026-12-29, seven club rows): the
    # EgoNet snapshot says player_finished=False (even with end status 0)
    # while the RPC half records a clean finish (race_status=0) — the
    # authoritative finish signal must win, so the row counts as finished.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900015, 'event_index': 0, 'stage_index': 5,
        'challenge_type': 2, 'track_id': 636, 'track_model_id': 636,
        'location_id': 4, 'vehicle_class_id': 97, 'vehicle_id': 565,
        'event_id': 'evt-smoke', 'player_finished': False,
        'player_end_status': 0, 'race_status': 0,
        'stage_time_ms': 191066, 'distance_driven': 6847,
        'splits': [49.213, 51.877, 44.599, 45.377],
        'flat_stage_index': 16,
    })
    check('stage-detail buggy-snapshot finish ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        from app.models import StageRun
        _bf = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900015).first())
    check("stage-detail: race_status=0 wins over the snapshot's player_finished=0",
          _bf is not None and _bf.player_finished is True
          and _bf.time_ms == 191066 and _bf.flat_stage_index == 16,
          f'row={_bf}')
    # Wipe the probe row so later global StageRun count pins stay intact.
    with app.app_context():
        from app.models import StageRun as _SRBF
        db.session.query(_SRBF).filter_by(challenge_id=900015).delete()
        db.session.commit()

    # Wrecked-stage half (v0.1.93): the dispatcher feeds the wrecked stage's
    # own key with PARTIAL splits — fewer segments than a clean finish, only
    # the split points the car actually reached — plus its flat ordinal, so
    # the board row exists and shows completed sectors on a terminal damage.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900006, 'event_index': 0, 'stage_index': 1,
        'vehicle_id': 565, 'event_id': 'evt-smoke', 'race_status': 4,
        'splits': [38.214, 41.902], 'flat_stage_index': 7,
    })
    check('stage-detail wrecked-stage half ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _d3 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900006,
                          stage_index=1).first())
    check('stage-detail: wrecked row stores partial splits + flat index',
          _d3 is not None and json.loads(_d3.splits_json) == [38.214, 41.902]
          and _d3.flat_stage_index == 7 and _d3.player_finished is False,
          f'row={_d3}')
    # Wipe the probe row so later global StageRun count pins stay intact.
    with app.app_context():
        from app.models import StageRun as _SR4
        db.session.query(_SR4).filter_by(challenge_id=900006).delete()
        db.session.commit()

    # Wrecked-stage halves racing (v0.1.93+): on a single-stage leg the close-
    # out half and the wrecked detail half share one buffer key, so when the
    # StageEnded snapshot lands between their feeds the merged close-out POSTs
    # first and the detail half (partial splits + flat index) arrives second —
    # it must gap-fill the stored row instead of being dropped.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900007, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 2, 'track_id': 636, 'track_model_id': 636,
        'location_id': 4, 'vehicle_class_id': 97, 'vehicle_id': 565,
        'event_id': 'evt-smoke', 'player_finished': False, 'race_status': 5,
        'stage_time_ms': 217641, 'distance_driven': 228330,
        'library_id': 'lib_direct_input', 'metres_cam_head': 9949.0,
    })
    check('stage-detail wreck close-out half ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900007, 'event_index': 0, 'stage_index': 0,
        'vehicle_id': 565, 'event_id': 'evt-smoke', 'race_status': 5,
        'splits': [38.214, 41.902], 'flat_stage_index': 7,
    })
    check('stage-detail wreck detail half ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _d4 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900007,
                          stage_index=0).all())
    check('stage-detail: wreck halves collapsed to one row', len(_d4) == 1,
          f'n={len(_d4)}')
    _d4 = _d4[0] if _d4 else None
    check('stage-detail: late detail half gap-fills splits + flat, keeps close-out data',
          _d4 is not None
          and json.loads(_d4.splits_json) == [38.214, 41.902]
          and _d4.flat_stage_index == 7
          and _d4.time_ms == 217641
          and _d4.distance_m == 228330
          and _d4.camera_position == 'head'
          and _d4.input_method == 'wheel'
          and _d4.player_finished is False,
          f'row={_d4}')

    # Same race in reverse order: the detail half flushes first (time 0), the
    # merged close-out follows — its real time must land without wiping the
    # splits/flat already stored. A half with no source info stores 'unknown';
    # the later half's real type upgrades it.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900008, 'event_index': 0, 'stage_index': 0,
        'vehicle_id': 565, 'splits': [44.103, 39.877], 'flat_stage_index': 3,
    })
    check('stage-detail wreck detail half first ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900008, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 2, 'track_id': 636, 'track_model_id': 636,
        'location_id': 4, 'vehicle_class_id': 97, 'vehicle_id': 565,
        'event_id': 'evt-smoke', 'player_finished': False, 'race_status': 5,
        'stage_time_ms': 300000, 'distance_driven': 180240,
        'library_id': 'lib_direct_input', 'metres_cam_dash': 180240.0,
    })
    check('stage-detail wreck close-out second ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _d5 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900008,
                          stage_index=0).all())
    check('stage-detail: reverse-order wreck halves collapsed to one row', len(_d5) == 1,
          f'n={len(_d5)}')
    _d5 = _d5[0] if _d5 else None
    check('stage-detail: close-out fills time/source, keeps early splits + flat',
          _d5 is not None
          and json.loads(_d5.splits_json) == [44.103, 39.877]
          and _d5.flat_stage_index == 3
          and _d5.time_ms == 300000
          and _d5.distance_m == 180240
          and _d5.camera_position == 'dash'
          and _d5.input_method == 'wheel'
          and _d5.source_type == 'club'
          and _d5.event_id == 'evt-smoke',
          f'row={_d5}')

    # Wipe both probe slots so later global StageRun count pins stay intact.
    with app.app_context():
        from app.models import StageRun as _SR5
        db.session.query(_SR5).filter(
            _SR5.challenge_id.in_((900007, 900008))).delete(synchronize_session=False)
        db.session.commit()

    # DNF close-out burst (dom29 shape): a terminal wreck fires one StageEnded
    # snapshot per remaining stage of the event — same cumulative time, distinct
    # stage_index — and the buffer flushes each as its own record. Only the
    # LOWEST index is the stage actually driven; the siblings must collapse into
    # it (absorbing the RPC half that merged into the last index) instead of
    # spamming recent-times with N rows. Descending arrival first (observed).
    _burst = {
        'challenge_type': 1, 'track_id': 580, 'track_model_id': 580,
        'vehicle_id': 469, 'player_finished': False, 'player_end_status': 5,
        'stage_time_seconds': 63.314,
    }
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900010, 'event_index': 0, 'stage_index': 7,
        'stage_time_ms': 63314, 'distance_driven': 63314, 'using_wheel': True,
        'comp_damage': {'engine': 0, 'gearbox': 0, 'front_left_wing': 82},
        'flat_stage_index': 7,
    })
    check('stage-detail DNF burst idx7 ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900010, 'event_index': 0, 'stage_index': 3,
        'flat_stage_index': 3,
    })
    check('stage-detail DNF burst idx3 ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900010, 'event_index': 0, 'stage_index': 0,
        'library_id': 'lib_direct_input', 'driver_name': 'Simucube 2 Pro',
        'metres_cam_head': 62900.0, 'flat_stage_index': 0,
    })
    check('stage-detail DNF burst idx0 ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _b1 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900010).all())
    check('stage-detail: descending DNF burst collapsed to the wrecked stage',
          len(_b1) == 1 and _b1[0].stage_index == 0, f'n={len(_b1)}')
    _b1 = _b1[0] if _b1 else None
    check('stage-detail: burst keeper keeps its own slot + absorbs the RPC half',
          _b1 is not None and _b1.flat_stage_index == 0 and _b1.time_ms == 63314
          and _b1.distance_m == 62900 and _b1.using_wheel is True
          and _b1.comp_damage_json is not None and _b1.source_type == 'official'
          and _b1.input_name == 'Simucube 2 Pro' and _b1.camera_position == 'head',
          f'row={_b1}')

    # Same burst, ascending arrival: the wrecked stage lands first and every
    # later sibling folds into it (no row churn), RPC half included.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900011, 'event_index': 0, 'stage_index': 0,
        'library_id': 'lib_direct_input', 'driver_name': 'Simucube 2 Pro',
        'metres_cam_head': 62900.0, 'flat_stage_index': 0,
    })
    check('stage-detail DNF burst idx0-first ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900011, 'event_index': 0, 'stage_index': 4,
        'flat_stage_index': 4,
    })
    check('stage-detail DNF burst idx4 ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        **_burst, 'challenge_id': 900011, 'event_index': 0, 'stage_index': 7,
        'stage_time_ms': 63314, 'distance_driven': 63314, 'using_wheel': True,
        'comp_damage': {'engine': 0, 'gearbox': 0, 'front_left_wing': 82},
        'flat_stage_index': 7,
    })
    check('stage-detail DNF burst idx7-last ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun
        _b2 = (db.session.query(StageRun)
               .filter_by(username='smokedriver', challenge_id=900011).all())
    check('stage-detail: ascending DNF burst collapsed to the wrecked stage',
          len(_b2) == 1 and _b2[0].stage_index == 0, f'n={len(_b2)}')
    _b2 = _b2[0] if _b2 else None
    check('stage-detail: late RPC half folded into the keeper without a new row',
          _b2 is not None and _b2.flat_stage_index == 0 and _b2.time_ms == 63314
          and _b2.using_wheel is True and _b2.comp_damage_json is not None,
          f'row={_b2}')

    # Wipe both probe challenges so later global StageRun count pins stay intact.
    with app.app_context():
        from app.models import StageRun as _SR6
        db.session.query(_SR6).filter(
            _SR6.challenge_id.in_((900010, 900011))).delete(synchronize_session=False)
        db.session.commit()

    # DNF close-out completeness (Dec-30 shape): the snapshot can drop the
    # event id and/or the track model — the deterministic club-challenge id
    # (md5 of the event id, 200000 space) + the championship layout resolve
    # both, so the row lands complete instead of trackless.
    with app.app_context():
        from app.game_api import _stable_int_id as _sid_bf
        from app.models import Event as _EvBF
        from dr2server.game_data import Track as _TrackBF
        _bf_stages = [
            {'name': 'BF Stage 1', 'track_id': 580, 'distance_km': 9.0,
             'conditions_id': 5, 'conditions': 'Dry',
             'surface_deg': 'Medium', 'service_area': 'Medium'},
            {'name': 'BF Stage 2', 'track_id': 578, 'distance_km': 8.0,
             'conditions_id': 5, 'conditions': 'Dry',
             'surface_deg': 'Medium', 'service_area': 'Medium'},
        ]
        db.session.add(_EvBF(
            id='evt-dnf-bf', schema_version=2, name='Smoke DNF BF',
            type='daily', location='Portugal', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps(_bf_stages),
            settings_json=json.dumps({'mode': 'multi'}),
            legs_json=json.dumps([{'location': 'Portugal',
                                   'car_class': 'Gravel 1',
                                   'surface': 'Gravel',
                                   'duration': {'days': 0, 'hours': 1, 'mins': 0},
                                   'stages': _bf_stages}]),
            active=False,
        ))
        db.session.commit()
        _chal_bf = _sid_bf('evt-dnf-bf', 200000)
    # Invalidate the reverse-map cache: an earlier probe may have built it
    # before this event existed.
    import app.game_api as _ga_bf
    _ga_bf._chal_reverse_cache.update({'at': 0.0, 'map': {}})

    # Shape (b): snapshot with no event id AND no track — both resolved.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': _chal_bf, 'event_index': 0, 'stage_index': 1,
        'vehicle_id': 565, 'player_finished': False, 'race_status': 5,
        'stage_time_ms': 123456,
    })
    check('stage-detail DNF no-event snapshot ok',
          (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun as _SRBF
        _bf1 = (db.session.query(_SRBF)
                .filter_by(username='smokedriver', challenge_id=_chal_bf,
                           stage_index=1).first())
    check('stage-detail: dropped event id restored from the club challenge id',
          _bf1 is not None and _bf1.event_id == 'evt-dnf-bf'
          and _bf1.source_type == 'club' and _bf1.track_model_id == 578
          and _bf1.location_id == int(_TrackBF.SALIDA_DESDE_MONTVERD.location.value)
          and _bf1.flat_stage_index == 1, f'row={_bf1}')

    # Shape (a): event id present, track model dropped — layout resolves it.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': _chal_bf + 1, 'event_index': 0, 'stage_index': 0,
        'vehicle_id': 565, 'event_id': 'evt-dnf-bf',
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 99999,
    })
    check('stage-detail DNF no-track snapshot ok',
          (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun as _SRBF
        _bf2 = (db.session.query(_SRBF)
                .filter_by(username='smokedriver', challenge_id=_chal_bf + 1,
                           stage_index=0).first())
    check('stage-detail: dropped track model restored from the layout',
          _bf2 is not None and _bf2.track_model_id == 580
          and _bf2.location_id == int(_TrackBF.DESCENSO_POR_CARRETERA.location.value)
          and _bf2.source_type == 'club', f'row={_bf2}')

    # Wipe both probes.
    with app.app_context():
        from app.models import Event as _EvBF, StageRun as _SRBF
        db.session.query(_SRBF).filter_by(event_id='evt-dnf-bf').delete(
            synchronize_session=False)
        db.session.query(_EvBF).filter_by(id='evt-dnf-bf').delete()
        db.session.commit()

    # Lobby-route runs: the /lo/ feed stamps source_route onto the snapshot
    # half, and the web side labels them 'lobby' — their challenge_type is
    # always -1, so without the stamp they would file as time trials. A
    # mirror-route ct=-1 run is labelled by its PostTime category instead —
    # no PostTime (the probe DNF shapes never file one) -> unlabeled
    # ('unknown'): since LO 0.7.41 a ct=-1 snapshot on /mirror//mod/ without a
    # PostTime is a DNF/retire or a late PostTime copy, never a lobby run
    # (those go to /lobby/ and are labeled by the route stamp). DNF shapes
    # keep the probes out of best_times.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900009, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 642, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_seconds': 88.2179, 'source_route': 'lobby',
    })
    check('stage-detail lobby-route record ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900012, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 642, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_seconds': 91.5, 'source_route': 'mirror',
    })
    check('stage-detail mirror-route record ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun as _SR6
        _lb = db.session.query(_SR6).filter_by(challenge_id=900009).first()
        _mi = db.session.query(_SR6).filter_by(challenge_id=900012).first()
    check('stage-detail: lobby route labels the run source_type=lobby',
          _lb is not None and _lb.source_type == 'lobby'
          and _lb.time_ms == 88218, f'row={_lb}')
    check('stage-detail: ct=-1 without a matching PostTime files unlabeled',
          _mi is not None and _mi.source_type == 'unknown', f'row={_mi}')

    # ct=-1 category resolution (Dec-26 decision): the run's PostTime files a
    # best_times row first — as in game, where the snapshot flush trails it —
    # and the stage-detail ingest resolves the label from its category:
    # 2 -> timetrial, 1 -> event. DNF shapes keep the probes out of
    # best_times; the explicit tt-submit rows are wiped below.
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 97, 'track_model_id': 644, 'conditions_id': 26,
        'category': 2, 'vehicle_id': 565, 'stage_time_ms': 152300,
    })
    check('tt submit (cat 2) ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900013, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 644, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 152300, 'source_route': 'mirror',
    })
    check('stage-detail mirror TT (cat 2) ok',
          (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 97, 'track_model_id': 645, 'conditions_id': 26,
        'category': 1, 'vehicle_id': 565, 'stage_time_ms': 158700,
    })
    check('tt submit (cat 1) ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900014, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 645, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 158700, 'source_route': 'mirror',
    })
    check('stage-detail offline event (cat 1) ok',
          (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun as _SR6b
        _tt2 = db.session.query(_SR6b).filter_by(challenge_id=900013).first()
        _ev1 = db.session.query(_SR6b).filter_by(challenge_id=900014).first()
    check('stage-detail: ct=-1 + PostTime category 2 labels timetrial',
          _tt2 is not None and _tt2.source_type == 'timetrial', f'row={_tt2}')
    check('stage-detail: ct=-1 + PostTime category 1 labels event',
          _ev1 is not None and _ev1.source_type == 'event', f'row={_ev1}')

    # X-LO-Game-Mode (LO 0.7.47+): the DLL's header, stamped onto the snapshot
    # half by the /lo/ feed, names the mode directly and wins over the
    # ct/PostTime heuristics — including where they would now file unlabeled.
    # Non-canonical values are stored as-is (surfaced, never guessed). DNF
    # shapes keep the probes out of best_times.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900020, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 647, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 164000, 'source_route': 'mirror',
        'game_mode': 'time_trial',
    })
    check('stage-detail game_mode time_trial ok',
          (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900021, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 648, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 165000, 'source_route': 'mirror',
        'game_mode': 'event',
    })
    check('stage-detail game_mode event ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900022, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 1, 'track_model_id': 649, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 166000, 'source_route': 'mirror',
        'game_mode': 'challenge',
    })
    check('stage-detail game_mode challenge ok',
          (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900023, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 650, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 167000, 'source_route': 'mirror',
        'game_mode': 'other_1',
    })
    check('stage-detail game_mode other_1 ok', (r.get_json() or {}).get('ok') is True)
    # A late PostTime copy: the snapshot flush filed the run unlabeled first;
    # the PostTime that lands afterwards upgrades the row from its category.
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'challenge_id': 900024, 'event_index': 0, 'stage_index': 0,
        'challenge_type': -1, 'track_model_id': 646, 'vehicle_id': 565,
        'player_finished': False, 'race_status': 5,
        'stage_time_ms': 163000, 'source_route': 'mirror',
    })
    check('stage-detail late-PostTime probe ok',
          (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 97, 'track_model_id': 646, 'conditions_id': 26,
        'category': 2, 'vehicle_id': 565, 'stage_time_ms': 163000,
    })
    check('tt submit (late cat 2) ok', (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import StageRun as _SR8
        _gm = {c: db.session.query(_SR8).filter_by(challenge_id=c).first()
               for c in (900020, 900021, 900022, 900023, 900024)}
    check('stage-detail: game_mode time_trial labels timetrial (beats fallback)',
          _gm[900020] is not None and _gm[900020].source_type == 'timetrial',
          f'row={_gm[900020]}')
    check('stage-detail: game_mode event labels event',
          _gm[900021] is not None and _gm[900021].source_type == 'event',
          f'row={_gm[900021]}')
    check('stage-detail: game_mode challenge labels official',
          _gm[900022] is not None and _gm[900022].source_type == 'official',
          f'row={_gm[900022]}')
    check('stage-detail: non-canonical game_mode stored as-is (not guessed)',
          _gm[900023] is not None and _gm[900023].source_type == 'other_1',
          f'row={_gm[900023]}')
    check('stage-detail: late PostTime copy upgrades unlabeled row to timetrial',
          _gm[900024] is not None and _gm[900024].source_type == 'timetrial',
          f'row={_gm[900024]}')
    # Wipe the probe rows so later global StageRun count pins stay intact.
    with app.app_context():
        from app.models import StageRun as _SR7, TimeTrialEntry as _BT7
        db.session.query(_SR7).filter(
            _SR7.challenge_id.in_((900009, 900012, 900013, 900014,
                                   900020, 900021, 900022, 900023, 900024))
        ).delete(synchronize_session=False)
        db.session.query(_BT7).filter(
            _BT7.username == 'smokedriver', _BT7.vehicle_id == 565,
            _BT7.track.in_(('644', '645', '646'))).delete(synchronize_session=False)
        db.session.commit()

    # A clean stage-detail finish files the driver's personal best for car +
    # track + conditions (the PostTime usually lands first with the ghost at the
    # same ms; here it arrives alone, so no ghost — the splits ride along).
    with app.app_context():
        from app.models import TimeTrialEntry as _Best3
        _b = db.session.query(_Best3).filter_by(
            username='smokedriver', vehicle_id=565, track='636',
            conditions='26').first()
        _b_ms = _b.stage_time_ms if _b else None
        _b_splits = json.loads(_b.splits_json) if _b and _b.splits_json else None
        _b_gh = _b.ghost_data_b64 if _b else 'ABSENT'
    check('stage-detail: clean finish files a best_times row (no ghost, splits kept)',
          _b_ms == 155990 and _b_splits == [41.871, 41.021, 39.225, 33.877]
          and _b_gh is None,
          f'ms={_b_ms} splits={_b_splits} gh={_b_gh}')

    # Physics model on the merged record (LO channel): the dispatcher stamps it
    # from the /lo/ path prefix, so a clean finish files the best under the
    # run's model — a record without the field defaults to 'orig'. A dedicated
    # user keeps every global count pin intact.
    with app.app_context():
        from app.auth import issue_game_token
        u4 = create_user('phydriver', 'phy@example.com', 'password123',
                         email_verified=True)
        tok4 = issue_game_token(u4).token
        db.session.commit()
    headers4 = {'Authorization': f'Bearer {tok4}'}
    r = client.post('/api/game/stage-detail', headers=headers4, json={
        'challenge_id': 900010, 'event_index': 0, 'stage_index': 4,
        'challenge_type': 2, 'track_id': 637, 'track_model_id': 637,
        'location_id': 4, 'stage_conditions_id': 26,
        'vehicle_class_id': 97, 'vehicle_id': 567, 'event_id': 'evt-smoke',
        'player_finished': True, 'race_position': 1,
        'stage_time_ms': 148000, 'distance_driven': 47000,
        'tyre_compound_id': 2, 'physics': 'rev',
    })
    check('stage-detail physics run ok', (r.get_json() or {}).get('ok') is True)
    r = client.post('/api/game/stage-detail', headers=headers4, json={
        'challenge_id': 900011, 'event_index': 0, 'stage_index': 4,
        'challenge_type': 2, 'track_id': 638, 'track_model_id': 638,
        'location_id': 4, 'stage_conditions_id': 26,
        'vehicle_class_id': 97, 'vehicle_id': 568, 'event_id': 'evt-smoke',
        'player_finished': True, 'race_position': 1,
        'stage_time_ms': 150000, 'distance_driven': 47200,
        'tyre_compound_id': 2,
    })
    check('stage-detail vanilla run (no physics) ok',
          (r.get_json() or {}).get('ok') is True)
    with app.app_context():
        from app.models import TimeTrialEntry as _Best4
        _brev = db.session.query(_Best4).filter_by(
            username='phydriver', vehicle_id=567, track='637',
            conditions='26').first()
        _borg = db.session.query(_Best4).filter_by(
            username='phydriver', vehicle_id=568, track='638',
            conditions='26').first()
    check('stage-detail: physics model filed on the best row (rev)',
          _brev is not None and _brev.physics == 'rev'
          and _brev.stage_time_ms == 148000, f'row={_brev}')
    check('stage-detail: no physics field defaults to orig',
          _borg is not None and _borg.physics == 'orig'
          and _borg.stage_time_ms == 150000, f'row={_borg}')

    # ── stage-detail: official runs carry the end-of-stage damage snapshot ──
    # The StageComplete RPC half carries CompDamage (club + official; TTs send
    # no StageComplete at all). A dedicated user keeps every global count pin
    # intact. Two stages of one challenge: stage 1's start state is stage 0's
    # snapshot, with the per-tyre state zeroed (a new compound was fitted at
    # service). Tracks 620/621 are fixture-only.
    with app.app_context():
        from app.auth import issue_game_token
        u3 = create_user('dmgpilot', 'dmg@example.com', 'password123',
                         email_verified=True)
        tok3 = issue_game_token(u3).token
        db.session.commit()
    headers3 = {'Authorization': f'Bearer {tok3}'}
    _dmg_a = {'bodywork': 1200, 'brakes': 800, 'clutch': 0.4, 'dampers': 300,
              'diff_wear': 500, 'diff_impact': 90, 'engine': 0.1, 'exhaust': 0.2,
              'gearbox': 700, 'lights': 0.0, 'radiator': 0.3, 'springs': 250,
              'turbo': 400, 'wheels_wear': 1048576, 'wheels_impact': 65536,
              'quick_repairs': 0}
    _dmg_b = dict(_dmg_a, bodywork=2400, wheels_wear=2097152, wheels_impact=131072)
    # Vehicle 566 (not 565): the car page pins exact terminal counts for 565.
    r = client.post('/api/game/stage-detail', headers=headers3, json={
        'challenge_id': 920001, 'event_index': 0, 'stage_index': 0,
        'challenge_type': 1, 'track_id': 620, 'track_model_id': 620,
        'location_id': 7, 'vehicle_class_id': 78, 'vehicle_id': 566,
        'player_finished': True, 'stage_time_ms': 132450,
        'distance_driven': 30120, 'tyre_compound_id': 2,
        'comp_damage': _dmg_a,
    })
    check('stage-detail official run with damage ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-detail', headers=headers3, json={
        'challenge_id': 920001, 'event_index': 0, 'stage_index': 1,
        'challenge_type': 1, 'track_id': 621, 'track_model_id': 621,
        'location_id': 7, 'vehicle_class_id': 78, 'vehicle_id': 566,
        'player_finished': True, 'stage_time_ms': 140120,
        'distance_driven': 33480, 'tyre_compound_id': 6,
        'comp_damage': _dmg_b,
        # Detected by the client's telemetry (an 8s car reset) — official/TT
        # rows get no penalty decomposition anywhere else.
        'penalties_ms': 8000,
    })
    check('stage-detail official run 2 ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    with app.app_context():
        from app.models import StageRun
        _da = db.session.query(StageRun).filter_by(
            username='dmgpilot', challenge_id=920001, stage_index=0).first()
        _db = db.session.query(StageRun).filter_by(
            username='dmgpilot', challenge_id=920001, stage_index=1).first()
    check('stage-detail: official rows store the damage snapshot (source official)',
          _da is not None and _db is not None
          and _da.source_type == 'official' and _db.source_type == 'official'
          and json.loads(_da.comp_damage_json) == _dmg_a
          and json.loads(_db.comp_damage_json) == _dmg_b
          and _da.penalties_ms is None and _db.penalties_ms == 8000,
          f'a={_da} b={_db}')

    # A later snapshot-only record for the same slot (no damage field) must not
    # wipe the damage an earlier RPC half already stored.
    r = client.post('/api/game/stage-detail', headers=headers3, json={
        'challenge_id': 920002, 'event_index': 0, 'stage_index': 5,
        'vehicle_id': 566, 'stage_time_ms': 150000, 'distance_driven': 40000,
        'comp_damage': _dmg_a, 'penalties_ms': 4000,
    })
    check('stage-detail rpc-only half with damage ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-detail', headers=headers3, json={
        'challenge_id': 920002, 'event_index': 0, 'stage_index': 5,
        'challenge_type': 1, 'track_id': 622, 'track_model_id': 622,
        'location_id': 7, 'vehicle_class_id': 78, 'vehicle_id': 566,
        'player_finished': True, 'stage_time_ms': 150000,
        'distance_driven': 40000, 'tyre_compound_id': 2,
    })
    check('stage-detail snapshot-after-half ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        from app.models import StageRun
        _dh = db.session.query(StageRun).filter_by(
            username='dmgpilot', challenge_id=920002, stage_index=5).first()
    check('stage-detail: snapshot-after-half keeps the stored damage + penalty',
          _dh is not None and _dh.track_id == 622
          and json.loads(_dh.comp_damage_json) == _dmg_a
          and _dh.penalties_ms == 4000, f'row={_dh}')

    # Leaderboard: the producing run's snapshot rides on its row — stage 0 has
    # no start state; stage 1 carries stage 0's snapshot with fresh per-tyre
    # fields (compound changed at service).
    lb0 = client.get('/leaderboard?stage=620&car=566').get_data(as_text=True)
    # The attribute content is HTML-escaped JSON (quotes as &#34;/&quot;), so
    # unescape before parsing.
    _td0 = re.search(r'data-td="([^"]*)"', lb0)
    check('leaderboard: official stage-0 row carries the damage payload',
          _td0 is not None
          and json.loads(_html.unescape(_td0.group(1)))
          == [{'s': 0, 'd': _dmg_a, 'd0': None}],
          f'td={_td0.group(1) if _td0 else None}')
    lb1 = client.get('/leaderboard?stage=621&car=566').get_data(as_text=True)
    _td1 = re.search(r'data-td="([^"]*)"', lb1)
    check('leaderboard: official stage-1 row carries start state with fresh tyres',
          _td1 is not None
          and json.loads(_html.unescape(_td1.group(1)))
          == [{'s': 0, 'd': _dmg_b,
               'd0': {**_dmg_a, 'wheels_wear': 0, 'wheels_impact': 0}}],
          f'td={_td1.group(1) if _td1 else None}')

    # Penalty column: official/TT rows show the penalty the client's telemetry
    # detected on the producing run (stage 1 took an 8s car reset); a clean
    # stage stays empty.
    check('leaderboard: official row shows the detected penalty, clean row stays empty',
          '<td class="is-num dr3-al-right">+8s</td>' in lb1
          and '<td class="is-num dr3-al-right"><span class="ink">—</span></td>' in lb0,
          '')

    # Damage popup timestamp: each board row carries how long ago its best was
    # set (TimeTrialEntry.submitted_at; refreshed by every new best). Backdate
    # the producing rows a fixed 3h so the rendered text is deterministic.
    with app.app_context():
        from datetime import timedelta
        from app.models import TimeTrialEntry as _BestAt
        _at_rows = db.session.query(_BestAt).filter(
            _BestAt.track == '620', _BestAt.vehicle_id == 566).all()
        for _e in _at_rows:
            _e.submitted_at = utcnow() - timedelta(hours=3)
        db.session.commit()
    lb_at = client.get('/leaderboard?stage=620&car=566').get_data(as_text=True)
    check('leaderboard: tyre cell carries the time-set timestamp for the popup',
          bool(_at_rows) and 'data-at="3h ago"' in lb_at,
          f'rows={len(_at_rows)}')

    # Account page: favorite pickers + profile stat visibility checkboxes.
    r = client.get('/account')
    acc_html = r.get_data(as_text=True)
    check('account page has favorite car/location selects',
          '<select name="favorite_car_id"' in acc_html
          and '<select name="favorite_location_id"' in acc_html,
          f'status={r.status_code}')
    check('favorite car select is grouped by class (optgroup)',
          '<optgroup label="H1 FWD">' in acc_html
          and '<optgroup label="Rally GT">' in acc_html
          and '<optgroup label="RX Supercars">' in acc_html,
          f'status={r.status_code}')
    check('favorite location select is grouped Rally / RX (optgroup)',
          '<optgroup label="Rally">' in acc_html
          and '<optgroup label="RX">' in acc_html,
          f'status={r.status_code}')
    check('account page has a View Profile button next to Save profile',
          '<div class="dr3-form__actions dr3-account-actions">' in acc_html
          and '>Save profile</button>' in acc_html
          and 'name="view_profile" value="1"' in acc_html,
          f'status={r.status_code}')
    check('account page has the four stat visibility checkboxes',
          all(f'name="{n}"' in acc_html for n in (
              'show_device_name', 'show_days_played',
              'show_seconds_played', 'show_sessions')))

    r = client.post('/account', data={
        'action': 'profile', 'display_name': 'Smoke Driver',
        'country': 'Sweden', 'bio': '',
        'favorite_car_id': '565', 'favorite_location_id': '4',
        'show_device_name': 'on',   # others omitted -> hidden
    }, follow_redirects=False)
    check('account profile save with favorites redirects',
          r.status_code == 302, f'status={r.status_code}')

    r = client.post('/account', data={
        'action': 'profile', 'display_name': 'Smoke Driver',
        'country': 'Sweden', 'bio': '',
        'favorite_car_id': '565', 'favorite_location_id': '4',
        'show_device_name': 'on',
        'view_profile': '1',
    }, follow_redirects=False)
    check('account View Profile saves and redirects to the profile page',
          r.status_code == 302 and '/profile/smokedriver' in (r.headers.get('Location') or ''),
          f'status={r.status_code} loc={r.headers.get("Location")}')

    r = client.get('/profile/smokedriver')
    prof_html = r.get_data(as_text=True)
    check('profile shows driving stats panel',
          'Driving' in prof_html and 'Stages driven' in prof_html
          and '(40% completed)' in prof_html and 'Porsche 911 RGT Rally Spec' in prof_html
          and 'Monte Carlo' in prof_html,
          f'status={r.status_code}')
    check('profile shows device (visible) but hides play stats (unchecked)',
          'Simucube 2 Pro' in prof_html and 'Days played' not in prof_html
          and 'Sessions' not in prof_html,
          f'status={r.status_code}')
    check('profile: two-column table — favorites are left/right cells of one row',
          '<th class="dr3-statkey" scope="row">Favorite car</th>' in prof_html
          and '<th class="dr3-statkey" scope="row">Favorite location</th>' in prof_html,
          f'status={r.status_code}')
    check('profile: stages driven cell merges count + percent completed',
          'Stages driven' in prof_html and '(40% completed)' in prof_html,
          f'status={r.status_code}')
    check('profile: unique favorite car name renders without class parens',
          '>Porsche 911 RGT Rally Spec</td>' in prof_html, '')
    check('profile: most driven cars/locations top lists present (left/right columns)',
          'Most driven cars' in prof_html and 'Most driven locations' in prof_html
          and '<div class="dr3-topline">' in prof_html,
          f'status={r.status_code}')
    check('profile: Records card lists fastest stages (in-class + overall)',
          'Records' in prof_html and 'Fastest in class' in prof_html
          and 'Fastest overall' in prof_html, '')

    # Records totals row: a table that lists records carries a tfoot total
    # equal to its listed stage rows; a table with no records emits no tfoot.
    def _rec_total(tid):
        i = prof_html.find(f'<tbody id="{tid}">')
        if i == -1:
            return None
        j = prof_html.index('</tbody>', i)
        body = prof_html[i:j]
        seg = prof_html[j:prof_html.index('</table>', j)]
        stages = body.count('class="vf-stage"')
        m = re.search(r'class="vf-total".*?is-num">(\d+)<', seg, re.S)
        return (stages, int(m.group(1)) if m else None)

    _ic = _rec_total('rec-class-body')
    _ov = _rec_total('rec-overall-body')
    check('profile: Records totals row matches the listed stage count per table',
          _ic is not None and _ov is not None
          and ((_ic[0] == 0 and _ic[1] is None) or _ic[0] == _ic[1])
          and ((_ov[0] == 0 and _ov[1] is None) or _ov[0] == _ov[1]),
          f'in_class={_ic} overall={_ov}')

    # Play counters render as chips on one row after the table.
    r = client.post('/account', data={
        'action': 'profile', 'display_name': 'Smoke Driver',
        'country': 'Sweden', 'bio': '',
        'favorite_car_id': '565', 'favorite_location_id': '4',
        'show_device_name': 'on', 'show_days_played': 'on',
        'show_seconds_played': 'on', 'show_sessions': 'on',
    }, follow_redirects=False)
    check('account profile save with play counters visible redirects',
          r.status_code == 302, f'status={r.status_code}')
    prof_chips = client.get('/profile/smokedriver').get_data(as_text=True)
    check('profile: play counters are chips in one row after the table',
          '<div class="dr3-chips">' in prof_chips
          and '>Days played: 12</span>' in prof_chips
          and '>Time played: 12h 0m</span>' in prof_chips
          and '>Sessions: 7</span>' in prof_chips
          and '</table>' in prof_chips
          and prof_chips.index('</table>') < prof_chips.index('Days played: 12'),
          f'status={r.status_code}')

    # home recent-times rows carry the driver's flag url (backlog #40)
    r = client.get('/api/home/recent-times?offset=0&limit=25')
    j = r.get_json() or {}
    rows = j.get('rows') or []
    check('home recent-times row carries driver flag url',
          any((row.get('driver_flag') or '').endswith('sweden-flag.png') for row in rows),
          str(rows)[:200])

    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    check('my-progress has event', any(x['event_id'] == eid for x in j.get('events', [])),
          str(j)[:200])

    # 7a. DNF marker semantics (backlog #32): a pre-persisted time-limit row
    # picks up its vehicle from the stage-begin capture, and the DNF close-out
    # marker flags the entry without changing its time or burning an attempt.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        st = {'name': 'Smoke DNF Stage', 'track_id': 10, 'distance_km': 10.0,
              'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
              'service_area': 'Medium'}
        db.session.add(Event(
            id='smoke-dnf-event', schema_version=2, name='Smoke DNF Event',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([st, st]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid2 = 'smoke-dnf-event'
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid2, 'stage_index': 1, 'event_index': 0,
        'livery_id': 7, 'tuning_setup_b64': 'ZG5mbWFyaw==', 'tyre_compound': 9,
        'tyres_remaining': 1, 'nationality_id': 31, 'vehicle_id': 469,
    })
    check('dnf: stage-begin ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # pre-persist (leaderboard-view shape): time only, no vehicle of its own
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid2, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 900000,
    })
    check('dnf: pre-persist ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid2}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    st1 = (e0.get('stages') or [None, {}])[1]
    check('dnf: pre-persist row carries vehicle from stage-begin',
          e0.get('vehicle_id') == 469 and st1.get('vehicle_id') == 469, str(e0)[:300])

    # DNF close-out marker: flags the entry, keeps the limit time, no attempt
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid2, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 0, 'race_status': 4, 'mark_dnf': True,
    })
    check('dnf: marker ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid2}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    st1 = (e0.get('stages') or [None, {}])[1]
    check('dnf: marker flags race_status=4', st1.get('race_status') == 4, str(st1)[:200])
    # The close-out moment must be stored — the home page's "days without a
    # terminal damage" card only counts entries that carry a submitted_at.
    check('dnf: marker stamps submitted_at (terminal-damage card source)',
          bool(st1.get('submitted_at')), str(st1)[:200])
    check('dnf: marker keeps the pre-persisted limit time',
          e0.get('total_time_ms') == 900000, str(e0.get('total_time_ms')))

    # The capped in-game board needs the web's per-stage bogeys to score an
    # unfinished (or DNF close-out) stage like the web does — the REST
    # response carries them, one value per flat stage ordinal.
    r = client.get(f'/api/game/leaderboard/{eid2}', headers=headers)
    j = r.get_json() or {}
    bogeys = j.get('bogeys')
    check('dnf: leaderboard carries per-stage bogeys (in-game capped-board scoring)',
          isinstance(bogeys, list) and len(bogeys) == 2
          and all(isinstance(b, int) and b in (900000, 1800000) for b in bogeys),
          str(bogeys))
    # The /lo/all/ merged board asks the club endpoint with physics=all — it
    # must be accepted as "no scope" instead of a 422.
    r = client.get(f'/api/game/leaderboard/{eid2}?physics=all', headers=headers)
    check('dnf: leaderboard accepts physics=all (merged /lo/all/ board)',
          r.status_code == 200 and (r.get_json() or {}).get('ok') is True,
          f'{r.status_code} {str(r.get_json())[:200]}')

    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    ev2 = next((x for x in j.get('events', []) if x['event_id'] == eid2), {})
    check('dnf: marker burns no attempt', ev2.get('attempts_used') == 0, str(ev2)[:200])

    # scoring: the flagged stage doesn't count as done -> DNF for that rally
    with app.app_context():
        from app import scoring
        from app.events import entries_for_event, get_event
        ev = get_event(eid2)
        rows = scoring.rally_standings(entries_for_event(eid2), {
            'offset': 0, 'count': 2, 'location': ev['location'], 'stages': ev['stages']})
        row = next(rw for rw in rows if rw['username'] == 'smokedriver')
        # Both stages are unfinished: stage 1 is the flagged DNF (it still
        # carries the limit time but race_status=4), stage 0 was never started.
        check('dnf: rally_standings counts the DNF stage as unfinished',
              row['dnf_stages'] == 2, str(row)[:200])

    # 7a-b. Mid-leg abandon (backlog #32, 2026-10-28): wreck on stage 0 -> the
    # pre-persist stores the limit there; the close-out lands on the NEXT
    # stage (rs=5) carrying dnf_stage_index=0, so BOTH entries end up flagged.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        db.session.add(Event(
            id='smoke-dnf-midleg', schema_version=2, name='Smoke DNF MidLeg',
            type='daily', location='Lydden Hill', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([st, st]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Gravel 1',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid3 = 'smoke-dnf-midleg'
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid3, 'stage_index': 0, 'event_index': 0,
        'livery_id': 7, 'tuning_setup_b64': 'ZG5mbWFyaw==', 'tyre_compound': 9,
        'tyres_remaining': 1, 'nationality_id': 31, 'vehicle_id': 469,
    })
    check('midleg: stage-begin ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid3, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 900000,
    })
    check('midleg: pre-persist ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid3, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 0, 'race_status': 5, 'mark_dnf': True,
        'dnf_stage_index': 0,
    })
    check('midleg: marker ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid3}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    st0 = (e0.get('stages') or [None, None])[0] or {}
    st1 = (e0.get('stages') or [None, None])[1] or {}
    check('midleg: wrecked stage flagged DNF', st0.get('race_status') == 5, str(st0)[:200])
    check('midleg: wrecked stage keeps the pre-persisted limit time',
          st0.get('time_ms') == 900000, str(st0)[:200])
    check('midleg: closed-out stage flagged DNF', st1.get('race_status') == 5, str(st1)[:200])
    check('midleg: total keeps the limit value only once',
          e0.get('total_time_ms') == 900000, str(e0.get('total_time_ms')))
    # The wrecked stage was actually driven (its pre-persist moment survives);
    # the closed-out fill-in stage was never on stage and gets no submitted_at,
    # so it stays out of recent times.
    check('midleg: wrecked stage keeps its pre-persist timestamp',
          bool(st0.get('submitted_at')), str(st0)[:200])
    check('midleg: closed-out fill-in stage gets no submitted_at (recent-times filter)',
          not st1.get('submitted_at'), str(st1)[:200])

    with app.app_context():
        from app import scoring
        from app.events import entries_for_event, get_event
        ev3 = get_event(eid3)
        rows = scoring.rally_standings(entries_for_event(eid3), {
            'offset': 0, 'count': 2, 'location': ev3['location'], 'stages': ev3['stages']})
        row = next(rw for rw in rows if rw['username'] == 'smokedriver')
        check('midleg: both stages count as unfinished', row['dnf_stages'] == 2, str(row)[:200])

    # 7c. Service-area auto-advance (backlog #32, step 3): the marker carries
    # dnf_stages — every skipped stage from the wreck up to the next service
    # area with its max time. The web flags each one and fills in the limit
    # where no pre-persisted value exists, so my-progress's count-based resume
    # lands right after the last flagged stage. Monte Carlo limits: 450/451 =
    # 900s, 454 = 1800s; service area sits after stage 1.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        s0 = {'name': 'Skip S0', 'track_id': 450, 'distance_km': 5.17,
              'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
              'service_area': 'None'}
        s1 = {'name': 'Skip S1', 'track_id': 451, 'distance_km': 5.13,
              'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
              'service_area': 'Medium'}
        s2 = {'name': 'Skip S2', 'track_id': 454, 'distance_km': 11.27,
              'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
              'service_area': 'None'}
        db.session.add(Event(
            id='smoke-dnf-skip', schema_version=2, name='Smoke DNF Skip',
            type='daily', location='Monte Carlo', car_class='Gravel 1',
            surface='Asphalt', conditions='Dry',
            stages_json=json.dumps([s0, s1, s2]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Monte Carlo', 'car_class': 'Gravel 1',
                'surface': 'Asphalt', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [s0, s1, s2],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid4 = 'smoke-dnf-skip'
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': eid4, 'stage_index': 0, 'event_index': 0,
        'livery_id': 7, 'tuning_setup_b64': 'ZG5mbWFyaw==', 'tyre_compound': 9,
        'tyres_remaining': 1, 'nationality_id': 31, 'vehicle_id': 469,
    })
    check('skip: stage-begin ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # post-wreck pre-persist of the wrecked stage (stage 0) at its limit
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid4, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 900000,
    })
    check('skip: pre-persist ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # close-out on the next stage (rs=5) with the dispatcher's skip plan
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid4, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 0, 'race_status': 5, 'mark_dnf': True,
        'dnf_stage_index': 0,
        'dnf_stages': [
            {'stage_index': 0, 'time_ms': 900000},
            {'stage_index': 1, 'time_ms': 900000},
        ],
    })
    check('skip: marker ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid4}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    sts = e0.get('stages') or []
    st0 = sts[0] if len(sts) > 0 else {}
    st1 = sts[1] if len(sts) > 1 else {}
    st2 = sts[2] if len(sts) > 2 else {}
    check('skip: wrecked stage flagged DNF', st0.get('race_status') == 5, str(st0)[:200])
    check('skip: wrecked stage keeps the pre-persisted limit time',
          st0.get('time_ms') == 900000, str(st0)[:200])
    check('skip: closed-out stage flagged DNF', st1.get('race_status') == 5, str(st1)[:200])
    check('skip: closed-out stage filled with its limit (no pre-persist)',
          st1.get('time_ms') == 900000, str(st1)[:200])
    check('skip: resume stage left untouched',
          st2.get('time_ms', 0) == 0 and 'race_status' not in st2, str(st2)[:200])
    check('skip: total sums both limits once each',
          e0.get('total_time_ms') == 1800000, str(e0.get('total_time_ms')))
    # The plan's first entry (the wrecked stage) carries a submission moment —
    # the terminal-damage card source; skipped fill-ins get none and stay out
    # of recent times.
    check('skip: wrecked stage carries a submitted_at (driven)',
          bool(st0.get('submitted_at')), str(st0)[:200])
    check('skip: skipped fill-in stage gets no submitted_at (recent-times filter)',
          not st1.get('submitted_at'), str(st1)[:200])

    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    ev4 = next((x for x in j.get('events', []) if x['event_id'] == eid4), {})
    done = [s['stage_index'] for s in ev4.get('completed_stages', [])]
    check('skip: my-progress counts both flagged stages (resume at stage 2)',
          sorted(done) == [0, 1], str(ev4)[:300])

    with app.app_context():
        from app import scoring
        from app.events import entries_for_event, get_event
        ev4db = get_event(eid4)
        rows = scoring.rally_standings(entries_for_event(eid4), {
            'offset': 0, 'count': 3, 'location': ev4db['location'],
            'stages': ev4db['stages']})
        row = next(rw for rw in rows if rw['username'] == 'smokedriver')
        check('skip: all three stages count as unfinished (2 DNF + resume stage)',
              row['dnf_stages'] == 3, str(row)[:200])

    # 7d. Service-area retirement (2026-10-29 crash, dirtrally2.exe + 0x100840):
    # the player retires BEFORE any stage-begin capture, so no vehicle data
    # exists anywhere — the close-out marker itself carries the car the player
    # was driving (VehicleId/LiveryId/NationalityId from the StageComplete
    # payload) and the web must merge it into every flagged entry: leaderboards
    # show car/class/flag and the next-leg carry-over gets a real vehicle
    # instead of 0/0 (which crashed the game on Start).
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        db.session.add(Event(
            id='smoke-dnf-service', schema_version=2, name='Smoke DNF Service',
            type='daily', location='Monte Carlo', car_class='Gravel 1',
            surface='Asphalt', conditions='Dry',
            stages_json=json.dumps([st, st]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Monte Carlo', 'car_class': 'Gravel 1',
                'surface': 'Asphalt', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st],
            }]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid5 = 'smoke-dnf-service'
    # NO stage-begin — the retirement happens in the service park.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid5, 'username': 'smokedriver', 'stage_index': 0,
        'event_index': 0, 'time_ms': 900000,
    })
    check('service: pre-persist ok (no stage-begin)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid5, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 0, 'race_status': 5, 'mark_dnf': True,
        'dnf_stage_index': 0,
        'dnf_stages': [
            {'stage_index': 0, 'time_ms': 900000},
            {'stage_index': 1, 'time_ms': 900000},
        ],
        'vehicle_id': 469, 'livery_id': 7, 'nationality_id': 31,
    })
    check('service: marker ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid5}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    sts = e0.get('stages') or []
    st0 = sts[0] if len(sts) > 0 else {}
    st1 = sts[1] if len(sts) > 1 else {}
    check('service: both stages flagged DNF',
          st0.get('race_status') == 5 and st1.get('race_status') == 5,
          f'{st0} {st1}')
    check('service: marker vehicle merged into the pre-persisted entry',
          st0.get('vehicle_id') == 469 and st0.get('livery_id') == 7, str(st0)[:200])
    check('service: marker vehicle merged into the sparse close-out entry',
          st1.get('vehicle_id') == 469 and st1.get('livery_id') == 7, str(st1)[:200])
    check('service: nationality carried for the flag',
          st0.get('nationality_id') == 31 and st1.get('nationality_id') == 31,
          f'{st0} {st1}')
    check('service: result-level vehicle set (car/class/flag on the board)',
          e0.get('vehicle_id') == 469, str(e0)[:200])

    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    ev5 = next((x for x in j.get('events', []) if x['event_id'] == eid5), {})
    done = ev5.get('completed_stages', [])
    check('service: carry-over source carries the real vehicle, never 0',
          all(s.get('vehicle_id') == 469 and s.get('livery_id') == 7
              for s in done) and len(done) == 2, str(ev5)[:300])

    # 7e. Multi-location cross-leg skip plan (2026-11-08): the DNF marker's
    # dnf_stages can carry entries from LATER legs (each with its own
    # event_index) — the web must resolve every entry through the championship
    # layout so stages of later legs get flagged too.
    with app.app_context():
        from datetime import timedelta
        from app.models import Event, utcnow
        now = utcnow()
        leg0 = {'location': 'Poland', 'car_class': 'Gravel 1', 'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st]}
        leg1 = {'location': 'Finland', 'car_class': 'Gravel 1', 'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st]}
        db.session.add(Event(
            id='smoke-dnf-crossleg', schema_version=2, name='Smoke DNF CrossLeg',
            type='daily', location='Poland', car_class='Gravel 1',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([st, st]),
            settings_json=json.dumps({'mode': 'multi'}),
            legs_json=json.dumps([leg0, leg1]),
            start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False,
        ))
        db.session.commit()

    eid6 = 'smoke-dnf-crossleg'
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid6, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 900000,
    })
    check('crossleg: pre-persist ok', (r.get_json() or {}).get('ok') is True,
          str(r.get_json()))

    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': eid6, 'username': 'smokedriver', 'stage_index': 1,
        'event_index': 0, 'time_ms': 0, 'race_status': 5, 'mark_dnf': True,
        'dnf_stage_index': 1,
        'dnf_stages': [
            {'stage_index': 1, 'time_ms': 900000},
            {'stage_index': 0, 'time_ms': 900000, 'event_index': 1},
            {'stage_index': 1, 'time_ms': 900000, 'event_index': 1},
        ],
    })
    check('crossleg: marker ok', (r.get_json() or {}).get('ok') is True,
          str(r.get_json()))

    r = client.get(f'/api/game/leaderboard/{eid6}', headers=headers)
    j = r.get_json() or {}
    e0 = (j.get('entries') or [{}])[0]
    sts = e0.get('stages') or []
    st1 = sts[1] if len(sts) > 1 else {}
    st2 = sts[2] if len(sts) > 2 else {}
    st3 = sts[3] if len(sts) > 3 else {}
    check('crossleg: wrecked stage of the current leg flagged DNF',
          st1.get('race_status') == 5 and st1.get('time_ms') == 900000, str(st1)[:200])
    check('crossleg: LATER-leg entries resolved through the layout (flat 2+3)',
          st2.get('race_status') == 5 and st2.get('time_ms') == 900000
          and st3.get('race_status') == 5 and st3.get('time_ms') == 900000,
          f'{st2} {st3}')
    check('crossleg: total sums all three limits once each',
          e0.get('total_time_ms') == 2700000, str(e0.get('total_time_ms')))
    # Only the wrecked stage (the plan's first entry) carries a submission
    # moment; the later-leg fill-ins were never driven.
    check('crossleg: wrecked stage carries a submitted_at',
          bool(st1.get('submitted_at')), str(st1)[:200])
    check('crossleg: later-leg fill-ins get no submitted_at (recent-times filter)',
          not st2.get('submitted_at') and not st3.get('submitted_at'),
          f'{st2} {st3}')

    r = client.get('/api/game/my-progress', headers=headers)
    j = r.get_json() or {}
    ev6 = next((x for x in j.get('events', []) if x['event_id'] == eid6), {})
    done = [s['stage_index'] for s in ev6.get('completed_stages', [])]
    check('crossleg: my-progress counts all flagged stages (championship closed)',
          sorted(done) == [1, 2, 3], str(ev6)[:300])

    # clean up so later recent-times checks see only the original single row
    with app.app_context():
        from app.models import Event, Result
        for res in Result.query.filter(
                Result.event_id.in_([eid2, eid3, eid4, eid5, eid6])).all():
            db.session.delete(res)
        db.session.query(Event).filter(
            Event.id.in_([eid2, eid3, eid4, eid5, eid6])).delete()
        db.session.commit()

    # 7f. Terminal-damage split capture (v0.1.93): a wrecked stage leaves an
    # open telemetry buffer — claimed as a partial run whose per-segment times
    # resolve only the split points the car actually reached, plus one partial
    # segment to the wreck clock (no scaling: a DNF has no official total).
    from dr2server.telemetry import TelemetryListener as _TL

    def _pkt(clock, dist, track_len=1000.0):
        v = [0.0] * 66
        v[1] = float(clock)
        v[2] = float(dist)
        v[61] = float(track_len)
        return tuple(v)

    _tl = _TL()
    # Start-zone dwell, then a drive to 600 m of a 1000 m stage — the clock is
    # dist/100, so the split points at 250 m and 500 m are crossed at 2.5 s and
    # 5.0 s; the wreck never reaches the finish zone (990 m+).
    for _c, _d in ((0.0, 0.0), (0.05, 5.0), (1.0, 100.0), (2.5, 250.0),
                   (4.0, 400.0), (5.0, 500.0), (6.0, 600.0)):
        _tl._on_sample(1700000000.0 + _c, _pkt(_c, _d))
    _prun = _tl.take_open_run()
    check('telemetry: open buffer claimed as a partial run',
          _prun is not None and len(_prun.samples) == 7
          and _prun.total_time_s == 6.0 and _prun.track_length_m == 1000.0,
          f'run={_prun}')
    check('telemetry: open buffer claimed once', _tl.take_open_run() is None)
    segs = _prun.partial_segment_times(4) if _prun else None
    check('telemetry: partial splits = crossed points to the wreck',
          segs == [2.5, 2.5], str(segs))
    # Wreck before the first split point: one partial segment to the wreck clock.
    _tl2 = _TL()
    for _c, _d in ((0.0, 0.0), (1.0, 100.0), (2.0, 200.0)):
        _tl2._on_sample(1700000000.0 + _c, _pkt(_c, _d))
    _prun2 = _tl2.take_open_run()
    segs2 = _prun2.partial_segment_times(4) if _prun2 else None
    check('telemetry: wreck before first split point is one partial segment',
          segs2 == [2.0], str(segs2))

    # 7b. client-version endpoint (source of the client's update banner)
    ver_file = HERE.parent / 'dist' / 'VERSION.txt'
    had_ver = ver_file.is_file()
    saved_ver = ver_file.read_text(encoding='utf-8') if had_ver else None
    try:
        if had_ver:
            ver_file.unlink()
        r = client.get('/api/client-version')
        check('client-version 404 without VERSION.txt',
              r.status_code == 404, f'status={r.status_code}')
        ver_file.parent.mkdir(parents=True, exist_ok=True)
        ver_file.write_text('9.9.9\n', encoding='utf-8')
        r = client.get('/api/client-version')
        j = r.get_json() or {}
        check('client-version serves published version + download link',
              r.status_code == 200 and j.get('version') == '9.9.9'
              and str(j.get('download_url', '')).endswith('/download/DR3-windows.zip'),
              str(j))
        # The Linux build is only advertised while the tarball is actually
        # published next to VERSION.txt.
        linux_bin = ver_file.parent / 'DR3-linux-x86_64.tar.gz'
        had_linux = linux_bin.is_file()
        saved_linux = linux_bin.read_bytes() if had_linux else None
        try:
            if had_linux:
                linux_bin.unlink()
            j2 = client.get('/api/client-version').get_json() or {}
            check('client-version omits the Linux link while no build is published',
                  'download_url_linux' not in j2, str(j2))
            linux_bin.write_bytes(b'\x1f\x8b smoke-test dummy tarball')
            j3 = client.get('/api/client-version').get_json() or {}
            check('client-version advertises the Linux build when present',
                  str(j3.get('download_url_linux', ''))
                  .endswith('/download/DR3-linux-x86_64.tar.gz'), str(j3))
        finally:
            if had_linux:
                linux_bin.write_bytes(saved_linux)
            elif linux_bin.is_file():
                linux_bin.unlink()
    finally:
        if had_ver:
            ver_file.write_text(saved_ver, encoding='utf-8')
        elif ver_file.is_file():
            ver_file.unlink()

    # 7c. home recent-times endpoint (front page infinite-scroll source)
    r = client.get('/api/home/recent-times?offset=0&limit=25')
    j = r.get_json() or {}
    rows = j.get('rows') or []
    check('recent-times returns the posted stage time',
          r.status_code == 200 and len(rows) >= 1
          and any(x.get('driver') == 'Smoke Driver' for x in rows), str(j)[:300])
    check('recent-times short page signals end of list',
          (client.get('/api/home/recent-times?offset=1000&limit=25').get_json()
           or {}).get('rows') == [], '')

    # 7c-2. recent-times rows link driver/club/car to their pages; the car
    # stats page is a super-simple name+class panel for now.
    with app.app_context():
        from datetime import timedelta
        from app.models import Club, ClubMember, ClubStageState, Event, Result, StageRun
        u = db.session.query(User).filter_by(username='smokedriver').first()
        db.session.add(Club(id='smoke-link-club', name='Smoke Link Club',
                            created_by=u.id))
        db.session.add(ClubMember(club_id='smoke-link-club', user_id=u.id))
        st = {'name': 'Link Stage', 'track_id': 20, 'distance_km': 5.0,
              'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
              'service_area': 'Medium'}
        db.session.add(Event(
            id='smoke-link-event', schema_version=2, name='Smoke Link Event',
            type='daily', location='Lydden Hill', car_class='Rally GT',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([st]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Rally GT',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st],
            }]),
            start_time=utcnow() - timedelta(minutes=3),
            end_time=utcnow() + timedelta(hours=1),
            active=True, featured=False, club_id='smoke-link-club', system=False,
        ))
        db.session.add(Result(
            event_id='smoke-link-event', username='smokedriver', vehicle_id=565,
            total_time_ms=200000, stages_json=json.dumps([
                {'time_ms': 200000, 'spare_tyres': 2,
                 'submitted_at': (utcnow() - timedelta(minutes=1)).isoformat()}]),
        ))
        db.session.add(StageRun(
            username='smokedriver', event_id='smoke-link-event',
            flat_stage_index=0, time_ms=200000, player_finished=True,
            tyre_compound=2, input_method='wheel', camera_position='chase_close',
            conditions_id=5))
        # Damage snapshot for the same slot — feeds the tyre-click popup.
        _link_dmg = {'engine': 0.1, 'clutch': 0.2, 'wheels_wear': 42}
        db.session.add(ClubStageState(
            event_id='smoke-link-event', username='smokedriver',
            flat_stage_index=0, comp_damage_json=json.dumps(_link_dmg)))
        # Second event with two stages: the same compound with one fewer set
        # left (tyres_remaining 3 -> 2) — a spare of it fitted at service.
        # The stage-2 row must carry the stage-1 snapshot as its start state
        # with fresh per-tyre fields (wear + impact zeroed).
        st2 = {'name': 'Link Stage 2', 'track_id': 21, 'distance_km': 5.0,
               'conditions_id': 5, 'conditions': 'Dry', 'surface_deg': 'Medium',
               'service_area': 'Medium'}
        db.session.add(Event(
            id='smoke-link-event-2', schema_version=2, name='Smoke Link Event 2',
            type='daily', location='Lydden Hill', car_class='Rally GT',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([st, st2]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Rally GT',
                'surface': 'Gravel', 'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [st, st2],
            }]),
            start_time=utcnow() - timedelta(minutes=3),
            end_time=utcnow() + timedelta(hours=1),
            active=True, featured=False, club_id='smoke-link-club', system=False,
        ))
        db.session.add(Result(
            event_id='smoke-link-event-2', username='smokedriver', vehicle_id=565,
            total_time_ms=630000, stages_json=json.dumps([
                {'time_ms': 310000, 'spare_tyres': 2, 'tyre_compound': 6,
                 'tyres_remaining': 3,
                 'submitted_at': (utcnow() - timedelta(minutes=5)).isoformat()},
                {'time_ms': 320000, 'spare_tyres': 2, 'tyre_compound': 6,
                 'tyres_remaining': 2,
                 'submitted_at': (utcnow() - timedelta(minutes=4)).isoformat()}])))
        # No vehicle_id on the run rows: they exist only to feed the row's
        # tyre column — per-vehicle stats (terminal %, distance) must not see
        # them.
        for k, t in ((0, 310000), (1, 320000)):
            db.session.add(StageRun(
                username='smokedriver', event_id='smoke-link-event-2',
                flat_stage_index=k, time_ms=t,
                player_finished=True, tyre_compound=6))
        _link_dmg0 = {'engine': 0.3, 'wheels_wear': 0x44444444}
        _link_dmg1 = {'engine': 0.6, 'wheels_wear': 0x88888888}
        db.session.add(ClubStageState(
            event_id='smoke-link-event-2', username='smokedriver',
            flat_stage_index=0, comp_damage_json=json.dumps(_link_dmg0)))
        db.session.add(ClubStageState(
            event_id='smoke-link-event-2', username='smokedriver',
            flat_stage_index=1, comp_damage_json=json.dumps(_link_dmg1)))
        db.session.commit()

    r = client.get('/api/home/recent-times?offset=0&limit=100')
    rows = (r.get_json() or {}).get('rows') or []
    link = next((x for x in rows
                 if (x.get('event_url') or '').startswith('/club/smoke-link-club')), None)
    check('recent-times row links the club event board',
          link is not None
          and link['driver_url'] == '/profile/smokedriver'
          and link['event_url'].startswith('/club/smoke-link-club?event=')
          and link['vehicle_url'] == '/vehicles?vehicle=565'
          and link['car'] == 'Porsche 911 RGT Rally Spec', str(link or rows)[:300])
    check('recent-times row carries tuning fields (run detail + stage entry)',
          link is not None
          and link['tyres'] == [2] and link['spares'] == 2
          and link['input'] == 'wheel' and link['camera'] == 'chase_close'
          and link['vr'] is False and link['assists'] is False
          and link['conditions_label'] == 'Dusk / Overcast / Dry',
          str(link or rows)[:300])
    check('recent-times row carries tyre damage snapshot from stage states',
          link is not None
          and link['tyre_damage'] == [{'s': 0, 'd': _link_dmg, 'd0': None}],
          str(link or rows)[:300])
    from app.results_view import format_ms as _fmt_ms
    row2_0 = next((x for x in rows if x.get('time_text') == _fmt_ms(310000)), None)
    row2_1 = next((x for x in rows if x.get('time_text') == _fmt_ms(320000)), None)
    check('recent-times: first-stage row carries its snapshot + null start state',
          row2_0 is not None
          and row2_0['tyre_damage'] == [{'s': 0, 'd': _link_dmg0, 'd0': None}],
          str(row2_0)[:300])
    check('recent-times: start state after a same-compound set change keeps the previous snapshot with fresh per-tyre fields',
          row2_1 is not None
          and row2_1['tyre_damage'] == [{'s': 1, 'd': _link_dmg1,
                                         'd0': {**_link_dmg0, 'wheels_wear': 0,
                                                'wheels_impact': 0}}],
          str(row2_1)[:300])

    # 7c-2b. root DR2 recent-times endpoint (new contract): driver/vehicle/class
    # links + a per-row event link (club board or leaderboard). Structural
    # checks only — the row set depends on every earlier fixture.
    r = client.get('/api/home/recent-times?offset=0&limit=100')
    j = r.get_json() or {}
    rows = j.get('rows') or []
    check('root recent-times returns 200 with rows',
          r.status_code == 200 and len(rows) >= 1, str(j)[:300])
    _rt_keys = {'driver', 'driver_url', 'driver_flag', 'event_label', 'event_url',
                'car', 'vehicle_url', 'class_thumb_url', 'tyres', 'tyre_damage',
                'conditions_label', 'spares', 'input', 'vr', 'camera', 'assists',
                'time_text', 'at', 'at_text', 'tyres_text', 'input_text',
                'camera_text'}
    check('root recent-times rows carry the full DR2 key set',
          all(_rt_keys <= set(row) for row in rows), str(rows)[:300])
    _ats = [row.get('at') or '' for row in rows]

    def _rt_dt(v):
        from datetime import datetime as _dt
        try:
            return _dt.fromisoformat(v.replace(' ', 'T', 1))
        except ValueError:
            return _dt.min

    _dt_vals = [_rt_dt(a) for a in _ats]
    check('root recent-times sorted newest first',
          _dt_vals == sorted(_dt_vals, reverse=True), str(_ats)[:200])
    sm_row = next((x for x in rows if x.get('driver') == 'Smoke Driver'), None)
    check('root recent-times Smoke Driver row links profile + vehicle page',
          sm_row is not None
          and sm_row['driver_url'] == '/profile/smokedriver'
          and sm_row['vehicle_url'].startswith('/vehicles?vehicle=')
          and sm_row['time_text'] and sm_row['at_text'], str(sm_row)[:300])
    club_row = next((x for x in rows if x.get('event_label') == 'Smoke Link Club'), None)
    check('root recent-times club row links the club event board',
          club_row is not None
          and club_row['event_url'] == '/club/smoke-link-club?event=smoke-link-event&round=0&stage=0'
          and club_row['driver_url'] == '/profile/smokedriver', str(club_row)[:300])
    tt_row = next((x for x in rows if x.get('event_label') in ('Timetrial', 'Official')), None)
    check('root recent-times non-club row links a leaderboard board',
          tt_row is not None and tt_row['event_url'].startswith('/leaderboard?'),
          str(tt_row)[:300])

    # 7c-3. Vehicle page: /vehicles?vehicle=<id> preselects the vehicle, the old
    # /cars URLs redirect there. Fastest stages come from best_times (the site
    # leaderboard's source — clean finishes only, RX rows single-lap): fastest
    # per location — overall (any car) and in-class (same class only; car 565
    # is Rally GT while the faster car 385 on track 517 is H1 FWD) — plus
    # distance driven per driver (stage_runs).
    with app.app_context():
        from datetime import timedelta  # noqa: F401
        from app.models import StageRun, TimeTrialEntry
        create_user('cardriver', 'car-driver@example.com', 'car-pass-12345',
                    display_name='Car Driver', country='Denmark')
        db.session.add_all([
            # Wales: car 565 fastest on two distinct tracks (437, 438).
            StageRun(username='smokedriver', source_type='timetrial',
                     location_id=3, track_model_id=437, vehicle_id=565,
                     time_ms=120000, player_finished=True, distance_m=4800),
            StageRun(username='cardriver', source_type='timetrial',
                     location_id=3, track_model_id=438, vehicle_id=565,
                     time_ms=90000, player_finished=True, distance_m=5200),
            # Terminal-damage close-out: driven but not finished. With the 5
            # stage-detail rows above (2 finished, 3 DNF) this makes car 565's
            # terminal % = 4 of 9 runs.
            StageRun(username='cardriver', source_type='club', location_id=3,
                     track_model_id=437, vehicle_id=565, time_ms=0,
                     player_finished=False),
            # Sweden: car 385 beats car 565 on the one shared track (517) —
            # must not count toward 565's overall fastest stages.
            StageRun(username='smokedriver', source_type='timetrial',
                     location_id=14, track_model_id=517, vehicle_id=385,
                     time_ms=60000, player_finished=True, distance_m=3000),
            StageRun(username='smokedriver', source_type='timetrial',
                     location_id=14, track_model_id=517, vehicle_id=565,
                     time_ms=61000, player_finished=True, distance_m=3100),
            TimeTrialEntry(vclass='107', track='437', conditions='5', category=1,
                           username='smokedriver', stage_time_ms=120000, vehicle_id=565),
            TimeTrialEntry(vclass='107', track='438', conditions='5', category=1,
                           username='cardriver', stage_time_ms=90000, vehicle_id=565),
            TimeTrialEntry(vclass='101', track='517', conditions='5', category=1,
                           username='smokedriver', stage_time_ms=60000, vehicle_id=385),
            TimeTrialEntry(vclass='107', track='517', conditions='5', category=1,
                           username='smokedriver', stage_time_ms=61000, vehicle_id=565),
        ])
        db.session.commit()

    r = client.get('/vehicles?vehicle=565')
    html = r.get_data(as_text=True)
    check('car page preselects the ?vehicle= vehicle and shows name + class + tabs',
          r.status_code == 200 and 'Porsche 911 RGT Rally Spec' in html
          and 'Rally GT' in html and '<option value="565" selected' in html
          and 'id="vf-select"' in html
          and 'Leaderboards' in html and 'Tunes' in html and 'Liveries' in html,
          f'status={r.status_code}')
    check('car page header: cars.json specs + terminal % (4 DNF of 9 runs), DR2-staged art',
          '<div class="dr3-spec"><dt>Power</dt><dd>425 hp</dd></div>' in html
          and '<div class="dr3-spec"><dt>Weight</dt><dd>1,250 kg</dd></div>' in html
          and '<div class="dr3-spec"><dt>Engine</dt><dd>3,797 cc · 6 cyl</dd></div>' in html
          and '<div class="dr3-spec"><dt>Gearbox</dt><dd>6 Speed - Manual Sequential</dd></div>' in html
          and '<div class="dr3-spec"><dt>Terminal damage</dt><dd>44.4% (4 of 9)</dd></div>' in html
          and '<div class="dr3-spec"><dt>Car Class</dt><dd>Rally GT</dd></div>' in html
          and 'id="vf-img" src="/static/dr2/cars/lg_99r_00.png"' in html  # manifest art, no legacy image fields
          and '<dt>Year</dt>' not in html        # cars.json year 0 = unknown -> row omitted
          and 'id="vf-info"' not in html,        # empty info text -> paragraph omitted
          '')
    # (the DR2 templates emit a literal & in hrefs, not &amp;)
    check('car page shows both fastest-stage tables (in class + overall, expandable rows with leaderboard links)',
          'id="vf-class-body"' in html
          and 'id="vf-overall-body"' in html
          and 'Fastest in class' in html and 'Fastest overall' in html
          and 'class="vf-stage"' in html
          and '<a href="/leaderboard?stage=437&car=class-107">Sweet Lamb</a>' in html
          and '<a href="/leaderboard?stage=437">Sweet Lamb</a>' in html, '')
    # (exact totals are not asserted: earlier fixtures also drive car 565 —
    # cardriver's 5.2 km is exact because only our row uses that username)
    check('car page distance table: Smoke Driver first, Car Driver exactly 5.2 km',
          'Smoke Driver' in html and 'Car Driver' in html
          and '5.2 km' in html
          and html.find('Smoke Driver') < html.find('Car Driver'), '')
    r = client.get('/api/vehicles/data?vehicle=565')
    j = r.get_json() or {}
    fs_overall = j.get('fastest_overall') or []
    fs_class = j.get('fastest_class') or []
    dist = j.get('distance') or []
    wales_o = next((x for x in fs_overall if x.get('location') == 'Wales'), None)
    sweden_o = next((x for x in fs_overall if x.get('location') == 'Sweden'), None)
    wales_c = next((x for x in fs_class if x.get('location') == 'Wales'), None)
    sweden_c = next((x for x in fs_class if x.get('location') == 'Sweden'), None)
    card = next((x for x in dist if x.get('username') == 'cardriver'), None)
    check('cars data API: overall fastest stages — Wales 2 (name + track id), Sweden lost to a faster car',
          r.status_code == 200 and j.get('ok') is True
          and j.get('title') == 'Porsche 911 RGT Rally Spec'
          and j.get('class_label') == 'Rally GT'
          and j.get('class_id') == 107
          and wales_o is not None and wales_o.get('count') == 2
          and wales_o.get('stages') == [{'name': 'Geufron Forest', 'track_id': 438},
                                        {'name': 'Sweet Lamb', 'track_id': 437}]
          and sweden_o is None, str(j)[:300])
    check('cars data API: in-class fastest stages — Wales 2 + Sweden 1 (H1 FWD car excluded), name + track id',
          wales_c is not None and wales_c.get('count') == 2
          and wales_c.get('stages') == [{'name': 'Geufron Forest', 'track_id': 438},
                                        {'name': 'Sweet Lamb', 'track_id': 437}]
          and sweden_c is not None and sweden_c.get('count') == 1
          and sweden_c.get('stages') == [{'name': 'Ransbysäter', 'track_id': 517}], str(fs_class)[:300])
    check('cars data API: distance table — Smoke Driver first, Car Driver exactly 5.2 km',
          dist and dist[0].get('username') == 'smokedriver'
          and card is not None and card.get('km') == 5.2
          and card.get('driver_url') == '/profile/cardriver', str(dist)[:300])
    check('cars data API: specs + terminal stats (DNF share of the car\'s runs)',
          j.get('specs', {}).get('engine_placement') == 'rear'
          and j.get('specs', {}).get('drivetrain') == 'rear'
          and j.get('specs', {}).get('power') == 425
          and j.get('specs', {}).get('year') is None
          and j.get('terminal') == {'total': 9, 'dnf': 4}
          and j.get('stats') == [['Car Class', 'Rally GT'], ['Power', '425 hp'],
                                  ['Weight', '1,250 kg'],
                                  ['Engine', '3,797 cc · 6 cyl'],
                                  ['Aspiration', 'Natural'],
                                  ['Gearbox', '6 Speed - Manual Sequential'],
                                  ['Terminal damage', '44.4% (4 of 9)']], str(j)[:300])
    _img = {}
    for _vid in (469, 514, 567, 587, 566, 581, 502, 580):
        _img[_vid] = ((client.get(f'/api/vehicles/data?vehicle={_vid}')
                       .get_json() or {}).get('image_url') or '')
    # Matching fingerprint = the cars.json entry itself (brand/model/class):
    # image_url no longer carries one (the legacy image fields were removed —
    # vehicle art comes from the DR2 manifest). Duplicate model names across
    # classes must still resolve to their own class's entry.
    from app.cars_data import CARS as _CARS

    def _match(vid):
        e = _CARS.get(vid) or {}
        return (e.get('brand'), e.get('model'), e.get('class'))

    check('car matching: per-class optimal (near-names + duplicate names across classes)',
          _match(469) == ('Alpine', 'Renault A110 1600 S', 'H2 RWD')      # superset name
          and _match(514) == ('Renault', 'Clio R.S. S1600', 'RX Super 1600')  # catalog adds "Sport"
          and _match(587) == ('Ford', 'Fiesta Rallycross MK8', 'RX Supercars 2019')  # "Fiesta RX (Mk8)" fuzzy
          and _match(567) == ('Ford', 'Fiesta Rallycross MK8', 'RX Supercars')
          and _match(581) == ('Audi', 'S1 EKS RX Quattro', 'RX Supercars 2019')  # duplicate name -> own class
          and _match(566) == ('Audi', 'S1 EKS RX Quattro', 'RX Supercars')
          and _match(580) == ('Peugeot', '208 WRX', 'RX Supercars 2019')
          and _match(502) == ('Peugeot', '208 WRX', 'RX Supercars'),
          str({v: _match(v) for v in (469, 514, 567, 587, 566, 581, 502, 580)}))
    check('car page: image_url is the DR2-staged static art for every matched car',
          all(v.startswith('/static/dr2/cars/') for v in _img.values()), str(_img))
    r = client.get('/api/vehicles/data?vehicle=999999')
    check('cars data API 404 for unknown car id', r.status_code == 404,
          f'status={r.status_code}')
    r = client.get('/vehicles')
    html = r.get_data(as_text=True)
    check('/vehicles default: first catalog car selected (DS Automobiles DS 21)',
          r.status_code == 200 and 'DS Automobiles DS 21' in html
          and '<option value="572" selected' in html, f'status={r.status_code}')

    with app.app_context():
        from app.models import Club, ClubMember, Event, Result, StageRun, TimeTrialEntry
        db.session.query(Result).filter_by(event_id='smoke-link-event').delete()
        db.session.query(StageRun).filter_by(event_id='smoke-link-event').delete()
        db.session.query(StageRun).filter(
            StageRun.track_model_id.in_([437, 438, 517])
        ).delete(synchronize_session=False)
        db.session.query(TimeTrialEntry).filter(
            TimeTrialEntry.track.in_(['437', '438', '517'])
        ).delete(synchronize_session=False)
        cd = db.session.query(User).filter_by(username='cardriver').first()
        if cd is not None:
            db.session.delete(cd)
        db.session.query(Event).filter_by(id='smoke-link-event').delete()
        db.session.query(ClubMember).filter_by(club_id='smoke-link-club').delete()
        db.session.query(Club).filter_by(id='smoke-link-club').delete()
        db.session.commit()

    # 8. PostTime listen-in endpoint: the client files PostTime payloads that
    #    are also proxied to EGO; personal best per car + track + conditions —
    #    every distinct car keeps its own row (the vehicle class is stored
    #    alongside for future UI). Only a strictly faster time replaces the
    #    stored entry (its ghost + splits ride along); category is stored but no
    #    longer part of the key. Tier 2 item A routes the in-game TT board back
    #    to these rows (stable id from the reserved 14M band, one entry per
    #    driver — checked right after the per-car pins).
    from app.models import TimeTrialEntry as _TTE
    r = client.post('/api/game/time-trial-submit', json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'stage_time_ms': 183312,
    })
    check('tt submit requires auth', r.status_code == 401, f'status={r.status_code}')
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'stage_time_ms': 183312,
    })
    check('tt submit without car id rejected', r.status_code == 400, f'status={r.status_code}')
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 2897, 'stage_time_ms': 183312,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'Zg==', 'splits': [45.8, 45.7, 45.9, 45.9],
    })
    check('tt submit ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 2897, 'stage_time_ms': 190000,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'cw==',
    })
    check('tt submit slower ok (ignored)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 9999, 'stage_time_ms': 170000,
        'nationality_id': 31, 'using_wheel': True, 'using_assists': False,
        'ghost_data_b64': 'Zm==', 'splits': [42.5, 42.5, 42.5, 42.5],
    })
    check('tt submit faster ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    # a different car on the same track/conditions/category gets its OWN row
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 513, 'livery_id': 4001, 'stage_time_ms': 195000,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
    })
    check('tt submit other car ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    # v0.1.58: category is no longer part of the key — a club/official run
    # (category=1) on the same car + track + conditions merges into the SAME row
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 1, 'vehicle_id': 532, 'livery_id': 7777, 'stage_time_ms': 160000,
        'nationality_id': 31, 'using_wheel': True, 'using_assists': False,
        'ghost_data_b64': 'Y2x1Yg==',
    })
    check('tt submit other-category same car ok',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        _tt = db.session.query(_TTE).filter_by(
            vehicle_id=532, track='580', conditions='5',
            username='smokedriver').all()
        _ttr = _tt[0] if _tt else None
        _tt_ms = _ttr.stage_time_ms if _ttr else None
        _tt_gh = _ttr.ghost_data_b64 if _ttr else None
        _tt_liv = _ttr.livery_id if _ttr else None
        _tt_vc = _ttr.vclass if _ttr else None
        _tt_cat = _ttr.category if _ttr else None
        _tt_nat = _ttr.nationality_id if _ttr else None
        _tt_splits = json.loads(_ttr.splits_json) if _ttr and _ttr.splits_json else None
        _tt2 = db.session.query(_TTE).filter_by(
            vehicle_id=513, track='580', conditions='5',
            username='smokedriver').first()
        _tt2_ms = _tt2.stage_time_ms if _tt2 else None
    check('tt entry: one row per car+track+conditions (category merges, no dup)',
          len(_tt) == 1, f'n={len(_tt)}')
    check('tt entry: fastest best stored (160000) with its ghost/livery + vclass',
          _tt_ms == 160000 and _tt_gh == 'Y2x1Yg==' and _tt_liv == 7777
          and _tt_vc == '101' and _tt_cat == 1,
          f'ms={_tt_ms} gh={_tt_gh} liv={_tt_liv} vc={_tt_vc} cat={_tt_cat}')
    check('tt entry: faster run without telemetry splits NULLs the stored ones',
          _tt_splits is None, f'splits={_tt_splits}')
    check('tt per-car: second car keeps its own row (195000), first untouched',
          _tt2_ms == 195000, f'car513 ms={_tt2_ms}')
    check('tt entry: game nationality id stored from the PostTime',
          _tt_nat == 31, f'nat={_tt_nat}')
    # 8a-A. Tier 2 item A: the in-game TT board routes back to us — stable id
    # from the reserved 14M band (deterministic per 4-tuple) + best_times-backed
    # entries, one per driver+car (their fastest row for that car).
    r = client.get('/api/game/time-trial-leaderboard-id?vclass=101&track=580&conditions=5&category=1', headers=headers)
    _tt_lb_id1 = (r.get_json() or {}).get('leaderboard_id')
    check('tt leaderboard id in reserved 14M band',
          r.status_code == 200 and isinstance(_tt_lb_id1, int)
          and 14_000_000 <= _tt_lb_id1 < 14_090_000, str(r.get_json()))
    r = client.get('/api/game/time-trial-leaderboard-id?vclass=101&track=580&conditions=5&category=1', headers=headers)
    check('tt leaderboard id deterministic per 4-tuple',
          (r.get_json() or {}).get('leaderboard_id') == _tt_lb_id1, str(r.get_json()))
    r = client.get('/api/game/time-trial-leaderboard-id?vclass=101&track=580&conditions=5&category=2', headers=headers)
    check('tt leaderboard id differs for another category',
          (r.get_json() or {}).get('leaderboard_id') != _tt_lb_id1, str(r.get_json()))
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=10&conditions=5', headers=headers)
    check('tt leaderboard empty for a track with no bests',
          r.status_code == 200 and (r.get_json() or {}).get('entries') == [], str(r.get_json()))
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=580&conditions=5', headers=headers)
    _tt_lb_entries = (r.get_json() or {}).get('entries') or []
    check('tt leaderboard: one entry per driver+car, fastest row for that car',
          len(_tt_lb_entries) == 2
          and _tt_lb_entries[0]['rank'] == 1
          and _tt_lb_entries[0]['username'] == 'smokedriver'
          and _tt_lb_entries[0]['stage_time_ms'] == 160000
           and _tt_lb_entries[0]['vehicle_id'] == 532
           and _tt_lb_entries[0]['physics'] == 'orig'
          and _tt_lb_entries[1]['rank'] == 2
          and _tt_lb_entries[1]['username'] == 'smokedriver'
          and _tt_lb_entries[1]['stage_time_ms'] == 195000
           and _tt_lb_entries[1]['vehicle_id'] == 513, str(_tt_lb_entries))
    check('tt leaderboard: game nationality id served for the in-game flag',
          _tt_lb_entries[0].get('nationality_id') == 31, str(_tt_lb_entries))
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=580&conditions=5&physics=orig', headers=headers)
    check('tt leaderboard physics filter: orig board identical without the flag',
          ((r.get_json() or {}).get('entries') or []) == _tt_lb_entries, str(r.get_json()))
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=580&conditions=5&physics=bogus', headers=headers)
    check('tt leaderboard rejects unknown physics', r.status_code == 400, f'status={r.status_code}')

    # 8a. LO physics model in the best_times key (Tier 2 item B): one record
    # per physics model — a faster run in another mode files its own row and
    # never clobbers the stored orig best; unknown/missing models file under
    # 'orig' (vanilla clients send nothing).
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 6001, 'stage_time_ms': 150000,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'ZXBt', 'physics': 'epm',
    })
    check('tt submit epm physics ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    # Unknown model values fall back to 'orig' — slower here, so it must be
    # ignored outright (no third row).
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 6002, 'stage_time_ms': 175000,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'physics': 'bogus',
    })
    check('tt submit unknown physics ok (files under orig)',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        _tt_orig = db.session.query(_TTE).filter_by(
            vehicle_id=532, track='580', conditions='5', username='smokedriver',
            physics='orig').all()
        _tt_epm = db.session.query(_TTE).filter_by(
            vehicle_id=532, track='580', conditions='5', username='smokedriver',
            physics='epm').all()
    check('tt physics: orig best untouched by faster epm run (160000)',
          len(_tt_orig) == 1 and _tt_orig[0].stage_time_ms == 160000,
          f'orig={[t.stage_time_ms for t in _tt_orig]}')
    check('tt physics: faster epm run keeps its own row (150000 + ghost)',
          len(_tt_epm) == 1 and _tt_epm[0].stage_time_ms == 150000
          and _tt_epm[0].ghost_data_b64 == 'ZXBt',
          f'epm={[t.stage_time_ms for t in _tt_epm]}')
    check('tt physics: unknown model fell back to orig (no third row)',
          len(_tt_orig) + len(_tt_epm) == 2,
          f'orig={len(_tt_orig)} epm={len(_tt_epm)}')

    # 8a-D. Tier 2 item D: site-board physics column + ?physics= filter on
    # /leaderboard (times mode). The board keeps one row per driver+car+model,
    # so an unfiltered board shows every model's best; the Physics column
    # appears only when the displayed rows span more than one.
    _timeago_re = re.compile(r'\d+(?:mo|d|h|m) ago|just now')

    def _no_timeago(page: str) -> str:
        return _timeago_re.sub('TIMEAGO', page)

    _lb_board_re = re.compile(
        r'<table class="dr2-table" id="lb-board-table">.*?</table>', re.S)

    def _lb_board(page: str) -> str:
        m = _lb_board_re.search(page)
        return _no_timeago(m.group(0)) if m else 'MISSING-BOARD-TABLE'

    lb_phy = client.get('/leaderboard?stage=580').get_data(as_text=True)
    check('site lb physics: unfiltered board keeps every model row + shows the column',
          '<th class="dr3-al-center">Physics</th>' in lb_phy
          and lb_phy.count('<td class="dr3-al-center">Extended</td>') == 1
          and lb_phy.count('<td class="dr3-al-center">Original</td>') == 2, '')
    check('site lb physics: unfiltered board shows each model best (2:30.000 epm + 2:40.000 orig)',
          '2:30.000' in lb_phy and '2:40.000' in lb_phy, '')
    lb_phy_o = client.get('/leaderboard?stage=580&physics=orig').get_data(as_text=True)
    check('site lb physics: orig filter scopes the board (column hidden when uniform)',
          '<th class="dr3-al-center">Physics</th>' not in lb_phy_o
          and '2:40.000' in lb_phy_o and '3:15.000' in lb_phy_o
          and '2:30.000' not in lb_phy_o, '')
    lb_phy_e = client.get('/leaderboard?stage=580&physics=epm').get_data(as_text=True)
    check('site lb physics: epm filter keeps only the epm row (2:30.000)',
          '2:30.000' in lb_phy_e and '3:15.000' not in lb_phy_e, '')
    lb_phy_b = client.get('/leaderboard?stage=580&physics=bogus').get_data(as_text=True)
    lb_board_u = _lb_board(lb_phy)
    lb_board_b = _lb_board(lb_phy_b)
    check('site lb physics: unknown model dropped (board identical to unfiltered)',
          lb_board_u != 'MISSING-BOARD-TABLE' and lb_board_b == lb_board_u, '')
    lb_phy_d = client.get('/leaderboard?mode=distance&physics=orig').get_data(as_text=True)
    check('site lb physics: distance mode ignores the filter + hides the column',
          '<th class="dr3-al-center">Physics</th>' not in lb_phy_d and 'id="lb-phy-label"' in lb_phy_d, '')

    # 8a-E. Merged 'all' board (/lo/all/ All tab) + GhostCar.Download: one row
    # per PLAYER across every car+model, each tagged with its model; ghost
    # downloads are scoped like the board that displayed the row. The
    # dispatcher's REST loopback is spied (unreachable under the test client)
    # and pointed at the real endpoints, so /lo/ → dispatcher → web runs for
    # real. A second driver 'ghostdriver' joins the 580 cell with an orig run.
    from dr2server.egonet import Int64, decode_stream
    from app.lo_api import _get_dispatcher
    with app.app_context():
        from app.auth import issue_game_token
        ug = create_user('ghostdriver', 'ghost@example.com', 'password123',
                         email_verified=True)
        tokg = issue_game_token(ug).token
        db.session.commit()
    gh_mh = {'Authorization': f'Bearer {tokg}'}
    _gh_blob = base64.b64decode(_make_ghost_b64([50000, 120000], 170000))
    r = client.post('/api/game/time-trial-submit', headers=gh_mh, json={
        'vehicle_class_id': 101, 'track_model_id': 580, 'conditions_id': 5,
        'category': 2, 'vehicle_id': 532, 'livery_id': 8001, 'stage_time_ms': 170000,
        'nationality_id': 44, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': base64.b64encode(_gh_blob).decode(), 'physics': 'orig'})
    check('tt all-board: second driver posts an orig run with a ghost',
          (r.get_json() or {}).get('ok') is True, str(r.get_json()))

    # Merged board: one row per player, ranked by time, each keeping its model.
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=580&conditions=5&physics=all',
                   headers=headers)
    _all_entries = (r.get_json() or {}).get('entries') or []
    _all_by_user = {e['username']: e for e in _all_entries}
    check('tt all-board: one row per player with model + has_ghost flags',
          r.status_code == 200 and len(_all_entries) == 2
          and _all_by_user.get('smokedriver', {}).get('physics') == 'epm'
          and _all_by_user['smokedriver']['stage_time_ms'] == 150000
          and _all_by_user['smokedriver']['rank'] == 1
          and _all_by_user.get('ghostdriver', {}).get('physics') == 'orig'
          and _all_by_user['ghostdriver']['stage_time_ms'] == 170000
          and _all_by_user['ghostdriver']['rank'] == 2
          and all(e.get('has_ghost') is True for e in _all_entries),
          str(_all_entries))

    # The unfiltered board still groups by driver+car (now three rows — car
    # 532 collapses to its fastest model, exactly as before the 'all' work).
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=580&conditions=5', headers=headers)
    _plain_entries = (r.get_json() or {}).get('entries') or []
    check('tt board: unfiltered cell keeps driver+car grouping (3 rows)',
          r.status_code == 200 and len(_plain_entries) == 3
          and [(e['username'], e['vehicle_id'], e['physics'], e['stage_time_ms'])
               for e in _plain_entries] == [
              ('smokedriver', 532, 'epm', 150000),
              ('ghostdriver', 532, 'orig', 170000),
              ('smokedriver', 513, 'orig', 195000)],
          str(_plain_entries))

    # Point the smoke token's dispatcher REST loopback at the real endpoints.
    _lo_disp_g = _get_dispatcher(tokm)
    check('tt all-board: /lo/ dispatcher ready for the smoke token',
          _lo_disp_g is not None and _lo_disp_g.api_client is not None, '')

    def _spy_tt_lb(vclass, track, conditions, category, physics=None):
        q = {'vclass': vclass, 'track': track, 'conditions': conditions}
        if physics:
            q['physics'] = physics
        rr = client.get('/api/game/time-trial-leaderboard', headers=mh,
                        query_string=q)
        jj = rr.get_json() or {}
        return jj.get('entries') if rr.status_code == 200 and jj.get('ok') else []

    def _spy_tt_ghost(lb_id, account_ref, physics=None):
        q = {'leaderboard_id': int(lb_id), 'account_ref': int(account_ref)}
        if physics:
            q['physics'] = physics
        rr = client.get('/api/game/time-trial-ghost', headers=mh,
                        query_string=q)
        jj = rr.get_json() or {}
        return jj.get('ghost_b64') if rr.status_code == 200 and jj.get('ok') else None

    _lo_disp_g.api_client.get_time_trial_leaderboard = _spy_tt_lb
    _lo_disp_g.api_client.get_time_trial_ghost = _spy_tt_ghost

    def _egonet_call(physics, function, body: dict) -> tuple:
        resp = client.post(f'/lo/{physics}/mod/1.0.0/mod',
                           headers={'Content-Type': 'application/egonet-stream',
                                    **lo_mh, 'X-EgoNet-Function': function},
                           data=encode_stream(body))
        try:
            parsed = decode_stream(resp.data) if resp.data else {}
        except Exception:
            parsed = {'_decode_error': True}
        return resp.status_code, resp.headers.get('X-EgoNet-Result', ''), parsed

    # Merged board over /lo/all/: model-tagged names + ghost flags on the wire.
    code, res, lb = _egonet_call('all', 'RaceNetLeaderboard.GetLeaderboardEntries',
                                 {'LeaderboardId': Int64(_tt_lb_id1)})
    _lb_entries = lb.get('Entries') or []
    _lb_names = [e.get('Presence', {}).get('Name') for e in _lb_entries]
    check('/lo/all/: merged board answers with model-tagged names + ghost flags',
          code == 200 and res == '0' and lb.get('TotalEntries') == 2
          and _lb_names == ['smokedriver [EPM]', 'ghostdriver [ORIG]']
          and all(e.get('GhostAvailable') is True for e in _lb_entries),
          f'{code} res={res} {lb}')

    # GhostCar.Download over /lo/all/: the exact stored blob of each row.
    from dr2server.dispatcher import stable_account_id as _sai
    code, res, gd = _egonet_call('all', 'GhostCar.Download',
                                 {'LeaderboardId': Int64(_tt_lb_id1),
                                  'AccountRef': Int64(_sai('smokedriver'))})
    check('/lo/all/: GhostCar.Download serves smokedriver epm ghost bytes',
          code == 200 and res == '0' and gd.get('GhostData') == base64.b64decode('ZXBt'),
          f'{code} res={res} {gd}')
    code, res, gd = _egonet_call('all', 'GhostCar.Download',
                                 {'LeaderboardId': Int64(_tt_lb_id1),
                                  'AccountRef': Int64(_sai('ghostdriver'))})
    check('/lo/all/: GhostCar.Download serves ghostdriver orig ghost bytes',
          code == 200 and res == '0' and gd.get('GhostData') == _gh_blob,
          f'{code} res={res} {gd}')

    # A per-model path scopes the lookup: smokedriver's best in orig is his
    # 160000 car-532 row (ghost 'Y2x1Yg==' = b'club').
    code, res, gd = _egonet_call('orig', 'GhostCar.Download',
                                 {'LeaderboardId': Int64(_tt_lb_id1),
                                  'AccountRef': Int64(_sai('smokedriver'))})
    check('/lo/orig/: GhostCar.Download scopes to the path model (b club)',
          code == 200 and res == '0' and gd.get('GhostData') == base64.b64decode('Y2x1Yg=='),
          f'{code} res={res} {gd}')

    # No stored ghost in scope → ok + empty blob (never an error status).
    code, res, gd = _egonet_call('epm', 'GhostCar.Download',
                                 {'LeaderboardId': Int64(_tt_lb_id1),
                                  'AccountRef': Int64(_sai('ghostdriver'))})
    check('/lo/epm/: GhostCar.Download with no ghost in scope -> ok + empty blob',
          code == 200 and res == '0' and gd.get('GhostData') == b'',
          f'{code} res={res} {gd}')

    # TimeTrial.GetLeaderboardId still answers on /lo/all/ (read-only allowlist).
    code, res, gid = _egonet_call('all', 'TimeTrial.GetLeaderboardId',
                                  {'VehicleClassId': 101, 'TrackModelId': 580,
                                   'ConditionsId': 5, 'Category': 1})
    check('/lo/all/: GetLeaderboardId answers on the merged path',
          code == 200 and res == '0'
          and int(getattr(gid.get('LeaderboardId'), 'value', 0) or 0) > 0,
          f'{code} res={res} {gid}')

    # /lo/all/ is read-only: anything else gets an EgoNet error, and nothing
    # may ever file under 'all'.
    code, res, err = _egonet_call('all', 'TimeTrial.PostTime', {'StageTime': Int64(1)})
    check('/lo/all/: non-read-only methods rejected with an EgoNet error',
          code == 200 and res == '1' and 'Error' in err, f'{code} res={res} {err}')
    with app.app_context():
        _all_physics_rows = db.session.query(_TTE).filter_by(physics='all').count()
    check('tt all-board: no best_times row ever files under physics=all',
          _all_physics_rows == 0, f'n={_all_physics_rows}')

    # 8a-F. Site ghost viewer: the public /api/ghosts/board + /api/ghosts/data
    # endpoints (the /ghost page fetches them client-side) and the leaderboard
    # Ghost column that deep-links into it. Same rows as the in-game board, but
    # grouped per driver+car+model — no 'all' merge on the site.
    r = client.get('/api/ghosts/board?stage=580&conditions=5')
    _gb = r.get_json() or {}
    _gb_entries = _gb.get('entries') or []
    check('ghost board: one row per driver+car+model, ranked, ghost flags',
          r.status_code == 200 and _gb.get('ok') is True
          and [(e['username'], e['vehicle_id'], e['physics'], e['time_ms'], e['has_ghost'])
               for e in _gb_entries] == [
              ('smokedriver', 532, 'epm', 150000, True),
              ('smokedriver', 532, 'orig', 160000, True),
              ('ghostdriver', 532, 'orig', 170000, True),
              ('smokedriver', 513, 'orig', 195000, False)],
          str(_gb_entries))

    r = client.get('/api/ghosts/board?stage=580&conditions=5&car=532')
    _gb_car = (r.get_json() or {}).get('entries') or []
    check('ghost board: car filter scopes to that vehicle',
          [e['vehicle_id'] for e in _gb_car] == [532, 532, 532], str(_gb_car))

    r = client.get('/api/ghosts/board?stage=580&conditions=5&physics=orig')
    _gb_phy = (r.get_json() or {}).get('entries') or []
    check('ghost board: physics filter scopes to that model',
          [(e['username'], e['vehicle_id']) for e in _gb_phy] == [
              ('smokedriver', 532), ('ghostdriver', 532), ('smokedriver', 513)],
          str(_gb_phy))

    from app.leaderboard import stage_options as _so
    r = client.get('/api/ghosts/board')
    _gb_def = r.get_json() or {}
    check('ghost board: no stage arg falls back to the first catalog stage',
          r.status_code == 200 and _gb_def.get('ok') is True
          and _gb_def.get('stage') == _so()[0][1][0][0], str(_gb_def))

    # Data endpoint: the exact stored blob per board row.
    r = client.get('/api/ghosts/data?stage=580&conditions=5&u=smokedriver&vid=532&phy=epm')
    _gd = r.get_json() or {}
    check('ghost data: epm row serves its exact stored blob',
          r.status_code == 200 and _gd.get('ok') is True
          and _gd.get('ghost_b64') == 'ZXBt' and _gd.get('time_ms') == 150000
          and _gd.get('physics') == 'epm', str(_gd))
    r = client.get('/api/ghosts/data?stage=580&u=smokedriver&vid=532&phy=orig')
    check('ghost data: orig row serves its exact stored blob',
          (r.get_json() or {}).get('ghost_b64') == 'Y2x1Yg==', str(r.get_json()))
    r = client.get('/api/ghosts/data?stage=580&u=ghostdriver&vid=532')
    _gd_gh = (r.get_json() or {}).get('ghost_b64') or ''
    check('ghost data: full stored wrapper round-trips byte-for-byte',
          r.status_code == 200 and base64.b64decode(_gd_gh) == _gh_blob, '')
    _raw = base64.b64decode(_gd_gh)
    _inner = _zlib.decompress(_raw[8:])
    _sec_off = _inner.find(b'\x03\x08')
    check('ghost data: stored blob decodes to GHST v7 with the posted times',
          _inner[:4] == b'GHST' and _inner[8] == 7 and _sec_off >= 0
          and _struct.unpack('<2I', _inner[_sec_off + 2:_sec_off + 10]) == (50000, 120000),
          f'head={_inner[:9]!r}')

    r = client.get('/api/ghosts/data?stage=580&u=smokedriver&vid=513')
    check('ghost data: row without a stored ghost -> 404',
          r.status_code == 404, f'status={r.status_code}')
    r = client.get('/api/ghosts/data?stage=580&u=nosuchdriver&vid=532')
    check('ghost data: unknown driver -> 404', r.status_code == 404, f'status={r.status_code}')
    r = client.get('/api/ghosts/data?u=smokedriver&vid=532')
    check('ghost data: missing stage -> 400', r.status_code == 400, f'status={r.status_code}')
    r = client.get('/api/ghosts/data?stage=580&vid=532')
    check('ghost data: missing u -> 400', r.status_code == 400, f'status={r.status_code}')
    r = client.get('/api/ghosts/data?stage=580&u=smokedriver')
    check('ghost data: missing vid -> 400', r.status_code == 400, f'status={r.status_code}')
    # The car scope applies to the lookup too — a filter that excludes the row
    # vehicle yields 404.
    r = client.get('/api/ghosts/data?stage=580&u=smokedriver&vid=532&car=513')
    check('ghost data: car scope excluding the row -> 404',
          r.status_code == 404, f'status={r.status_code}')

    # The /ghost page itself: picker + board container + deep-link context.
    r = client.get('/ghost?stage=580&conditions=5')
    _gh_page = r.get_data(as_text=True)
    check('ghost page: renders the picker + board + viewer containers',
          r.status_code == 200 and 'id="gh-form"' in _gh_page
          and 'id="gh-board-body"' in _gh_page and 'id="gh-map"' in _gh_page
          and '<option value="580" selected' in _gh_page, f'status={r.status_code}')
    r = client.get('/ghost?stage=580&conditions=5&u=smokedriver&vid=532&phy=epm')
    _gh_auto = r.get_data(as_text=True)
    check('ghost page: leaderboard deep-link carries the auto-add context',
          '"u": "smokedriver"' in _gh_auto and '"vid": 532' in _gh_auto
          and '"phy": "epm"' in _gh_auto, '')

    # Leaderboard Ghost column: a link chip on rows with a stored ghost (the
    # board scope + that row's coordinates), a dash otherwise.
    r = client.get('/leaderboard?stage=580&conditions=5')
    _lb_gh = r.get_data(as_text=True)
    check('site lb: Ghost column header present in times mode',
          '<th class="dr3-al-center">Ghost</th>' in _lb_gh, '')
    # Stage 580's location (Spain rally) does not offer conditions_id 5, so the
    # board scope carries an empty conditions — both pages drop unknown values.
    check('site lb: ghost rows link into the viewer with row coordinates',
          'href="/ghost?stage=580&amp;car=&amp;conditions=&amp;u=smokedriver&amp;vid=532&amp;phy=epm"' in _lb_gh
          and 'href="/ghost?stage=580&amp;car=&amp;conditions=&amp;u=ghostdriver&amp;vid=532&amp;phy=orig"' in _lb_gh,
          str(re.findall(r'href="(/ghost[^"]*)"', _lb_gh)))
    check('site lb: ghostless row shows a dash, not a link',
          _lb_gh.count('/ghost?stage=580') == 3 and '<span class="ink">—</span>' in _lb_gh, '')

    # 8b. Rallycross best-row attribution (2026-11-28 regression): the per-lap
    # PostTime files a compound=0 placeholder with run_id NULL; the stage-detail
    # follow-up carries the STAGE TOTAL — slower than the stored best lap, so
    # _upsert_best never links it. Only _stamp_rx_run_id can point the row at
    # its run, matching the stored lap against the run's telemetry laps with
    # PostTime-vs-UDP drift tolerance (425 ms observed in production).
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 639, 'conditions_id': 5,
        'category': 1, 'vehicle_id': 532, 'livery_id': 4242, 'stage_time_ms': 59540,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'Z3h4', 'splits': [68.614, 59.115],
    })
    check('rx lap PostTime ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/stage-detail', headers=headers, json={
        'event_id': 'smoke-rx-event', 'challenge_type': 2, 'event_index': 0,
        'stage_index': 0, 'track_model_id': 639, 'stage_conditions_id': 5,
        'vehicle_id': 532, 'tyre_compound_id': 6, 'stage_time_ms': 128603,
        'player_finished': True, 'splits': [6.016, 68.614, 59.115],
    })
    check('rx stage-detail ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    with app.app_context():
        from app.models import StageRun as _SRun
        _rx = db.session.query(_TTE).filter_by(
            vehicle_id=532, track='639', conditions='5', username='smokedriver').first()
        _rx_run = db.session.query(_SRun).filter_by(
            username='smokedriver', track_model_id=639).first()
        _rx_ms = _rx.stage_time_ms if _rx else None
        _rx_comp = _rx.tyre_compound if _rx else None
        _rx_runid = _rx.run_id if _rx else None
        _rx_runid_exp = _rx_run.id if _rx_run else None
    check('rx best row keeps the LAP time, resolves compound from the follow-up',
          _rx_ms == 59540 and _rx_comp == 6, f'ms={_rx_ms} comp={_rx_comp}')
    check('rx best row stamped at its run despite 425 ms PostTime-vs-UDP drift',
          _rx_runid is not None and _rx_runid == _rx_runid_exp,
          f'run_id={_rx_runid} expected={_rx_runid_exp}')

    # 8c. LO Tier 2 item E: a failed upload's "retry" re-sends the SAME PostTime
    # (same token, same stage, same StageTime) — _upsert_best's equal-ms
    # absorption must make the repeat idempotent: one row, nothing changed.
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 640, 'conditions_id': 6,
        'category': 1, 'vehicle_id': 540, 'livery_id': 3301, 'stage_time_ms': 71250,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'cmV0cnk=',
    })
    check('retry PostTime: first post ok', (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    r = client.post('/api/game/time-trial-submit', headers=headers, json={
        'vehicle_class_id': 101, 'track_model_id': 640, 'conditions_id': 6,
        'category': 1, 'vehicle_id': 540, 'livery_id': 3301, 'stage_time_ms': 71250,
        'nationality_id': 31, 'using_wheel': False, 'using_assists': True,
        'ghost_data_b64': 'cmV0cnk=',
    })
    with app.app_context():
        _retry_rows = db.session.query(_TTE).filter_by(
            vehicle_id=540, track='640', conditions='6', username='smokedriver').all()
    check('retry PostTime: repeat ok + exactly one best row (equal-ms idempotent)',
          (r.get_json() or {}).get('ok') is True and len(_retry_rows) == 1
          and _retry_rows[0].stage_time_ms == 71250,
          str([x.stage_time_ms for x in _retry_rows]))

    # 10. game auth (steam link — the token must belong to the account being
    # linked; here smokedriver links his own display name)
    r = client.post('/api/game/auth', headers=headers,
                    json={'steam_name': 'Smoke Driver', 'account_id': 777})
    j = r.get_json() or {}
    check('game auth self-links by display name',
          j.get('ok') is True and j.get('linked') is True, str(j))

    # 11. bad token rejected (both legacy and new formats)
    r = client.get('/api/game/token-test', headers={'Authorization': 'Bearer df_bad'})
    check('bad legacy-format token 401', r.status_code == 401, f'status={r.status_code}')
    r = client.get('/api/game/token-test', headers={'Authorization': 'Bearer dr3_bad'})
    check('bad new-format token 401', r.status_code == 401, f'status={r.status_code}')

    # ── Clubs flow (client is logged in as smokedriver) ───────────────
    from app.models import Club, ClubMember, Event

    # 12. create a club (the DR2 form posts to the old handler with next=/clubs)
    r = client.post('/clubs', data={
        'name': 'Smoke Crew', 'description': 'test club',
        'visibility': 'public', 'join_policy': 'approval',
        'next': '/clubs',
    }, follow_redirects=False)
    check('create club honors next and redirects to the DR2 clubs list', r.status_code == 302 and r.headers.get('Location') == '/clubs',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        club = Club.query.filter_by(name='Smoke Crew').first()
        check('club row created + owner is member',
              club is not None and any(m.user_id == user.id for m in club.members), '')
        club_id = club.id if club else ''

    r = client.get(f'/club/{club_id}')
    check('club detail renders for owner', r.status_code == 200 and b'Smoke Crew' in r.data, f'status={r.status_code}')
    check('club detail: menu bar with Events/Members + admin/owner tabs',
          b'class="club-menu"' in r.data
          and b'data-tab="events"' in r.data and b'data-tab="members"' in r.data
          and b'data-tab="new-championship"' in r.data
          and b'data-tab="invites"' in r.data
          and b'data-tab="management"' in r.data, f'status={r.status_code}')
    check('club detail: Events tab active by default, others hidden',
          b'<a class="active" href="#tab-events" data-tab="events">Events</a>' in r.data
          and b'id="tab-members" hidden' in r.data
          and b'id="tab-management" hidden' in r.data, f'status={r.status_code}')
    check('club detail: members table has Gold/Silver/Bronze podium columns',
          b'<th class="num">Gold</th><th class="num">Silver</th><th class="num">Bronze</th>' in r.data, f'status={r.status_code}')
    check('club detail: status merged into chips-row (no separate Your status panel)',
          b'class="chips-row club-status"' in r.data and b'Your status' not in r.data, f'status={r.status_code}')
    owner_actions = ('/clubs/%s/leave' % club_id).encode()
    check('club detail: owner sees no join/leave action',
          b'Join club' not in r.data and b'Request to join' not in r.data
          and b'/join"' not in r.data and owner_actions not in r.data, f'status={r.status_code}')

    # 13. second user registers, verifies, requests to join
    client2 = app.test_client()
    client2.post('/register', data={
        'username': 'secondpilot', 'email': 'second@example.com',
        'password': 'password123', 'confirm': 'password123',
        'display_name': 'Second Pilot', 'country': 'Finland',
    })
    with app.app_context():
        u2 = User.query.filter_by(username='secondpilot').first()
        v2 = u2.verify_token if u2 else ''
    client2.get(f'/verify_email/{v2}', follow_redirects=True)

    # Profile top-3 fixture: three cars + three locations with distinct
    # distances; two of the car names are shared by another catalog car, so
    # only those labels may carry the class in parentheses.
    with app.app_context():
        from app.auth import issue_game_token
        u2r = db.session.get(User, u2.id)
        tok2 = issue_game_token(u2r).token
        db.session.commit()
    headers2 = {'Authorization': f'Bearer {tok2}'}
    for _ch, _vid, _cls, _loc, _dist, _fin in (
            (910001, 566, 78, 4, 30000, True),
            (910002, 580, 108, 31, 20000, True),
            (910003, 565, 97, 13, 10000, False)):
        r = client2.post('/api/game/stage-detail', headers=headers2, json={
            'challenge_id': _ch, 'event_index': 0, 'stage_index': 0,
            'challenge_type': -1, 'track_id': _loc, 'track_model_id': _loc,
            'location_id': _loc, 'vehicle_class_id': _cls, 'vehicle_id': _vid,
            'player_finished': _fin, 'stage_time_ms': 60000,
            'distance_driven': _dist,
        })
        check(f'stage-detail secondpilot vid {_vid} ok',
              (r.get_json() or {}).get('ok') is True, str(r.get_json()))
    prof3 = client2.get('/profile/secondpilot').get_data(as_text=True)
    check('profile: most driven cars list by distance, class parens only for shared names',
          '<a href="/vehicles?vehicle=566">Audi S1 EKS RX Quattro (RX Supercars)</a>' in prof3
          and '<a href="/vehicles?vehicle=580">Peugeot 208 WRX (RX Supercars 2019)</a>' in prof3
          and '<a href="/vehicles?vehicle=565">Porsche 911 RGT Rally Spec</a>' in prof3
          and prof3.index('Audi S1 EKS RX Quattro') < prof3.index('Peugeot 208 WRX')
          < prof3.index('Porsche 911 RGT Rally Spec'),
          f'status={r.status_code}')
    check('profile: most driven locations list by distance',
          '<div class="dr3-topline">Monte Carlo<span>' in prof3
          and '<div class="dr3-topline">Spain<span>' in prof3
          and '<div class="dr3-topline">Finland<span>' in prof3, '')
    check('profile: top-list rows — name left / distance right, no parens, cars left col / locations right col',
          '<div class="dr3-topline"><a href="/vehicles?vehicle=566">Audi S1 EKS RX Quattro (RX Supercars)</a><span>30.0 km</span></div>' in prof3
          and '<div class="dr3-topline">Monte Carlo<span>30.0 km</span></div>' in prof3
          and '(30.0 km)' not in prof3
          and prof3.index('Most driven cars</th>') < prof3.index('<a href="/vehicles?vehicle=566">Audi S1')
          and prof3.index('Most driven locations</th>') < prof3.index('<div class="dr3-topline">Monte Carlo'),
          '')

    r = client2.get(f'/club/{club_id}')
    check('club detail visible to non-member (public)', r.status_code == 200, f'status={r.status_code}')
    check('club detail: non-member sees only Events/Members tabs',
          b'data-tab="events"' in r.data and b'data-tab="members"' in r.data
          and b'data-tab="new-championship"' not in r.data
          and b'data-tab="invites"' not in r.data
          and b'data-tab="management"' not in r.data, f'status={r.status_code}')

    r = client2.post(f'/clubs/{club_id}/request', follow_redirects=False)
    check('join request enqueued', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        club = db.session.get(Club, club_id)
        reqs = json.loads(club.pending_requests_json or '[]')
        check('pending request stored', any(x.get('username') == 'secondpilot' for x in reqs), str(reqs))

    # 14. owner approves the request — from the account-page notification row
    r = client.get('/account')
    acc_req = r.get_data(as_text=True)
    check('account notifications: pending join request row with Approve/Deny',
          'secondpilot requested to join' in acc_req
          and f'action="/clubs/{club_id}/requests/secondpilot/approve"' in acc_req
          and f'action="/clubs/{club_id}/requests/secondpilot/deny"' in acc_req,
          f'status={r.status_code}')
    r = client.post(f'/clubs/{club_id}/requests/secondpilot/approve',
                    data={'next': '/account'}, follow_redirects=False)
    check('approve from /account redirects back to /account',
          r.status_code == 302 and (r.headers.get('Location') or '').endswith('/account'),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    with app.app_context():
        m = ClubMember.query.filter_by(club_id=club_id, user_id=u2.id).first()
        check('approved user is now a member', m is not None, '')

    # 15. promote then demote an admin (owner only)
    r = client.post(f'/clubs/{club_id}/admins/secondpilot/promote', follow_redirects=False)
    with app.app_context():
        club = db.session.get(Club, club_id)
        admins = json.loads(club.admins_json or '[]')
        check('promote adds admin', 'secondpilot' in admins, str(admins))
    r = client.post(f'/clubs/{club_id}/admins/secondpilot/demote', follow_redirects=False)
    with app.app_context():
        club = db.session.get(Club, club_id)
        admins = json.loads(club.admins_json or '[]')
        check('demote removes admin', 'secondpilot' not in admins, str(admins))

    # 16. invite by username + accept
    client3 = app.test_client()
    client3.post('/register', data={
        'username': 'invitee', 'email': 'invitee@example.com',
        'password': 'password123', 'confirm': 'password123',
        'display_name': 'Invitee', 'country': 'Estonia',
    })
    with app.app_context():
        u3 = User.query.filter_by(username='invitee').first()
        v3 = u3.verify_token if u3 else ''
    client3.get(f'/verify_email/{v3}', follow_redirects=True)

    r = client.post(f'/clubs/{club_id}/invite', data={'username': 'invitee'}, follow_redirects=False)
    with app.app_context():
        club = db.session.get(Club, club_id)
        invs = json.loads(club.invites_json or '[]')
        check('invite stored', any(i.get('username') == 'invitee' for i in invs), str(invs))

    # The old-design /notifications page is gone with the design swap; assert
    # the club_invite alert at the DB level instead (kind + payload).
    with app.app_context():
        from app.models import Notification
        _inv_n = (Notification.query.filter_by(user_id=u3.id, kind='club_invite')
                  .order_by(Notification.id.desc()).first())
        _inv_p = json.loads(_inv_n.payload_json or '{}') if _inv_n else {}
    check('invitee club_invite notification stored with inviter + club',
          _inv_n is not None and _inv_p.get('club_id') == club_id
          and _inv_p.get('from_username') == 'smokedriver', str(_inv_p))

    # The invitee handles the club_invite row from their account page.
    r = client3.get('/account')
    acc_inv = r.get_data(as_text=True)
    check('account notifications: pending invite row with Accept/Decline + unread badge',
          'Invite to join' in acc_inv
          and f'action="/clubs/{club_id}/invite/accept"' in acc_inv
          and f'action="/clubs/{club_id}/invite/decline"' in acc_inv
          and 'dr3-notif__row--unread' in acc_inv
          and 'dr3-notif__count' in acc_inv,
          f'status={r.status_code}')
    r = client3.post(f'/clubs/{club_id}/invite/accept', data={'next': '/account'}, follow_redirects=False)
    check('invite accept from /account redirects back to /account',
          r.status_code == 302 and (r.headers.get('Location') or '').endswith('/account'),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    with app.app_context():
        m3 = ClubMember.query.filter_by(club_id=club_id, user_id=u3.id).first()
        check('invite accepted -> member', m3 is not None, '')
        _inv_left = Notification.query.filter_by(user_id=u3.id, kind='club_invite').count()
    check('invite notification row cleared after accepting from /account',
          _inv_left == 0, str(_inv_left))

    # 17. invite link (shareable) flow
    r = client.post(f'/clubs/{club_id}/invite-link', follow_redirects=False)
    with app.app_context():
        from app.models import ClubInvite
        link = ClubInvite.query.filter_by(club_id=club_id).first()
        link_token = link.token if link else ''
    check('invite link created', bool(link_token), '')

    base = app.config['SITE_URL'].rstrip('/')
    r = client.get(f'/club/{club_id}')
    expected_copy = f'data-copy="{base}/club/{club_id}/join/{link_token}"'
    check('invite link shows full URL in copy box',
          r.status_code == 200 and expected_copy.encode() in r.data, '')
    check('create button hidden while a link is active',
          b'Create invite link' not in r.data, '')
    client.post(f'/clubs/{club_id}/invite-link', follow_redirects=False)
    with app.app_context():
        active_count = (ClubInvite.query.filter_by(club_id=club_id)
                        .filter(ClubInvite.revoked_at.is_(None)).count())
    check('second invite link rejected while one is active',
          active_count == 1, str(active_count))

    client4 = app.test_client()
    client4.post('/register', data={
        'username': 'linkjoiner', 'email': 'link@example.com',
        'password': 'password123', 'confirm': 'password123',
        'display_name': 'Link Joiner', 'country': 'Latvia',
    })
    with app.app_context():
        u4 = User.query.filter_by(username='linkjoiner').first()
        v4 = u4.verify_token if u4 else ''
    client4.get(f'/verify_email/{v4}', follow_redirects=True)

    r = client4.get(f'/club/{club_id}/join/{link_token}')
    check('invite landing renders for logged-in user', r.status_code == 200 and b'Accept invite' in r.data, f'status={r.status_code}')
    r = client4.post(f'/clubs/{club_id}/join/{link_token}', follow_redirects=False)
    with app.app_context():
        m4 = ClubMember.query.filter_by(club_id=club_id, user_id=u4.id).first()
        check('invite link join -> member', m4 is not None, '')

    r = client.post(f'/clubs/{club_id}/invite-link/{link_token}/revoke', follow_redirects=False)
    with app.app_context():
        link_row = ClubInvite.query.filter_by(club_id=club_id, token=link_token).first()
    check('invite link revoked in place',
          link_row is not None and link_row.revoked_at is not None, '')
    r = client.get(f'/club/{club_id}')
    check('create button returns after revocation',
          r.status_code == 200 and b'Create invite link' in r.data, '')

    # 18. pick a resolvable location/class for the championship tests
    from app.tables import (
        STAGES, CAR_CLASSES, RX_CAR_CLASSES, CONFIRMED_VEHICLE_CLASS_IDS,
        STAGE_ROUTES, stage_conditions_for_location, vehicle_class_id_for_label,
    )
    qloc = next(
        (l for l in STAGES if stage_conditions_for_location(l) and STAGE_ROUTES.get(l)), None)
    qclass = next(
        (c for c in CAR_CLASSES
         if vehicle_class_id_for_label(c) in CONFIRMED_VEHICLE_CLASS_IDS), None)
    qrxclass = next(
        (c for c in RX_CAR_CLASSES
         if vehicle_class_id_for_label(c) in CONFIRMED_VEHICLE_CLASS_IDS), None)

    # 19. championship builder (multi mode): new -> generate -> edit -> preview -> submit
    r = client.get(f'/club/{club_id}/championship/new')
    check('championship new page renders', r.status_code == 200, f'status={r.status_code}')

    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
        'physics': ['orig', 'rev', 'sim', 'epm'],
    }, follow_redirects=False)
    check('championship generate redirects to edit', r.status_code == 302 and '/championship/' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    draft_id = r.headers.get('Location', '').rstrip('/').split('/')[-1]

    # Draft editor defaults: 7-day rally duration + a pre-selected conditions
    # pick (the per-location Daytime/Clear/Dry default, or its nearest twin).
    r = client.get(f'/club/{club_id}/championship/{draft_id}')
    conds_html = ''
    m = re.search(r'name="events\[0\]\[stages\]\[0\]\[conditions\]".*?</select>',
                  r.data.decode(), re.S)
    if m:
        sel = re.search(r'<option value="(\d+)"\s+selected', m.group(0))
        conds_html = m.group(0)
        conds_picked = bool(sel and sel.group(1))
    else:
        conds_picked = False
    check('edit page defaults: 7-day duration + pre-selected conditions',
          r.status_code == 200 and b'value="7" selected' in r.data and conds_picked,
          f'status={r.status_code} conds={conds_html[:120]!r}')
    check('edit page per-event tyres section: 13 compound checkboxes, none pre-checked',
          r.status_code == 200
          and r.data.count(b'name="events[0][tyre_compounds]"') == 13
          and b'1_soft_gravel.png' in r.data
          and b'name="events[0][tyre_compounds]" value="2" checked' not in r.data,
          f'status={r.status_code}')

    # fill the single event's fields then preview
    routes = STAGE_ROUTES.get(qloc, []) if qloc else []
    edit_form = {
        'events[0][location]': qloc or '',
        'events[0][car_class]': qclass or '',
        'events[0][duration_days]': '1',
        'events[0][duration_hours]': '0',
        'events[0][duration_mins]': '0',
        'action': 'preview',
    }
    if routes:
        edit_form['events[0][stages][0][route]'] = str(routes[0][0])
        edit_form['events[0][stages][0][conditions]'] = str(stage_conditions_for_location(qloc)[0])
        edit_form['events[0][stages][0][surface_deg]'] = 'Medium'
        edit_form['events[0][stages][0][service_area]'] = 'Medium'
    # Checked = new tyres at the service (the default); absent would store False.
    edit_form['events[0][stages][0][new_tyres]'] = '1'
    # Per-rally allowed compounds (repeated checkbox fields on the edit form).
    edit_form['events[0][tyre_compounds]'] = ['2', '3']
    # Per-rally default dry/wet tyres (selects; blank = game default).
    edit_form['events[0][tyre_default_dry]'] = '3'
    edit_form['events[0][tyre_default_wet]'] = '2'

    r = client.post(f'/club/{club_id}/championship/{draft_id}', data=edit_form, follow_redirects=False)
    check('championship preview redirect', r.status_code == 302 and '/preview' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    r = client.get(f'/club/{club_id}/championship/{draft_id}/preview')
    check('championship preview renders', r.status_code == 200, f'status={r.status_code}')
    check('preview advanced defaults: hardcore + cockpit on, unexpected + assists off',
          b'name="adv_hardcore_damage" value="1" checked' in r.data
          and b'name="adv_force_cockpit" value="1" checked' in r.data
          and b'name="adv_unexpected_moments" value="1" checked' not in r.data
          and b'name="adv_allow_assists" value="1" checked' not in r.data, f'status={r.status_code}')
    check('preview: advanced tyre selects gone (defaults moved per-rally), tuning unlocked',
          b'name="adv_tyre_compounds"' not in r.data
          and b'name="adv_tyre_default_dry"' not in r.data
          and b'name="adv_tyre_default_wet"' not in r.data
          and b'Default dry tyre' not in r.data
          and b'name="adv_lock_tuning" value="1" checked' not in r.data,
          f'status={r.status_code}')
    check('preview summary shows the per-rally compound pick + defaults (2+3, dry 3 / wet 2)',
          b'<th>Tyres</th>' in r.data
          and ('2 Medium \u2014 gravel, 3 Hard \u2014 gravel \u00b7 default dry 3 / wet 2').encode() in r.data,
          f'status={r.status_code}')

    future_iso = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(time.time() + 3600))
    r = client.post(f'/club/{club_id}/championship/{draft_id}/submit', data={
        'start_at': future_iso,
        'adv_hardcore_damage': '1',
        'adv_unexpected_moments': '1',
        'adv_allow_assists': '1',
        # LO tyre rules: hide the Tuning row.  (Allowed compounds AND the
        # default dry/wet tyres were picked per rally in the edit form above.)
        'adv_lock_tuning': '1',
    }, follow_redirects=False)
    check('championship submit redirects to club detail',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        champ = (Event.query.filter_by(club_id=club_id)
                 .order_by(Event.start_time.asc()).first())
        check('championship stored as v2 event',
              champ is not None and champ.schema_version == 2 and len(json.loads(champ.legs_json or '[]')) >= 1, '')
        check('championship carries the club name',
              champ is not None and champ.name == 'Smoke Crew',
              f"name={champ.name if champ else None}")
        _all_physics = json.loads(champ.settings_json or '{}').get('physics') if champ else None
        check('all physics models checked stores empty (all allowed) list',
              _all_physics == [], f"physics={_all_physics!r}")
        _ts = json.loads(champ.settings_json or '{}') if champ else {}
        _clegs = json.loads(champ.legs_json or '[]') if champ else []
        check('tyre rules stored: per-leg compounds [2, 3] + defaults dry 3 / wet 2, tuning locked, settings fallback empty',
              'tyre_compounds' not in _ts
              and (_clegs[0].get('tyre_compounds') == [2, 3] if _clegs else False)
              and (_clegs[0].get('tyre_default') == {'dry': 3, 'wet': 2} if _clegs else False)
              and _ts.get('tyre_default') == {}
              and _ts.get('tuning') is False,
              f"settings={_ts} leg={_clegs[:1]}")
        check('per-stage new_tyres stored (checked box = True)',
              bool(_clegs) and _clegs[0].get('stages', [{}])[0].get('new_tyres') is True,
              str(_clegs[:1]))
    r = client.get(f'/club/{club_id}')
    check('selector window cells render as local-time <time> markup',
          r.status_code == 200 and b'time class="js-local"' in r.data, '')
    check('local-time helpers defined before content scripts run',
          r.status_code == 200 and b'window.dr3WindowText' in r.data
          and r.data.find(b'window.dr3WindowText')
          < r.data.find(b"document.getElementById('board-state')"), '')

    # 19b. rally season: per-event durations, staggered back-to-back windows
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '2', 'num_stages': '1', 'mode': 'season',
        'physics': ['orig', 'rev', 'sim', 'epm'],
    }, follow_redirects=False)
    check('season championship generate redirects to edit',
          r.status_code == 302 and '/championship/' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    season_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]

    season_form = {'action': 'preview'}
    for i in range(2):
        season_form[f'events[{i}][location]'] = qloc or ''
        season_form[f'events[{i}][car_class]'] = qclass or ''
        season_form[f'events[{i}][duration_days]'] = '1' if i == 0 else '0'
        season_form[f'events[{i}][duration_hours]'] = '0' if i == 0 else '12'
        season_form[f'events[{i}][duration_mins]'] = '0'
        if routes:
            season_form[f'events[{i}][stages][0][route]'] = str(routes[0][0])
            season_form[f'events[{i}][stages][0][conditions]'] = str(stage_conditions_for_location(qloc)[0])
            season_form[f'events[{i}][stages][0][surface_deg]'] = 'Medium'
            season_form[f'events[{i}][stages][0][service_area]'] = 'Medium'

    r = client.post(f'/club/{club_id}/championship/{season_draft}', data=season_form, follow_redirects=False)
    check('season championship preview redirect',
          r.status_code == 302 and '/preview' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    r = client.get(f'/club/{club_id}/championship/{season_draft}/preview')
    check('season preview renders with window column',
          r.status_code == 200 and b'Window (from start)' in r.data, f'status={r.status_code}')

    # Start after the multi championship's 1-day window so the one-per-club
    # conflict check passes.
    season_iso = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(time.time() + 26 * 3600))
    r = client.post(f'/club/{club_id}/championship/{season_draft}/submit', data={
        'start_at': season_iso,
        'adv_hardcore_damage': '1',
        'adv_unexpected_moments': '1',
        'adv_allow_assists': '1',
    }, follow_redirects=False)
    check('season championship submit redirects to club detail',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        season = (Event.query.filter_by(club_id=club_id)
                  .order_by(Event.start_time.desc()).first())
        check('season stored as v2 event',
              season is not None and season.schema_version == 2, '')
        if season is not None:
            legs = json.loads(season.legs_json or '[]')
            settings = json.loads(season.settings_json or '{}')
            zero = {'days': 0, 'hours': 0, 'mins': 0}
            check('season mode persisted in settings', settings.get('mode') == 'season',
                  f"settings={settings}")
            check('tyre rules untouched store the no-restriction defaults (per-leg + empty settings fallback)',
                  'tyre_compounds' not in settings
                  and all(leg.get('tyre_compounds') == [] for leg in legs)
                  and all(leg.get('tyre_default') == {} for leg in legs)
                  and settings.get('tyre_default') == {}
                  and settings.get('tuning') is True, f"settings={settings}")
            check('per-stage new_tyres: unchecked checkbox stores False',
                  bool(legs)
                  and all(st.get('new_tyres') is False
                          for leg in legs for st in leg.get('stages', [{}])),
                  f"legs={legs}")
            check('both season legs keep their own durations',
                  len(legs) == 2 and legs[0].get('duration') != zero
                  and legs[1].get('duration') != zero, f"legs={legs}")
            span = ((season.end_time - season.start_time).total_seconds()
                    if season.start_time and season.end_time else 0)
            check('season span equals sum of leg durations',
                  abs(span - (86400 + 12 * 3600)) < 60, f'span={span}')

    # 19c. rallycross lap option: per-event laps stored on the leg, shown in preview
    from app.tables import RX_LOCATIONS
    rxloc = next(iter(sorted(RX_LOCATIONS)), None)
    rx_conds = stage_conditions_for_location(rxloc) if rxloc else []
    rx_routes = STAGE_ROUTES.get(rxloc, []) if rxloc else []
    if rxloc and rx_conds and rx_routes:
        r = client.post(f'/club/{club_id}/championship/new', data={
            'num_events': '1', 'num_stages': '2', 'mode': 'multi',
            'physics': ['orig', 'rev', 'sim', 'epm'],
        }, follow_redirects=False)
        rx_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
        rx_form = {
            'events[0][location]': rxloc,
            'events[0][car_class]': qrxclass or '',
            'events[0][duration_days]': '1',
            'events[0][duration_hours]': '0',
            'events[0][duration_mins]': '0',
            'events[0][rx_laps]': '5',
            'action': 'preview',
        }
        for i in range(2):
            rx_form[f'events[0][stages][{i}][route]'] = str(rx_routes[i % len(rx_routes)][0])
            rx_form[f'events[0][stages][{i}][conditions]'] = str(rx_conds[0])
            rx_form[f'events[0][stages][{i}][surface_deg]'] = 'Medium'
            rx_form[f'events[0][stages][{i}][service_area]'] = 'Medium'
        r = client.post(f'/club/{club_id}/championship/{rx_draft}', data=rx_form, follow_redirects=False)
        check('rx championship preview redirect',
              r.status_code == 302 and '/preview' in r.headers.get('Location', ''),
              f"loc={r.headers.get('Location')}")
        r = client.get(f'/club/{club_id}/championship/{rx_draft}/preview')
        check('rx preview shows laps column with value',
              r.status_code == 200 and b'Laps' in r.data and b'>5<' in r.data,
              f'status={r.status_code}')
        r = client.get(f'/club/{club_id}/championship/{rx_draft}')
        check('event editor offers rally + rallycross classes on any track',
              r.status_code == 200
              and (qrxclass or '').encode() in r.data
              and (qclass or '').encode() in r.data,
              f'status={r.status_code}')
        # RX auto-pick: an RX location has exactly one verified route, so the
        # editor pre-selects it even when the stage carries no route yet.
        rx_tid = str(rx_routes[0][0])
        r = client.post(f'/club/{club_id}/championship/{rx_draft}', data={
            'events[0][location]': rxloc,
            'events[0][car_class]': qrxclass or '',
            'events[0][duration_days]': '1',
            'events[0][duration_hours]': '0',
            'events[0][duration_mins]': '0',
            'events[0][stages][0][route]': '',
            'events[0][stages][0][conditions]': str(rx_conds[0]),
            'events[0][stages][0][surface_deg]': 'Medium',
            'events[0][stages][0][service_area]': 'Medium',
            'action': 'save',
        }, follow_redirects=False)
        r = client.get(f'/club/{club_id}/championship/{rx_draft}')
        check('rx editor auto-picks the single route',
              r.status_code == 200 and f'value="{rx_tid}" selected'.encode() in r.data,
              f'status={r.status_code}')
        client.post(f'/club/{club_id}/championship/{rx_draft}', data=rx_form,
                    follow_redirects=False)
        rx_iso = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(time.time() + 3 * 86400))
        r = client.post(f'/club/{club_id}/championship/{rx_draft}/submit', data={
            'start_at': rx_iso,
            'adv_hardcore_damage': '1',
            'adv_unexpected_moments': '1',
            'adv_allow_assists': '1',
        }, follow_redirects=False)
        check('rx championship submit redirects to club detail',
              r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
              f"loc={r.headers.get('Location')}")
        with app.app_context():
            rx_event = (Event.query.filter_by(club_id=club_id)
                        .order_by(Event.start_time.desc()).first())
            rx_legs = json.loads(rx_event.legs_json or '[]') if rx_event else []
            check('rx laps stored on the leg',
                  len(rx_legs) == 1 and rx_legs[0].get('rx_laps') == 5,
                  f"legs={rx_legs}")
            check('rx event stores the rallycross car class',
                  (rx_event.car_class if rx_event else None) == qrxclass
                  and len(rx_legs) == 1 and rx_legs[0].get('car_class') == qrxclass,
                  f"event={rx_event.car_class if rx_event else None} legs={rx_legs}")

    # 19e. new-tyres interlock: a stage without a service area can never hand
    #      out a set — the server forces the flag off even when the form
    #      submits it checked (the UI disables the box too, but the form is
    #      the contract).
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
        'physics': ['orig', 'rev', 'sim', 'epm'],
    }, follow_redirects=False)
    int_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    check('interlock: new draft generated', bool(int_draft), f"loc={r.headers.get('Location')}")
    client.post(f'/club/{club_id}/championship/{int_draft}', data={
        'events[0][location]': qloc or '',
        'events[0][car_class]': qclass or '',
        'events[0][duration_days]': '1',
        'events[0][duration_hours]': '0',
        'events[0][duration_mins]': '0',
        'events[0][stages][0][route]': str(routes[0][0]) if routes else '',
        'events[0][stages][0][conditions]': (
            str(stage_conditions_for_location(qloc)[0]) if routes else ''),
        'events[0][stages][0][surface_deg]': 'Medium',
        'events[0][stages][0][service_area]': 'None',
        'events[0][stages][0][new_tyres]': '1',
        'action': 'save',
    }, follow_redirects=False)
    with app.app_context():
        from app.models import ChampionshipDraft as _CDInt
        _int_dr = _CDInt.query.filter_by(id=int_draft).first()
        _int_events = json.loads(_int_dr.data_json or '{}').get('events', [])
        check('interlock: no-service stage stores new_tyres False even when form says 1',
              bool(_int_events)
              and _int_events[0].get('stages', [{}])[0].get('new_tyres') is False,
              str(_int_events[:1]))
        # And the edit view renders the box unchecked + disabled for that stage.
        _int_html = client.get(f'/club/{club_id}/championship/{int_draft}').data
        _int_cb = re.search(
            r'<input type="checkbox" name="events\[0\]\[stages\]\[0\]\[new_tyres\]"[^>]*>',
            _int_html.decode(errors='replace'))
        check('interlock: edit view disables the new-tyres box on the no-service stage',
              bool(_int_cb) and 'disabled' in _int_cb.group(0)
              and 'checked' not in _int_cb.group(0),
              f"input={_int_cb.group(0) if _int_cb else None}")
    client.post(f'/club/{club_id}/championship/{int_draft}/discard')

    # 19d. scoring system + power stage option: picked on the new screen, shown
    #      in preview, persisted in settings_json
    from app.scoring import codemasters_points
    check('codemasters formula P=8',
          [codemasters_points(8, i) for i in range(1, 9)] == [8, 5, 3, 2, 1, 1, 1, 1], '')
    check('codemasters formula P=4',
          [codemasters_points(4, i) for i in range(1, 5)] == [4, 2, 1, 1], '')
    from app.scoring import championship_points
    # Synthetic 2-rally SEASON championship (3 + 2 stages) — seasons classify
    # each rally separately: A finishes everything, B DNFs rally 1's last
    # stage, C is fastest in rally 1 but DNFs rally 2's final stage. WRC scale
    # + power-stage bonus; a DNF takes its position points like any other
    # finisher: A = 17+4 + 25+5 = 51, B = 15 (p3) + 17+4 = 36,
    # C = 25+5 + 15 (p3) = 45.
    fake_event = {
        'id': 'evt-fake-points', 'type': 'weekly',
        'events': [
            {'location': '', 'car_class': '', 'surface': 'Gravel',
             'duration': {'days': 1, 'hours': 0, 'mins': 0},
             'stages': [{'distance_km': 1.0}] * 3},
            {'location': '', 'car_class': '', 'surface': 'Gravel',
             'duration': {'days': 1, 'hours': 0, 'mins': 0},
             'stages': [{'distance_km': 1.0}] * 2},
        ],
        'settings': {'scoring': 'wrc', 'power_stage': True, 'mode': 'season'},
    }

    def _entry(name, times):
        return {'username': name, 'stages': [
            {'time_ms': t, 'penalties_ms': 0} for t in times]}

    fake_entries = [
        _entry('A', [100000, 100000, 100000, 100000, 100000]),
        _entry('B', [100000, 100000, 0, 100000, 110000]),
        _entry('C', [90000, 90000, 90000, 90000, 0]),
    ]
    check('wrc points: dnf takes position points, power stage bonus on final stage',
          championship_points(fake_event, fake_entries) == {'A': 51, 'B': 36, 'C': 45},
          f"points={championship_points(fake_event, fake_entries)}")
    fake_event['settings'] = {'scoring': 'codemasters', 'power_stage': False,
                              'mode': 'season'}
    # Codemasters, P=3 per rally: p = [3, 2, 1]. Rally 1: C=3, A=2, B(p3)=1;
    # rally 2: A=3, B=2, C(p3)=1. DNFs score their position like finishers —
    # here p3 happens to be the same as the old minimum-1 rule. Totals: A=5, B=3, C=4.
    check('codemasters points: field-size scale, dnf takes position points',
          championship_points(fake_event, fake_entries) == {'A': 5, 'B': 3, 'C': 4},
          f"points={championship_points(fake_event, fake_entries)}")

    # 19d'. DNF close-out scoring: a terminal wreck's stage entry carries a
    #      partial time with race_status != 0. Every TOTAL must score that
    #      stage its bogey ("max stage time"), while per-stage boards keep the
    #      partial — so a fast partial on a DNF'd final stage can neither win
    #      the round nor take the power-stage bonus. (Repro: World Tour Group
    #      B, Scotland leg — 2:16.228 partial on the final stage ranked first
    #      in the round and earned +5.) Location '' has no roster → every
    #      stage scores the short bogey (900000 ms).
    from app.scoring import adjusted_total_ms, entries_filtered_by_physics
    dnf_event = {
        'id': 'evt-fake-dnf', 'type': 'weekly',
        'events': [
            {'location': '', 'car_class': '', 'surface': 'Gravel',
             'duration': {'days': 1, 'hours': 0, 'mins': 0},
             'stages': [{'distance_km': 1.0}] * 3},
        ],
        'settings': {'scoring': 'wrc', 'power_stage': True, 'mode': 'season'},
    }

    def _dstage(t, rs=0, pen=0, physics=None):
        s = {'time_ms': t, 'penalties_ms': pen, 'race_status': rs}
        if physics:
            s['physics'] = physics
        return s

    # X terminals the final stage with a 60 s partial; Y finishes all three.
    dnf_entries = [
        {'username': 'X', 'stages': [_dstage(100000), _dstage(100000),
                                     _dstage(60000, rs=5)]},
        {'username': 'Y', 'stages': [_dstage(120000), _dstage(120000),
                                     _dstage(300000)]},
    ]
    check('dnf partial scores its bogey in the total (not the partial)',
          adjusted_total_ms(dnf_entries[0], [900000] * 3) == 1100000,
          f"total={adjusted_total_ms(dnf_entries[0], [900000] * 3)}")
    check('clean stage keeps real time + penalty',
          adjusted_total_ms({'stages': [_dstage(60000, pen=10000)]}, [900000]) == 70000, '')
    check('dnf partial penalties do not accrue (flat bogey)',
          adjusted_total_ms({'stages': [_dstage(60000, rs=5, pen=10000)]}, [900000]) == 900000, '')
    check('pre-persisted limit-time fill-in (rs!=0) scores the same bogey',
          adjusted_total_ms({'stages': [_dstage(900000, rs=5)]}, [900000]) == 900000, '')
    check('offset slice: dnf at flat idx 2 of a 3-stage entry',
          adjusted_total_ms(dnf_entries[0], [900000] * 2, offset=1) == 1000000,
          f"total={adjusted_total_ms(dnf_entries[0], [900000] * 2, offset=1)}")
    check('dnf final-stage partial can neither win the round nor the power stage',
          championship_points(dnf_event, dnf_entries) == {'X': 17, 'Y': 30},
          f"points={championship_points(dnf_event, dnf_entries)}")
    # Physics scope: a DNF partial under that model is not a matching run —
    # it scores its bogey. Z: rev stage 0 (100 s) + DNF partial on rev stage 1
    # (bogey, NOT the 50 s partial) + unrun stage 2 (bogey) = 1,900,000. W is
    # a clean rev finisher (300 s + 400 s + unrun bogey) = 1,600,000 and must
    # rank ahead of Z — the old code scored Z at 1,050,000 and put him first.
    phys_entries = [
        {'username': 'Z', 'stages': [_dstage(100000, physics='rev'),
                                     _dstage(50000, rs=5, physics='rev')]},
        {'username': 'W', 'stages': [_dstage(300000, physics='rev'),
                                     _dstage(400000, physics='rev')]},
    ]
    phys_ranked = entries_filtered_by_physics(dnf_event, phys_entries, 'rev')
    check('physics filter: dnf partial scores bogey, clean finisher ranks ahead',
          [e['username'] for e in phys_ranked] == ['W', 'Z']
          and phys_ranked[0]['total_time_ms'] == 1600000
          and phys_ranked[1]['total_time_ms'] == 1900000,
          f"ranked={[(e['username'], e['total_time_ms']) for e in phys_ranked]}")
    r = client.get(f'/club/{club_id}/championship/new')
    check('new screen offers scoring systems + power stage',
          r.status_code == 200 and b'name="scoring" value="wrc" checked' in r.data
          and b'name="scoring" value="groupb"' in r.data
          and b'name="scoring" value="codemasters"' in r.data
          and b'name="power_stage"' in r.data, f'status={r.status_code}')
    check('new screen defaults to rally season (listed first) + power stage card',
          b'name="mode" value="season" checked' in r.data
          and r.data.index(b'value="season"') < r.data.index(b'value="multi"')
          and b'The original scoring system, based on amount of drivers in the club' in r.data
          and b'>Power stage points<' in r.data, f'status={r.status_code}')
    check('new screen: numbered event/stage pickers (12 tiles each, 3/5 preselected)',
          r.data.count(b'name="num_events" value=') == 12
          and b'name="num_events" value="3" checked' in r.data
          and r.data.count(b'name="num_stages" value=') == 12
          and b'name="num_stages" value="5" checked' in r.data, f'status={r.status_code}')
    check('new screen offers physics model checkboxes, all checked by default',
          b'name="physics" value="orig" checked' in r.data
          and b'name="physics" value="rev" checked' in r.data
          and b'name="physics" value="sim" checked' in r.data
          and b'name="physics" value="epm" checked' in r.data, f'status={r.status_code}')
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
    }, follow_redirects=False)
    check('zero physics selections rejected (no draft created)',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}/championship/new',
          f"loc={r.headers.get('Location')}")
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
        'scoring': 'codemasters', 'power_stage': '1',
        'physics': ['orig'],
    }, follow_redirects=False)
    check('scoring championship generate redirects to edit',
          r.status_code == 302 and '/championship/' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    sc_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    sc_form = {
        'events[0][location]': qloc or '',
        'events[0][car_class]': qclass or '',
        'events[0][duration_days]': '1',
        'events[0][duration_hours]': '0',
        'events[0][duration_mins]': '0',
        'action': 'preview',
    }
    if routes:
        sc_form['events[0][stages][0][route]'] = str(routes[0][0])
        sc_form['events[0][stages][0][conditions]'] = str(stage_conditions_for_location(qloc)[0])
        sc_form['events[0][stages][0][surface_deg]'] = 'Medium'
        sc_form['events[0][stages][0][service_area]'] = 'Medium'
    r = client.post(f'/club/{club_id}/championship/{sc_draft}', data=sc_form, follow_redirects=False)
    check('scoring championship preview redirect',
          r.status_code == 302 and '/preview' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    r = client.get(f'/club/{club_id}/championship/{sc_draft}/preview')
    check('preview shows codemasters + power stage enabled',
          r.status_code == 200 and b'Codemasters' in r.data
          and b'power stage points enabled' in r.data, f'status={r.status_code}')
    check('preview shows the restricted physics model (Original only)',
          r.status_code == 200 and b'Physics model: <strong>Original</strong>' in r.data,
          f'status={r.status_code}')
    sc_iso = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(time.time() + 5 * 86400))
    r = client.post(f'/club/{club_id}/championship/{sc_draft}/submit', data={
        'start_at': sc_iso,
        'adv_hardcore_damage': '1',
        'adv_unexpected_moments': '1',
        'adv_allow_assists': '1',
    }, follow_redirects=False)
    check('scoring championship submit redirects to club detail',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        sc_event = (Event.query.filter_by(club_id=club_id)
                   .order_by(Event.start_time.desc()).first())
        sc_settings = json.loads(sc_event.settings_json or '{}') if sc_event else {}
        check('scoring system + power stage persisted in settings',
              sc_settings.get('scoring') == 'codemasters'
              and sc_settings.get('power_stage') is True,
              f"settings={sc_settings}")
        check('restricted physics list persisted in settings',
              sc_settings.get('physics') == ['orig'],
              f"settings={sc_settings}")

    # 19f. club/event detail pages: rounds table, standings with points,
    #      per-round classification and stage-by-stage results
    with app.app_context():
        from app.models import Result as _Result, StageRun as _CumRun
        champ = (Event.query.filter_by(club_id=club_id)
                 .order_by(Event.start_time.asc()).first())
        eid2 = champ.id if champ else None
        legs2 = json.loads(champ.legs_json or '[]') if champ else []
        nstages = sum(len(l.get('stages', []) or []) for l in legs2)
        # smokedriver is faster (150s/stage) than secondpilot (200s/stage)
        for name, t in (('smokedriver', 150000), ('secondpilot', 200000)):
            db.session.add(_Result(
                event_id=eid2, username=name, car='Test Car',
                total_time_ms=t * nstages,
                stages_json=json.dumps([{'time_ms': t, 'penalties_ms': 0}] * nstages),
            ))
        db.session.commit()
    if eid2 and nstages:
        r = client.get(f'/club/{club_id}')
        det = r.get_data(as_text=True)
        check('club detail renders events board shell + embedded board state',
              r.status_code == 200
              and 'id="board-state"' in det
              and 'id="champ-selector"' in det
              and 'id="round-strip"' in det
              and 'id="mode-toggle"' in det
              and 'id="stage-bar"' in det
              and 'id="board-body"' in det,
              f'status={r.status_code}')

        m = re.search(r'id="board-state">(.*?)</script>', det, re.S)
        bs = json.loads(m.group(1)) if m else {}
        sels = bs.get('selectors') or []
        from app.class_thumbs import CLASS_THUMB_SLUGS
        from app.locations import THUMB_SLUGS, _slug
        from app import dr2_assets as A

        # Mirror _preview_board_assets: staged DR2 manifest art wins when
        # present, otherwise the legacy resolver's URL stands. The resolvers
        # call url_for, so everything below runs inside a request context.
        with app.test_request_context():
            _l2c = {}
            for _car in A.dr2_all_cars():
                if _car.get('class_label') and _car.get('class_id') is not None:
                    _l2c.setdefault(_car['class_label'], _car['class_id'])

        def _want_thumb(loc):
            return (A.dr2_location_url_by_name(loc)
                    or (f'/static/locations/{_slug(loc)}.png'
                        if _slug(loc) in THUMB_SLUGS else ''))

        def _want_class(label):
            cid = _l2c.get((label or '').strip())
            icon = A.dr2_class_icon(cid, 'small') if cid is not None else ''
            return (icon or (f'/static/classes/{_slug(label)}.png'
                             if _slug(label) in CLASS_THUMB_SLUGS else ''))

        with app.test_request_context():  # dr2_assets resolvers call url_for
            _brounds = (bs.get('board') or {}).get('rounds') or []
            brounds_ok = (all(rd.get('thumb_url') == _want_thumb(rd['location'])
                              and rd.get('class_thumb_url') == _want_class(rd['car_class'])
                              for rd in _brounds)
                          and any(rd.get('thumb_url') for rd in _brounds))
        check('club detail: embedded board state carries round thumbnails',
              brounds_ok, f"board_rounds={(bs.get('board') or {}).get('rounds')}")
        with app.app_context():
            starts = {e.id: e.start_time for e in Event.query.filter_by(club_id=club_id)}
        chrono = [eid for eid, _ in sorted(starts.items(), key=lambda kv: (kv[1] or '', kv[0]))]
        want_names = {eid: f'Championship {i}' for i, eid in enumerate(chrono)}
        got_names = {s['event_id']: s['name'] for s in sels}
        check('club detail: championship numbers chronological from 0 (oldest first)',
              got_names == want_names
              and next((s['name'] for s in sels if s['event_id'] == eid2), '') == 'Championship 0',
              f'got={got_names} want={want_names}')

        from app.results_view import format_ms

        # Cumulative-Overall fixture: one leg with two stages so stage=1's
        # total can be checked against stage=0's.
        from dr2server.tuning import TuningBlob as _TB

        def _blob_b64(spares: int) -> str:
            # A valid 222-byte tuning blob carrying the spare-tyre float at
            # offset 210 — what pre-v0.1.74 clients stored at stage-begin.
            b = _TB.default()
            p = bytearray(b.payload)
            p[210:214] = struct.pack('<f', float(spares))
            return base64.b64encode(
                _TB(version=b.version, uncompressed_size=222,
                    payload=bytes(p)).encode()).decode()

        # Distinctive per-stage comp_damage snapshots (packed uint32 wheel
        # fields, little-endian bytes) so the board's per-set damage mapping
        # is checkable end to end.
        D_CUM0 = {'wheels_wear': 0x40201005, 'wheels_impact': 200, 'springs': 100,
                  'dampers': 200 * 65536, 'brakes': 50 * 256,
                  'bodywork': 90 + 180 * 256,
                  'engine': 0.25, 'clutch': 0.5, 'radiator': 0.0,
                  'exhaust': 0.75, 'lights': 0.0}
        D_CUM1 = {'wheels_wear': 0x80403020, 'springs': 64 * 256,
                  'dampers': 128 * 16777216, 'brakes': 96 + 32 * 256,
                  'bodywork': 220 + 110 * 65536,
                  'engine': 0.9, 'clutch': 0.1, 'radiator': 0.5,
                  'exhaust': 0.25, 'lights': 0.75}
        D_CUM2 = {'wheels_wear': 0x07070707, 'bodywork': 0, 'engine': 1.0}
        cum_routes = routes[:2] if len(routes) >= 2 else (routes * 2)[:2] if routes else []
        cum_conds = stage_conditions_for_location(qloc) if qloc else []
        cum_stages = []
        for i in range(2):
            st = {'surface_deg': 'Medium', 'service_area': 'Medium'}
            if cum_routes:
                st['track_id'] = str(cum_routes[i % len(cum_routes)][0])
            if cum_conds:
                st['conditions_id'] = str(cum_conds[0])
            cum_stages.append(st)
        with app.app_context():
            db.session.add(Event(
                id='evt-smoke-board-cum', name='Smoke Crew', club_id=club_id,
                start_time=utcnow() - timedelta(hours=1),
                end_time=utcnow() + timedelta(days=4),
                settings_json=json.dumps({'mode': 'multi'}),
                legs_json=json.dumps([{
                    'location': qloc or '', 'car_class': qclass or '',
                    'surface': 'Gravel',
                    'duration': {'days': 1, 'hours': 0, 'mins': 0},
                    'stages': cum_stages,
                }]),
                active=True))
            # The Result-level vehicle_id (532) simulates a later leg's car —
            # the board must show the car actually driven in this round (565,
            # from the stage_runs rows), not the Result column.
            for name, t in (('smokedriver', 150000), ('secondpilot', 200000)):
                # smokedriver (v0.1.74+ client) reported spare tyres on both
                # stages; secondpilot (older client) has only the stored tuning
                # blob at stage 0 — the board must decode spares from it — and
                # no begin capture at stage 1 (stays unreported).
                if name == 'smokedriver':
                    # Fitted softs for stage 1, then a spare set of mediums
                    # before stage 2 (tyres_remaining 3 -> 2): the overall
                    # board must show both sets, in order.
                    cum_stages_json = json.dumps([
                        {'time_ms': t, 'penalties_ms': 0, 'spare_tyres': 2,
                         'tyre_compound': 6, 'tyres_remaining': 3},
                        {'time_ms': t, 'penalties_ms': 0, 'spare_tyres': 2,
                         'tyre_compound': 7, 'tyres_remaining': 2}])
                    run_comps = (6, 7)
                else:
                    # Legacy rows without tyres_remaining: the compound change
                    # between stages is the only evidence of a fresh set.
                    cum_stages_json = json.dumps([
                        {'time_ms': t, 'penalties_ms': 0,
                         'tuning_setup_b64': _blob_b64(1), 'tyre_compound': 6},
                        {'time_ms': t, 'penalties_ms': 0, 'tyre_compound': 8}])
                    run_comps = (0, 0)
                db.session.add(_Result(
                    event_id='evt-smoke-board-cum', username=name, car='Test Car',
                    vehicle_id=532, total_time_ms=t * 2,
                    stages_json=cum_stages_json))
                for k in range(2):
                    db.session.add(_CumRun(
                        username=name, event_id='evt-smoke-board-cum',
                        vehicle_id=565, flat_stage_index=k, time_ms=t,
                        player_finished=True, tyre_compound=run_comps[k]))
            from app.models import ClubStageState as _BoardCSS
            # secondpilot has no snapshot for stage 2 — his second set must
            # come back with a null damage dict.
            db.session.add(_BoardCSS(event_id='evt-smoke-board-cum', username='smokedriver',
                                     flat_stage_index=0, comp_damage_json=json.dumps(D_CUM0)))
            db.session.add(_BoardCSS(event_id='evt-smoke-board-cum', username='smokedriver',
                                     flat_stage_index=1, comp_damage_json=json.dumps(D_CUM1)))
            db.session.add(_BoardCSS(event_id='evt-smoke-board-cum', username='secondpilot',
                                     flat_stage_index=0, comp_damage_json=json.dumps(D_CUM2)))
            db.session.commit()

        api = client.get(
            f'/club/{club_id}/event-board?event={eid2}&round=0&mode=overall')
        check('event-board API: overall returns 200 JSON',
              api.status_code == 200 and api.is_json,
              f'status={api.status_code}')
        if api.status_code == 200:
            b = api.get_json() or {}
            rows = b.get('rows') or []
            names = [row['username'] for row in rows]
            check('event-board API: overall ranks smokedriver ahead of secondpilot',
                  'smokedriver' in names and 'secondpilot' in names
                  and names.index('smokedriver') < names.index('secondpilot'),
                  f'names={names}')
            check('event-board API: overall carries rounds + stages bar + times',
                  bool(b.get('rounds')) and bool(b.get('stages_bar'))
                  and all(row.get('time_text') for row in rows),
                  f'keys={sorted(b.keys())}')
            with app.test_request_context():  # dr2_assets resolvers call url_for
                _rounds = b.get('rounds') or []
                rounds_ok = (all(rd.get('thumb_url') == _want_thumb(rd['location'])
                                 and rd.get('class_thumb_url') == _want_class(rd['car_class'])
                                 for rd in _rounds)
                             and any(rd.get('thumb_url') for rd in _rounds)
                             and any(rd.get('class_thumb_url') for rd in _rounds))
            check('event-board API: rounds carry location + class thumbnails',
                  rounds_ok, f"rounds={b.get('rounds')}")
            by_name = {row['username']: row for row in rows}
            check('event-board API: rows carry flag urls, no class label',
                  all('class_label' not in row for row in rows)
                  and by_name.get('smokedriver', {}).get('flag_url') == '/static/flags/sweden-flag.png'
                  and by_name.get('secondpilot', {}).get('flag_url') == '/static/flags/finland-flag.png',
                  f"flags={[(n, r.get('flag_url')) for n, r in by_name.items()]}")
            info = b.get('info') or {}
            check('event-board API: overall info carries stage + surface deg + class + hardcore',
                  info.get('number') == 1 and bool(info.get('surface_deg'))
                  and bool(info.get('car_class'))
                  and isinstance(info.get('hardcore_damage'), bool),
                  f"info={info}")

        api_cum0 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-cum&round=0&mode=overall')
        bcum = api_cum0.get_json() or {}
        by_name0 = {row['username']: row for row in bcum.get('rows') or []}
        check('event-board API: overall stage 1 shows the first stage only',
              api_cum0.status_code == 200
              and by_name0.get('smokedriver', {}).get('time_text') == format_ms(150000)
              and by_name0.get('secondpilot', {}).get('time_text') == format_ms(200000),
              f"rows={[(n, r.get('time_text')) for n, r in by_name0.items()]}")
        api_cum1 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-cum&round=0&mode=overall&stage=1')
        bcum1 = api_cum1.get_json() or {}
        by_name1 = {row['username']: row for row in bcum1.get('rows') or []}
        check('event-board API: overall stage 2 is cumulative (stages 1+2)',
              api_cum1.status_code == 200
              and by_name1.get('smokedriver', {}).get('time_text') == format_ms(300000)
              and by_name1.get('secondpilot', {}).get('time_text') == format_ms(400000),
              f"rows={[(n, r.get('time_text')) for n, r in by_name1.items()]}")
        check('event-board API: overall shows the car driven in the round, not the Result-level one',
              by_name0.get('smokedriver', {}).get('vehicle') == 'Porsche 911 RGT Rally Spec'
              and by_name0.get('secondpilot', {}).get('vehicle') == 'Porsche 911 RGT Rally Spec'
              and by_name1.get('smokedriver', {}).get('vehicle') == 'Porsche 911 RGT Rally Spec'
              and all(r.get('vehicle') != 'Ford Fiesta R2' for r in list(by_name0.values()) + list(by_name1.values())),
               f"cars={[(n, r.get('vehicle')) for n, r in {**by_name0, **by_name1}.items()]}")
        check('event-board API: rows carry a car-page url when the driven vehicle is known',
              by_name0.get('smokedriver', {}).get('car_url') == '/vehicles?vehicle=565'
              and by_name0.get('secondpilot', {}).get('car_url') == '/vehicles?vehicle=565',
              f"urls={[(n, r.get('car_url')) for n, r in {**by_name0, **by_name1}.items()]}")
        check('event-board API: rows carry spare tyre counts, decoded from the stored tuning blob when the client did not report them',
              by_name0.get('smokedriver', {}).get('spares') == 2
              and by_name1.get('smokedriver', {}).get('spares') == 2
              and by_name0.get('secondpilot', {}).get('spares') == 1
              and by_name1.get('secondpilot', {}).get('spares') == 1,
              f"spares={[(n, r.get('spares')) for n, r in {**by_name0, **by_name1}.items()]}")
        check('event-board API: overall tyres = one image per fitted set (initial + each spare change)',
              by_name0.get('smokedriver', {}).get('tyres') == [6]
              and by_name1.get('smokedriver', {}).get('tyres') == [6, 7]
              and by_name0.get('secondpilot', {}).get('tyres') == [6]
              and by_name1.get('secondpilot', {}).get('tyres') == [6, 8],
              f"tyres={[(n, r.get('tyres')) for n, r in {**by_name0, **by_name1}.items()]}")
        # A set fitted at the service before a stage starts with fresh
        # per-tyre state: the start value zeroes wear + impact while the rest
        # of the car keeps its carried-over damage.
        D_CUM0_FRESH = {**D_CUM0, 'wheels_wear': 0, 'wheels_impact': 0}
        D_CUM2_FRESH = {**D_CUM2, 'wheels_wear': 0, 'wheels_impact': 0}
        check("event-board API: overall rows carry per-set tyre_damage (end state at each set's last-used stage + start state from the previous stage, fresh per-tyre state after a set change)",
              by_name0.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_CUM0, 'd0': None}]
              and by_name1.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_CUM0, 'd0': None}, {'s': 1, 'd': D_CUM1, 'd0': D_CUM0_FRESH}]
              and by_name1.get('secondpilot', {}).get('tyre_damage') == [{'s': 0, 'd': D_CUM2, 'd0': None}, {'s': 1, 'd': None, 'd0': D_CUM2_FRESH}],
              f"td={[(n, r.get('tyre_damage')) for n, r in {**by_name0, **by_name1}.items()]}")
        api_cum_s0 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-cum&round=0&mode=stage&stage=0')
        bs0 = {row['username']: row for row in (api_cum_s0.get_json() or {}).get('rows') or []}
        check("event-board API: stage-mode rows carry the selected stage's damage snapshot + previous-stage start state",
              api_cum_s0.status_code == 200
              and bs0.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_CUM0, 'd0': None}]
              and bs0.get('secondpilot', {}).get('tyre_damage') == [{'s': 0, 'd': D_CUM2, 'd0': None}],
              f"rows={[(n, r.get('tyre_damage')) for n, r in bs0.items()]}")
        check("event-board API: stage-mode tyre falls back to the begin-capture compound (legacy rows)",
              bs0.get('smokedriver', {}).get('tyres') == [6]
              and bs0.get('secondpilot', {}).get('tyres') == [6],
              f"rows={[(n, r.get('tyres')) for n, r in bs0.items()]}")
        i_cum = (api_cum_s0.get_json() or {}).get('info') or {}
        check('event-board API: stage info carries track_id for the club-page leaderboard link',
              api_cum_s0.status_code == 200 and i_cum.get('track_id') == str(routes[0][0]),
              f"info={i_cum}")
        api_cum_s1 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-cum&round=0&mode=stage&stage=1')
        bs1 = {row['username']: row for row in (api_cum_s1.get_json() or {}).get('rows') or []}
        check("event-board API: stage mode zeroes the start state's per-tyre fields after a set change",
              api_cum_s1.status_code == 200
              and bs1.get('smokedriver', {}).get('tyre_damage') == [{'s': 1, 'd': D_CUM1, 'd0': D_CUM0_FRESH}]
              and bs1.get('secondpilot', {}).get('tyre_damage') == [{'s': 1, 'd': None, 'd0': D_CUM2_FRESH}],
              f"rows={[(n, r.get('tyre_damage')) for n, r in bs1.items()]}")

        # Combined-multi fixture: two legs x two stages so the board must span
        # the whole event — a flat S1..S4 bar, Overall accumulating across
        # legs, and ONE set of medals for the whole event (not per leg).
        m_routes = routes if len(routes) >= 2 else (routes * 2)[:2] if routes else []
        m_conds = stage_conditions_for_location(qloc) if qloc else []
        m_legs = []
        for li in range(2):
            leg_stages = []
            for i in range(2):
                st = {'surface_deg': 'Medium', 'service_area': 'Medium'}
                if m_routes:
                    st['track_id'] = str(m_routes[(i + li) % len(m_routes)][0])
                if m_conds:
                    st['conditions_id'] = str(m_conds[0])
                leg_stages.append(st)
            m_legs.append({
                'location': qloc or '', 'car_class': qclass or '',
                'surface': 'Gravel',
                'duration': {'days': 1, 'hours': 0, 'mins': 0},
                'stages': leg_stages,
            })
        with app.app_context():
            db.session.add(Event(
                id='evt-smoke-board-multi', name='Smoke Crew', club_id=club_id,
                start_time=utcnow() - timedelta(hours=1),
                end_time=utcnow() + timedelta(days=4),
                settings_json=json.dumps({'mode': 'multi'}),
                legs_json=json.dumps(m_legs),
                active=True))
            # smokedriver finished all four stages cleanly (whole-event finisher).
            # Tyres mimic live multi-location data: softs for leg 1, a fresh set
            # of mediums fitted at the inter-leg service, and tyres_remaining
            # restarting per leg (1 -> 2) so the compound change — not a
            # decrement — is the only refit signal.
            db.session.add(_Result(
                event_id='evt-smoke-board-multi', username='smokedriver', car='Test Car',
                total_time_ms=420000,
                stages_json=json.dumps([
                    {'time_ms': 100000, 'penalties_ms': 0,
                     'tyre_compound': 6, 'tyres_remaining': 1},
                    {'time_ms': 100000, 'penalties_ms': 0,
                     'tyre_compound': 6, 'tyres_remaining': 1},
                    {'time_ms': 110000, 'penalties_ms': 0,
                     'tyre_compound': 7, 'tyres_remaining': 2},
                    {'time_ms': 110000, 'penalties_ms': 0,
                     'tyre_compound': 7, 'tyres_remaining': 2}])))
            # secondpilot only finished leg 1; stage 3 wrecked at its limit
            # (DNF close-out), stage 4 never run — not a clean whole-event finisher.
            db.session.add(_Result(
                event_id='evt-smoke-board-multi', username='secondpilot', car='Test Car',
                total_time_ms=180000,
                stages_json=json.dumps([
                    {'time_ms': 90000, 'penalties_ms': 0},
                    {'time_ms': 90000, 'penalties_ms': 0},
                    {'time_ms': 900000, 'penalties_ms': 0, 'race_status': 5},
                    {},
                ])))
            # Snapshots at the first stage (flat 0) and the LAST stage of each
            # set (flat 1 = softs, flat 3 = mediums) — the combined board must
            # map them to the right set images across the leg boundary.
            D_M0 = {'wheels_wear': 0x01020304, 'engine': 0.25}
            D_M1 = {'wheels_wear': 0x10203040, 'engine': 0.5}
            D_M3 = {'wheels_wear': 0x50607080, 'engine': 1.0, 'lights': 0.25}
            db.session.add(_BoardCSS(event_id='evt-smoke-board-multi', username='smokedriver',
                                     flat_stage_index=0, comp_damage_json=json.dumps(D_M0)))
            db.session.add(_BoardCSS(event_id='evt-smoke-board-multi', username='smokedriver',
                                     flat_stage_index=1, comp_damage_json=json.dumps(D_M1)))
            db.session.add(_BoardCSS(event_id='evt-smoke-board-multi', username='smokedriver',
                                     flat_stage_index=3, comp_damage_json=json.dumps(D_M3)))
            db.session.commit()

        # Season fixture: two rounds x one stage each — a round's first stage
        # must start from zero even though the previous round's last-stage
        # snapshot exists (season rounds are separate in-game events).
        s_legs = []
        for li in range(2):
            st = {'surface_deg': 'Medium', 'service_area': 'Medium'}
            if m_routes:
                st['track_id'] = str(m_routes[li % len(m_routes)][0])
            if m_conds:
                st['conditions_id'] = str(m_conds[0])
            s_legs.append({
                'location': qloc or '', 'car_class': qclass or '',
                'surface': 'Gravel',
                'duration': {'days': 1, 'hours': 0, 'mins': 0},
                'stages': [st],
            })
        with app.app_context():
            db.session.add(Event(
                id='evt-smoke-board-season', name='Smoke Season', club_id=club_id,
                start_time=utcnow() - timedelta(hours=1),
                end_time=utcnow() + timedelta(days=4),
                settings_json=json.dumps({'mode': 'season'}),
                legs_json=json.dumps(s_legs),
                active=True))
            db.session.add(_Result(
                event_id='evt-smoke-board-season', username='smokedriver', car='Test Car',
                total_time_ms=200000,
                stages_json=json.dumps([
                    {'time_ms': 100000, 'penalties_ms': 0, 'tyre_compound': 6},
                    {'time_ms': 100000, 'penalties_ms': 0, 'tyre_compound': 6}])))
            D_S0 = {'wheels_wear': 0x11223344, 'engine': 0.5}
            D_S1 = {'wheels_wear': 0x55667788, 'engine': 1.0, 'lights': 0.25}
            db.session.add(_BoardCSS(event_id='evt-smoke-board-season', username='smokedriver',
                                     flat_stage_index=0, comp_damage_json=json.dumps(D_S0)))
            db.session.add(_BoardCSS(event_id='evt-smoke-board-season', username='smokedriver',
                                     flat_stage_index=1, comp_damage_json=json.dumps(D_S1)))
            db.session.commit()

        api_s0 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-season&round=0&mode=overall&stage=0')
        bs0s = {row['username']: row for row in (api_s0.get_json() or {}).get('rows') or []}
        api_s1 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-season&round=1&mode=overall&stage=0')
        bs1s = {row['username']: row for row in (api_s1.get_json() or {}).get('rows') or []}
        check("event-board API: season overall round-2 first stage starts from zero (not round 1's end state)",
              api_s1.status_code == 200
              and bs0s.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_S0, 'd0': None}]
              and bs1s.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_S1, 'd0': None}],
              f"td={[(n, r.get('tyre_damage')) for n, r in {**bs0s, **bs1s}.items()]}")
        api_ss1 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-season&round=1&mode=stage&stage=0')
        bss1 = {row['username']: row for row in (api_ss1.get_json() or {}).get('rows') or []}
        check("event-board API: season stage mode round-2 first stage starts from zero",
              api_ss1.status_code == 200
              and bss1.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_S1, 'd0': None}],
              f"rows={[(n, r.get('tyre_damage')) for n, r in bss1.items()]}")

        # Deep links from the site leaderboard: a Club-sourced best time links
        # back to this club's board at the producing event + round + stage —
        # season rounds map the flat ordinal onto their local stage, multi
        # events stay on the combined board (round 0, flat index).
        with app.app_context():
            from app.game_api import _upsert_best as _ub
            for eid, flat, track_id in (('evt-smoke-board-multi', 3, '524'),
                                        ('evt-smoke-board-season', 1, '525')):
                sr = _CumRun(username='smokedriver', event_id=eid, vehicle_id=565,
                             flat_stage_index=flat, source_type='club',
                             time_ms=98000, player_finished=True)
                db.session.add(sr)
                db.session.flush()
                _ub('smokedriver', 565, track_id, '26', 97000, run_id=sr.id)
            db.session.commit()

        lb_multi = client.get('/leaderboard?stage=524&car=565')
        check('leaderboard: club best links to the producing club board (multi -> combined stage 4)',
              lb_multi.status_code == 200
              and f'<a class="dr3-chip" href="/club/{club_id}?event=evt-smoke-board-multi&amp;round=0&amp;stage=3">Club</a>' in lb_multi.get_data(as_text=True),
              'missing multi deep link')
        lb_season = client.get('/leaderboard?stage=525&car=565')
        check('leaderboard: club best links to the producing club board (season -> round 2 stage 1)',
              lb_season.status_code == 200
              and f'<a class="dr3-chip" href="/club/{club_id}?event=evt-smoke-board-season&amp;round=1&amp;stage=0">Club</a>' in lb_season.get_data(as_text=True),
              'missing season deep link')

        for url, want_ev, want_round, want_stage in (
                (f'/club/{club_id}?event=evt-smoke-board-multi&round=0&stage=3',
                 'evt-smoke-board-multi', 0, 3),
                (f'/club/{club_id}?event=evt-smoke-board-season&round=1&stage=0',
                 'evt-smoke-board-season', 1, 0)):
            r = client.get(url)
            m = re.search(r'id="board-state">(.*?)</script>', r.get_data(as_text=True), re.S)
            bs = json.loads(m.group(1)) if m else {}
            check(f'club deep link {url.split("?")[1]} lands on the linked board',
                  r.status_code == 200 and m is not None
                  and bs.get('event_id') == want_ev
                  and bs.get('round_index') == want_round
                  and bs.get('stage') == want_stage,
                  f"state={ {k: bs.get(k) for k in ('event_id', 'round_index', 'stage')} }")

        # A club run whose event row is missing (legacy ingest) stays a plain chip.
        lb_legacy = client.get('/leaderboard?stage=636&car=565')
        check('leaderboard: club best without a stored event keeps the plain chip',
              lb_legacy.status_code == 200
              and '<span class="dr3-chip">Club</span>' in lb_legacy.get_data(as_text=True)
              and '<a class="dr3-chip" href="/club/' not in lb_legacy.get_data(as_text=True),
              'expected plain chip only')

        api2 = client.get(
            f'/club/{club_id}/event-board?event={eid2}&round=0&mode=stage&stage=0')
        check('event-board API: stage mode returns info + rows',
              api2.status_code == 200 and (api2.get_json() or {}).get('info'),
              f'status={api2.status_code}')
        if api2.status_code == 200:
            i2 = (api2.get_json() or {}).get('info') or {}
            check('event-board API: stage info carries surface deg + class + hardcore',
                  bool(i2.get('surface_deg')) and bool(i2.get('car_class'))
                  and isinstance(i2.get('hardcore_damage'), bool),
                  f"info={i2}")

        api_m0 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-multi&round=0&mode=overall')
        bm0 = api_m0.get_json() or {}
        check('event-board API: multi board is combined with a flat 4-stage bar',
              api_m0.status_code == 200 and bm0.get('combined') is True
              and [s['label'] for s in bm0.get('stages_bar') or []] == ['S1', 'S2', 'S3', 'S4'],
              f"bar={bm0.get('stages_bar')}")
        by_name_m0 = {row['username']: row for row in bm0.get('rows') or []}
        check('event-board API: combined overall stage 1 shows the first stage only',
              by_name_m0.get('smokedriver', {}).get('time_text') == format_ms(100000)
              and by_name_m0.get('secondpilot', {}).get('time_text') == format_ms(90000),
              f"rows={[(n, r.get('time_text')) for n, r in by_name_m0.items()]}")
        api_m3 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-multi&round=0&mode=overall&stage=3')
        bm3 = api_m3.get_json() or {}
        by_name_m3 = {row['username']: row for row in bm3.get('rows') or []}
        check('event-board API: combined overall accumulates across legs (stages 1-4)',
              api_m3.status_code == 200
              and by_name_m3.get('smokedriver', {}).get('time_text') == format_ms(420000)
              and by_name_m3.get('smokedriver', {}).get('dnf') is False,
              f"rows={[(n, r.get('time_text'), r.get('dnf')) for n, r in by_name_m3.items()]}")
        check('event-board API: combined overall tyres span legs (inter-leg refit via compound change)',
              by_name_m0.get('smokedriver', {}).get('tyres') == [6]
              and by_name_m3.get('smokedriver', {}).get('tyres') == [6, 7]
              and by_name_m3.get('secondpilot', {}).get('tyres') == [],
              f"tyres={[(n, r.get('tyres')) for n, r in {**by_name_m0, **by_name_m3}.items()]}")
        check("event-board API: combined per-set tyre_damage maps to each set's last-used stage (null when unsnapshotted) + previous-stage start state carried over within a set",
              by_name_m0.get('smokedriver', {}).get('tyre_damage') == [{'s': 0, 'd': D_M0, 'd0': None}]
              and by_name_m3.get('smokedriver', {}).get('tyre_damage') == [{'s': 1, 'd': D_M1, 'd0': D_M0}, {'s': 3, 'd': D_M3, 'd0': None}],
              f"td={[(n, r.get('tyre_damage')) for n, r in {**by_name_m0, **by_name_m3}.items()]}")
        check('event-board API: combined info shows the selected stage + its leg location',
              (bm3.get('info') or {}).get('number') == 4
              and (bm3.get('info') or {}).get('location') == (qloc or ''),
              f"info={bm3.get('info')}")
        api_m2 = client.get(
            f'/club/{club_id}/event-board?event=evt-smoke-board-multi&round=0&mode=stage&stage=2')
        bm2 = api_m2.get_json() or {}
        rows_m2 = {r['username']: r for r in bm2.get('rows') or []}
        check('event-board API: combined stage mode shows the selected leg stage (flat 2)',
              api_m2.status_code == 200 and (bm2.get('info') or {}).get('number') == 3
              and rows_m2.get('smokedriver', {}).get('time_text') == format_ms(110000)
              and rows_m2.get('smokedriver', {}).get('dnf') is False,
              f"info={bm2.get('info')} rows={[(r.get('username'), r.get('time_text')) for r in bm2.get('rows') or []]}")
        check("event-board API: combined stage mode zeroes the start state's per-tyre fields at the inter-leg refit (compound change)",
              rows_m2.get('smokedriver', {}).get('tyre_damage') == [{'s': 2, 'd': None, 'd0': {**D_M1, 'wheels_wear': 0, 'wheels_impact': 0}}],
              f"rows={[(r.get('username'), r.get('tyre_damage')) for r in bm2.get('rows') or []]}")

        api3 = client.get(
            f'/club/{club_id}/event-board?event=evt-doesnotexist&round=0&mode=overall')
        check('event-board API: unknown event id rejected',
              api3.status_code == 404, f'status={api3.status_code}')

        # Season boards stay per-round (not combined).
        if season is not None:
            api_s = client.get(
                f'/club/{club_id}/event-board?event={season.id}&round=0&mode=overall')
            bs = api_s.get_json() or {}
            check('event-board API: season board stays per-round (not combined)',
                  api_s.status_code == 200 and bs.get('combined') is False
                  and [s['label'] for s in bs.get('stages_bar') or []] == ['S1'],
                  f"bar={bs.get('stages_bar')}")

        # Whole-event medals: one set per multi event; a DNF takes up its
        # classification position and still earns the medal.
        from app.results_view import club_podium_counts
        from app.events import get_event as _get_ev, entries_for_event as _entries_for
        with app.app_context():
            m_ev = _get_ev('evt-smoke-board-multi')
            med = club_podium_counts([(m_ev, _entries_for('evt-smoke-board-multi'))]) \
                if m_ev else {}
        check('club medals: multi event awards one whole-event set (DNFs keep their podium spot)',
              med.get('smokedriver') == {'gold': 1, 'silver': 0, 'bronze': 0}
              and med.get('secondpilot') == {'gold': 0, 'silver': 1, 'bronze': 0},
              f"medals={med}")
        api_mst = client.get(
            f'/club/{club_id}/championship-standings?event=evt-smoke-board-multi')
        m_st = api_mst.get_json() or {}
        m_st_by_name = {row['username']: row for row in m_st.get('rows') or []}
        check('championship-standings API: multi event scores ONE whole-event round, not per location',
              api_mst.status_code == 200
              and len(m_st.get('rounds') or []) == 1
              and (m_st.get('rounds') or [{}])[0].get('label') == 'R1'
              and m_st_by_name.get('smokedriver', {}).get('total') == 25
              # secondpilot DNFs the event but still takes its p2 position points.
              and m_st_by_name.get('secondpilot', {}).get('total') == 17,
              f"status={api_mst.status_code} rounds={m_st.get('rounds')} "
              f"rows={[(n, r.get('total')) for n, r in m_st_by_name.items()]}")

        mem = det[det.index('id="tab-members"'):]
        check('members tab: Gold/Silver/Bronze columns populated from clean finishes',
              '<th class="num">Gold</th><th class="num">Silver</th><th class="num">Bronze</th>' in mem
              and '<td class="num "' in mem      # at least one earned (non-dim) medal cell
              and '<td class="num dim">' in mem,  # unearned medals dimmed
              '')
        r = client.get(f'/event/{eid2}')
        check('old event page removed: GET /event/<id> -> 404',
              r.status_code == 404, f'status={r.status_code}')
        api_st = client.get(f'/club/{club_id}/championship-standings?event={eid2}')
        st = api_st.get_json() or {}
        st_by_name = {row['username']: row for row in st.get('rows') or []}
        check('championship-standings API: per-round cells + total, faster driver on top',
              api_st.status_code == 200
              and len(st.get('rounds') or []) == len(legs2)
              and [rw['username'] for rw in st.get('rows') or []][:1] == ['smokedriver']
              and st_by_name.get('smokedriver', {}).get('total', 0) > st_by_name.get('secondpilot', {}).get('total', 0)
              and all(len(rw.get('cells') or []) == len(legs2) for rw in st.get('rows') or []),
              f"status={api_st.status_code} rounds={len(st.get('rounds') or [])} rows={[(rw.get('username'), rw.get('total')) for rw in st.get('rows') or []]}")
        m_st = re.search(r'id="board-state">(.*?)</script>', det, re.S)
        bs_st = json.loads(m_st.group(1)) if m_st else {}
        check('club detail: embedded board state carries championship standings',
              'id="standings-table"' in det
              and isinstance(bs_st.get('standings'), dict)
              and (bs_st.get('standings') or {}).get('rows') is not None,
              f"event_id={bs_st.get('event_id')} key_present={'standings' in bs_st} standings={str(bs_st.get('standings'))[:200]}")

    # 19e. Car classes: any confirmed class is valid on any track type
    #      (rally + RX classes both selectable everywhere).  Multi-Location
    #      Rally: one class across all events (car state carries over).
    #      Rally Season: each rally may use its own class.
    from app.tables import validate_championship, CHAMP_MODE_SEASON
    check('all rx class labels resolve to confirmed ids',
          all(vehicle_class_id_for_label(c) in CONFIRMED_VEHICLE_CLASS_IDS
              for c in RX_CAR_CLASSES), f"classes={list(RX_CAR_CLASSES)}")

    def _cev(loc, cls):
        conds = stage_conditions_for_location(loc)
        rts = STAGE_ROUTES.get(loc, [])
        return {'location': loc, 'car_class': cls,
                'duration': {'days': 1, 'hours': 0, 'mins': 0},
                'rx_laps': None,
                'stages': [{'track_id': rts[0][0] if rts else None,
                            'conditions_id': conds[0] if conds else None,
                            'surface_deg': 'Medium', 'service_area': 'Medium'}]}

    def _class_errors(evs, mode=None):
        if mode is None:
            return [e for e in validate_championship(evs) if 'vehicle class' in e]
        return [e for e in validate_championship(evs, mode=mode) if 'vehicle class' in e]

    errs = _class_errors([_cev(rxloc, qrxclass)])
    check('rx event + rx class passes validation', not errs, str(errs))
    errs = _class_errors([_cev(rxloc, qclass)])
    check('rx event + rally class allowed', not errs, str(errs))
    errs = _class_errors([_cev(qloc, qrxclass)])
    check('rally event + rx class allowed', not errs, str(errs))
    # Multi-Location Rally: one class across all events (shared car state)
    errs = _class_errors([_cev(qloc, qclass), _cev(rxloc, qrxclass)], 'multi')
    check('multi rally: different classes rejected',
          any('same vehicle class' in e for e in errs), str(errs))
    other_rx = next((c for c in RX_CAR_CLASSES if c != qrxclass), None)
    if other_rx:
        errs = _class_errors([_cev(rxloc, qrxclass), _cev(rxloc, other_rx)], 'multi')
        check('multi rally: two rx events with different classes rejected',
              any('same vehicle class' in e for e in errs), str(errs))
    other_rally = next((c for c in CAR_CLASSES if c != qclass), None)
    if other_rally:
        errs = _class_errors([_cev(qloc, qclass), _cev(qloc, other_rally)], 'multi')
        check('multi rally: two rally events with different classes rejected',
              any('same vehicle class' in e for e in errs), str(errs))
    # Rally Season: each rally may use its own class
    if other_rx:
        check('season: mixed disciplines with different classes allowed',
              not _class_errors([_cev(qloc, qclass), _cev(rxloc, other_rx)], CHAMP_MODE_SEASON),
              str(_class_errors([_cev(qloc, qclass), _cev(rxloc, other_rx)], CHAMP_MODE_SEASON)))
    if other_rally:
        check('season: two rally events with different classes allowed',
              not _class_errors([_cev(qloc, qclass), _cev(qloc, other_rally)], CHAMP_MODE_SEASON),
              str(_class_errors([_cev(qloc, qclass), _cev(qloc, other_rally)], CHAMP_MODE_SEASON)))

    # 19g. draft management (#45): load-previous / load-draft / save-permanent
    from app.models import ChampionshipDraft as _CD
    with app.app_context():
        latest = (Event.query.filter_by(club_id=club_id)
                  .order_by(Event.start_time.desc()).first())
        latest_legs = json.loads(latest.legs_json or '[]') if latest else []
        latest_settings = json.loads(latest.settings_json or '{}') if latest else {}
    r = client.post(f'/club/{club_id}/championship/load-previous', follow_redirects=False)
    check('load-previous redirects to a fresh draft editor',
          r.status_code == 302 and '/championship/' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    prev_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    known_drafts = [v for k, v in locals().items()
                    if k.endswith('_draft') and isinstance(v, str) and v != prev_draft]
    check('load-previous created a new draft (not an existing one)',
          prev_draft.startswith('champ-draft-') and prev_draft not in known_drafts,
          f"prev_draft={prev_draft} known={known_drafts}")
    r = client.get(f'/club/{club_id}/championship/{prev_draft}')
    check('loaded draft editor renders', r.status_code == 200, f'status={r.status_code}')
    with app.app_context():
        pd = db.session.get(_CD, prev_draft)
        pdata = json.loads(pd.data_json or '{}') if pd else {}
        plegs = pdata.get('events') or []
        check('loaded draft mirrors the latest championship (mode/scoring/first leg)',
              pd is not None and pd.permanent is False
              and pdata.get('mode') == latest_settings.get('mode', 'multi')
              and pdata.get('settings', {}).get('scoring') == latest_settings.get('scoring', 'wrc')
              and len(plegs) == len(latest_legs)
              and (not plegs or not latest_legs
                   or plegs[0].get('location') == latest_legs[0].get('location')),
              f"pdata={json.dumps(pdata)[:300]}")
        check('loaded draft has a blank start (owner picks a new window)',
              pdata.get('start_at') == '', f"start_at={pdata.get('start_at')!r}")
    r = client.post(f'/club/{club_id}/championship/{prev_draft}/save-permanent', follow_redirects=False)
    check('save-permanent redirects back to preview',
          r.status_code == 302 and '/preview' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        pd = db.session.get(_CD, prev_draft)
        check('draft marked permanent', pd is not None and pd.permanent is True, '')
    r = client.get(f'/club/{club_id}/championship/{prev_draft}/preview')
    check('preview shows the permanent state',
          r.status_code == 200 and b'Permanent draft' in r.data, f'status={r.status_code}')
    r = client.get(f'/club/{club_id}')
    detail_html = r.get_data(as_text=True)
    check('club detail lists the user\'s draft (permanent marked)',
          r.status_code == 200 and f'value="{prev_draft}"' in detail_html
          and '— permanent' in detail_html, f'status={r.status_code}')
    check('draft select sits under the Load from Draft button',
          b'>Load from Draft<' in r.data and b'name="draft_id"' in r.data
          and r.data.index(b'>Load from Draft<') < r.data.index(b'name="draft_id"'),
          f'status={r.status_code}')
    r = client.post(f'/club/{club_id}/championship/load-draft',
                    data={'draft_id': prev_draft}, follow_redirects=False)
    check('load-draft resumes the picked draft editor',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/').endswith(prev_draft),
          f"loc={r.headers.get('Location')}")
    r = client.post(f'/club/{club_id}/championship/load-draft',
                    data={'draft_id': 'champ-draft-deadbeef'}, follow_redirects=False)
    check('load-draft rejects a foreign draft id',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")

    # Permanent drafts survive submit (reusable templates) — fresh one-shot
    # flow: generate -> fill -> save-permanent -> submit -> still there.
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
        'physics': ['orig', 'rev', 'sim', 'epm'],
    }, follow_redirects=False)
    perm_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    perm_form = {
        'events[0][location]': qloc or '',
        'events[0][car_class]': qclass or '',
        'events[0][duration_days]': '1',
        'events[0][duration_hours]': '0',
        'events[0][duration_mins]': '0',
        'action': 'preview',
    }
    if routes:
        perm_form['events[0][stages][0][route]'] = str(routes[0][0])
        perm_form['events[0][stages][0][conditions]'] = str(stage_conditions_for_location(qloc)[0])
        perm_form['events[0][stages][0][surface_deg]'] = 'Medium'
        perm_form['events[0][stages][0][service_area]'] = 'Medium'
    client.post(f'/club/{club_id}/championship/{perm_draft}', data=perm_form, follow_redirects=False)
    r = client.post(f'/club/{club_id}/championship/{perm_draft}/save-permanent', follow_redirects=False)
    check('fresh draft saved as permanent', r.status_code == 302, f'status={r.status_code}')
    perm_iso = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(time.time() + 6 * 86400))
    r = client.post(f'/club/{club_id}/championship/{perm_draft}/submit', data={
        'start_at': perm_iso,
        'adv_hardcore_damage': '1',
    }, follow_redirects=False)
    check('permanent draft submit redirects to club detail',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        pd = db.session.get(_CD, perm_draft)
        check('permanent draft survives submit (reusable template)',
              pd is not None and pd.permanent is True, '')
    r = client.post(f'/club/{club_id}/championship/{perm_draft}/discard', follow_redirects=False)
    with app.app_context():
        check('permanent draft discard still deletes it', db.session.get(_CD, perm_draft) is None, '')

    # Load-previous guard: a club without championships gets the greyed button
    # and an error flash instead of a redirect into a phantom editor.
    r = client.post('/clubs', data={
        'name': 'Draft Lab', 'description': '',
        'visibility': 'public', 'join_policy': 'open',
    }, follow_redirects=False)
    check('draft lab club created', r.status_code == 302, f'status={r.status_code}')
    lab_id = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    r = client.get(f'/club/{lab_id}')
    check('load-previous greyed out without a championship',
          r.status_code == 200
          and b'disabled title="This club has no championship to load yet"' in r.data,
          f'status={r.status_code}')
    check('championship actions row: Create New / Load Previous / Load from Draft',
          b'class="champ-actions"' in r.data
          and b'>Create New<' in r.data
          and b'>Load Previous<' in r.data
          and b'>Load from Draft<' in r.data,
          f'status={r.status_code}')
    r = client.post(f'/club/{lab_id}/championship/load-previous', follow_redirects=True)
    check('load-previous on an empty club flashes an error',
          r.status_code == 200 and b'no championship to load' in r.data, f'status={r.status_code}')

    # Cross-club draft loading (#45 follow-up): a user's drafts are available
    # from every club they admin; loading one made in another club clones it.
    r = client.get(f'/club/{lab_id}')
    lab_html = r.get_data(as_text=True)
    check('drafts from other clubs are listed with their source',
          r.status_code == 200 and f'value="{prev_draft}"' in lab_html
          and '— from Smoke Crew' in lab_html, f'status={r.status_code}')
    r = client.post(f'/club/{lab_id}/championship/load-draft',
                    data={'draft_id': prev_draft}, follow_redirects=False)
    clone_loc = r.headers.get('Location', '')
    clone_id = clone_loc.rstrip('/').split('/')[-1]
    check('cross-club load-draft creates a clone in the target club',
          r.status_code == 302 and clone_id.startswith('champ-draft-')
          and clone_id != prev_draft, f"loc={clone_loc}")
    with app.app_context():
        src = db.session.get(_CD, prev_draft)
        dst = db.session.get(_CD, clone_id)
        check('clone targets the new club, original draft untouched',
              dst is not None and dst.club_id == lab_id
              and dst.owner == 'smokedriver' and dst.permanent is False
              and src is not None and src.club_id == club_id
              and json.loads(dst.data_json or '{}') == json.loads(src.data_json or '{}'),
              '')
    r = client.get(f'/club/{lab_id}/championship/{clone_id}')
    check('cloned draft editor renders in the target club',
          r.status_code == 200, f'status={r.status_code}')

    # 20. delete the championships — every one carries a club_stage_states row
    #     first: that table FKs events.id without cascade, so MySQL rejects the
    #     event delete unless the states go with it (SQLite never enforces this).
    from app.models import ClubStageState as _CSS
    with app.app_context():
        champ_ids = [e.id for e in Event.query.filter_by(club_id=club_id).all()]
        for eid in champ_ids:
            if _CSS.query.filter_by(event_id=eid).count() == 0:
                db.session.add(_CSS(event_id=eid, username='smokedriver', flat_stage_index=0,
                                    comp_damage_json=json.dumps({'wheels_wear': [1, 1, 1, 1]})))
        db.session.commit()
    for eid in champ_ids:
        r = client.get(f'/club/{club_id}/championship/{eid}/delete')
        check(f'championship delete confirm renders ({eid})', r.status_code == 200, f'status={r.status_code}')
        r = client.post(f'/clubs/{club_id}/championship/{eid}/delete', follow_redirects=False)
        with app.app_context():
            check(f'championship deleted ({eid})', db.session.get(Event, eid) is None, '')
            check(f'stage states deleted with championship ({eid})',
                  _CSS.query.filter_by(event_id=eid).count() == 0, '')

    # 21. discard a fresh draft
    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1',
        'physics': ['orig'],
    }, follow_redirects=False)
    disc_draft = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    r = client.post(f'/club/{club_id}/championship/{disc_draft}/discard', follow_redirects=False)
    check('draft discard redirects to club detail',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"status={r.status_code} loc={r.headers.get('Location')}")

    # 21b. club list ordering: soonest-expiring championship first
    for cname in ('Order Alpha', 'Order Beta', 'Order Season'):
        r = client.post('/clubs', data={
            'name': cname, 'description': '',
            'visibility': 'public', 'join_policy': 'open',
        }, follow_redirects=False)
        check(f'ordering fixture club created ({cname})', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        from datetime import timedelta as _td
        from app.models import utcnow as _utcnow
        now = _utcnow()
        alpha = Club.query.filter_by(name='Order Alpha').first()
        beta = Club.query.filter_by(name='Order Beta').first()
        season = Club.query.filter_by(name='Order Season').first()
        # Stages on the two single-window events give the dashboard Drivers
        # column a real scope to count against.  Alpha carries the real
        # Multi-Location shape: top-level location/stages hold the FIRST leg
        # (what the old dashboard code wrongly displayed) while legs_json holds
        # every round — the Location column must list all venues.
        db.session.add(Event(id='evt-smoke-alpha', name='Order Alpha', club_id=alpha.id,
                              start_time=now - _td(hours=1), end_time=now + _td(days=5),
                              location='Loc A',
                              settings_json=json.dumps({'mode': 'multi'}),
                              stages_json=json.dumps([{'id': 'sa1', 'name': 'Stage A'}]),
                              legs_json=json.dumps([
                                  {'location': 'Loc A', 'car_class': '',
                                   'stages': [{'id': 'sa1', 'name': 'Stage A'}]},
                                  {'location': 'Loc B', 'car_class': '',
                                   'stages': [{'id': 'sa2', 'name': 'Stage B'}]}]),
                              active=True))
        db.session.add(Event(id='evt-smoke-beta', name='Order Beta', club_id=beta.id,
                             start_time=now - _td(hours=1), end_time=now + _td(hours=2),
                             stages_json=json.dumps([{'id': 'sb1', 'name': 'Stage B'},
                                                     {'id': 'sb2', 'name': 'Stage C'}]),
                             active=True))
        # Rally Season: three back-to-back 4-day legs, already in round 2. The
        # stored end_time is the LAST leg's end (+6d23h) but the current leg
        # ends in +2d23h, so ordering must use the current leg — it sorts
        # before Alpha (+5d). Top-level location/car_class still hold round 1
        # (the stale values a first-leg-only dashboard would display).
        season_legs = [
            {'name': f'Round {i + 1}', 'location': f'Loc {i + 1}',
             'car_class': f'class_{i + 1}',
             'stages': [{'id': f's{i}a', 'name': f'Stage A {i + 1}'},
                        {'id': f's{i}b', 'name': f'Stage B {i + 1}'}],
             'duration': {'days': 4, 'hours': 0, 'mins': 0}}
            for i in range(3)
        ]
        db.session.add(Event(id='evt-smoke-season', name='Order Season', club_id=season.id,
                              start_time=now - _td(days=5, hours=1), end_time=now + _td(days=6, hours=23),
                              location='Loc 1', car_class='class_1',
                              settings_json=json.dumps({'mode': 'season'}),
                              legs_json=json.dumps(season_legs), active=True))
        # Drivers-column fixture: a second member.  On Alpha smokedriver has a
        # genuine finish + a terminal DNF marker (all closed -> green, and the
        # DNF must NOT block "done"); on Beta smokedriver is mid-leg (yellow);
        # Season stays untouched (red).
        from app.clubs import add_member as _add_member
        from app.models import Result as _Result21
        other = User.query.filter(User.username != 'smokedriver').first()
        if other is not None:
            _add_member(alpha, other)
            db.session.add(_Result21(event_id='evt-smoke-alpha',
                                     username=other.username, total_time_ms=61000,
                                     stages_json=json.dumps(
                                         [{'time_ms': 61000}])))
        db.session.add(_Result21(event_id='evt-smoke-alpha', username='smokedriver',
                                 total_time_ms=960000,
                                 stages_json=json.dumps([{'time_ms': 60000},
                                                         {'time_ms': 900000,
                                                          'race_status': 5,
                                                          # Game-flow close-out (not a cron DNF) — the
                                                          # home terminal-damage card's source.
                                                          'submitted_at': now.isoformat()}])))
        db.session.add(_Result21(event_id='evt-smoke-beta', username='smokedriver',
                                 total_time_ms=45000,
                                 stages_json=json.dumps([{'time_ms': 45000}])))
        # My-clubs panel fixture: both clubs are owned by the OTHER user —
        # smokedriver is a plain member of 'Order Plain' (must NOT appear on
        # the dashboard) and a promoted admin of 'Order Managed' (must appear).
        from app.clubs import set_club_admins as _set_admins
        if other is not None:
            sd = User.query.filter_by(username='smokedriver').first()
            plain = Club(id='club-order-plain', name='Order Plain', description='',
                         visibility='public', join_policy='open', created_by=other.id)
            managed = Club(id='club-order-managed', name='Order Managed', description='',
                           visibility='public', join_policy='open', created_by=other.id)
            db.session.add_all([plain, managed])
            db.session.flush()
            _add_member(plain, sd)
            _add_member(managed, sd)
            _set_admins(managed, ['smokedriver'])
        db.session.commit()
        order_club_ids = [alpha.id, beta.id, season.id]
    # Season medals: one set per round; a DNF takes up its classification
    # position and still earns the medal. Synthetic entries — the stored
    # season event stays untouched for the drivers-column fixture above.
    from app.results_view import club_podium_counts as _pc
    from app.events import get_event as _gev
    with app.app_context():
        s_ev = _gev('evt-smoke-season')
        s_med = _pc([(s_ev, [
            {'username': 'smokedriver',
             'stages': [{'time_ms': 60000, 'penalties_ms': 0},
                        {'time_ms': 900000, 'penalties_ms': 0, 'race_status': 5},
                        {'time_ms': 70000, 'penalties_ms': 0}]},
            {'username': 'secondpilot',
             'stages': [{'time_ms': 61000, 'penalties_ms': 0},
                        {'time_ms': 62000, 'penalties_ms': 0},
                        {'time_ms': 71000, 'penalties_ms': 0},
                        {},
                        {'time_ms': 80000, 'penalties_ms': 0}]},
            {'username': 'thirdgear',
             'stages': [{'time_ms': 65000, 'penalties_ms': 0},
                        {'time_ms': 900000, 'penalties_ms': 0, 'race_status': 4}]},
        ])]) if s_ev else {}
    check('club medals: season rounds award per-round sets (DNFs keep their podium spot)',
          s_med.get('smokedriver') == {'gold': 1, 'silver': 1, 'bronze': 0}
          and s_med.get('secondpilot') == {'gold': 2, 'silver': 1, 'bronze': 0}
          and s_med.get('thirdgear') == {'gold': 0, 'silver': 0, 'bronze': 1},
          f"medals={s_med}")
    r = client.get('/clubs')
    html = r.get_data(as_text=True)
    check('club list renders with ordering fixtures', r.status_code == 200, f'status={r.status_code}')
    import re as _re
    cards = _re.findall(r'dr3-title-link" href="/club/[^"]+">([^<]+)<', html)
    check('soonest-expiring club listed first (season by current leg)',
          all(n in cards for n in ('Order Alpha', 'Order Beta', 'Order Season'))
          and cards.index('Order Beta') < cards.index('Order Season') < cards.index('Order Alpha'),
          str(cards))
    check('live chip shows countdown on club card', 'Live — ends in' in html)
    s_pos = html.find('>Order Season<')
    season_card = html[s_pos:s_pos + 600] if s_pos >= 0 else ''
    # Render happens seconds after the fixture `now`, so +2d23h shows as "2d 22h".
    # Match the chip's own countdown text, not the whole window — that also holds
    # href="/clubs/<random-hex id>", which can contain '6d' by chance (flaky).
    _m = _re.search(r'Live — ends in ([^<]+)</span>', season_card)
    _chip = _m.group(1) if _m else ''
    check('season card counts down to current leg end, not last leg end',
          _chip.startswith('2d 2'), f'chip={_chip!r} card={season_card[:400]}')

    # 21e. club list: filters + join/leave buttons + membership tint
    with app.app_context():
        now = _utcnow()
        other = User.query.filter(User.username != 'smokedriver').first()
        check('filter fixture: a second user exists', other is not None)
        owner_id = other.id if other else user.id
        fr = Club(id='club-filter-rally', name='Filter Rally', description='',
                  visibility='public', join_policy='open', created_by=owner_id)
        fs = Club(id='club-filter-season', name='Filter Season', description='',
                  visibility='public', join_policy='approval', created_by=owner_id)
        fe = Club(id='club-filter-empty', name='Filter Empty', description='',
                  visibility='public', join_policy='open', created_by=owner_id)
        db.session.add_all([fr, fs, fe])
        db.session.add(Event(id='evt-filter-rally', name='Filter Rally', club_id=fr.id,
                             start_time=now - _td(hours=1), end_time=now + _td(days=3),
                             settings_json=json.dumps({
                                 'mode': 'multi', 'hardcore_damage': False,
                                 'force_cockpit_camera': False, 'allow_assists': True}),
                             legs_json=json.dumps([
                                 {'location': 'Monte Carlo', 'car_class': 'Group A',
                                  'duration': {'days': 3, 'hours': 0, 'mins': 0},
                                  'stages': [{'track_id': 1, 'conditions_id': 1}]}]),
                             active=True))
        db.session.add(Event(id='evt-filter-season', name='Filter Season', club_id=fs.id,
                             start_time=now - _td(hours=1), end_time=now + _td(days=2, hours=23),
                             settings_json=json.dumps({
                                 'mode': 'season', 'hardcore_damage': True,
                                 'force_cockpit_camera': True, 'allow_assists': False}),
                             legs_json=json.dumps([
                                 {'location': 'Spain', 'car_class': 'Rally GT',
                                  'duration': {'days': 1, 'hours': 0, 'mins': 0},
                                  'stages': [{'track_id': 2, 'conditions_id': 1}]},
                                 {'location': 'Hell', 'car_class': 'Group B (4WD)',
                                  'duration': {'days': 1, 'hours': 0, 'mins': 0},
                                  'stages': [{'track_id': 3, 'conditions_id': 1}]}]),
                             active=True))
        db.session.commit()
        # Ids must be read before the context ends (attributes expire on commit).
        fr_id, fs_id, fe_id = fr.id, fs.id, fe.id
        alpha_row = Club.query.filter_by(name='Order Alpha').first()
        alpha_id = alpha_row.id if alpha_row else ''

    def _card(html_text, cid):
        pos = html_text.find(f'href="/club/{cid}"')
        if pos < 0:
            return ''
        start = html_text.rfind('<div class="dr3-card club-card', 0, pos)
        return html_text[start:start + 900]

    # Drivetrain data is user-supplied (tables.CLASS_DRIVETRAINS); the test
    # registers its own fixture entries and restores them afterwards.
    from app import tables as _tables
    saved_dt = dict(_tables.CLASS_DRIVETRAINS)
    _tables.CLASS_DRIVETRAINS['Group A'] = frozenset({'4WD'})
    _tables.CLASS_DRIVETRAINS['Rally GT'] = frozenset({'RWD'})

    r = client.get('/clubs')
    html = r.get_data(as_text=True)
    check('create-club panel is a collapsed details block',
          '<details class="dr3-panel dr3-createclub">' in html and 'Create a club' in html)
    check('club list has filter controls',
          all(f'name="{n}"' in html for n in ('active', 'hardcore', 'cameras',
                                              'assists', 'drivetrain', 'mode')))
    check('non-member cards tinted red with Join button',
          'club-card out' in _card(html, fr_id)
          and f'action="/clubs/{fr_id}/join"' in _card(html, fr_id))
    check('owner cards tinted green without join/leave buttons',
          'club-card in' in html and f'action="/clubs/{alpha_id}/join"' not in html)
    check('approval-policy club offers Request to join',
          'Request to join' in _card(html, fs_id))

    r = client.get('/clubs?active=1')
    html = r.get_data(as_text=True)
    check('active-only filter hides eventless clubs',
          f'/club/{fe_id}' not in html and f'/club/{fr_id}' in html)

    r = client.get('/clubs?drivetrain=4wd')
    html = r.get_data(as_text=True)
    check('drivetrain filter matches the active leg class (4WD)',
          f'/club/{fr_id}' in html and f'/club/{fs_id}' not in html)

    r = client.get('/clubs?mode=season')
    html = r.get_data(as_text=True)
    check('mode filter isolates Rally Seasons',
          f'/club/{fs_id}' in html and f'/club/{fr_id}' not in html)

    r = client.get('/clubs?hardcore=off&cameras=on&assists=on')
    html = r.get_data(as_text=True)
    check('settings filters match the live championship',
          f'/club/{fr_id}' in html and f'/club/{fs_id}' not in html)

    r = client.post(f'/clubs/{fr_id}/join', data={'next': '/clubs?active=1'},
                    follow_redirects=False)
    check('join from list redirects back to the filtered list',
          r.status_code == 302 and r.headers.get('Location') == '/clubs?active=1',
          f"loc={r.headers.get('Location')}")
    r = client.get('/clubs?active=1')
    html = r.get_data(as_text=True)
    check('joined club tinted green with Leave button',
          'club-card in' in _card(html, fr_id)
          and f'action="/clubs/{fr_id}/leave"' in _card(html, fr_id))

    r = client.post(f'/clubs/{fr_id}/leave', data={'next': '/clubs'},
                    follow_redirects=False)
    check('leave from list redirects back to the list',
          r.status_code == 302 and r.headers.get('Location') == '/clubs',
          f"loc={r.headers.get('Location')}")
    r = client.get('/clubs')
    html = r.get_data(as_text=True)
    check('left club tinted red with Join button again',
          'club-card out' in _card(html, fr_id)
          and f'action="/clubs/{fr_id}/join"' in _card(html, fr_id))

    _tables.CLASS_DRIVETRAINS.clear()
    _tables.CLASS_DRIVETRAINS.update(saved_dt)

    # 21c. in-game club list uses the same ordering (bug #15)
    r = client.get('/api/game/clubs', headers=headers)
    j = r.get_json() or {}
    game_names = [c.get('name') for c in j.get('clubs', [])]
    check('game clubs ordered by soonest-ending championship (season by current leg)',
          j.get('ok') is True
          and all(n in game_names for n in ('Order Alpha', 'Order Beta', 'Order Season'))
          and game_names.index('Order Beta') < game_names.index('Order Season')
          < game_names.index('Order Alpha'), str(game_names))

    # 21c-ents. LO club-info footer: every event dict carries the precomputed
    # NumEntrants counts (distinct CURRENT members with a completed stage —
    # time_ms > 0, race_status == 0) that the /lo/ dispatcher consumes.
    _ev_by_id = {e.get('id'): e for e in j.get('events', []) or []}
    _ents = {eid: (e.get('entrants_by_leg'), e.get('entrants_total'))
             for eid, e in _ev_by_id.items()}
    check('game clubs: every event dict carries entrant count keys',
          bool(_ev_by_id) and all(
              isinstance(e.get('entrants_by_leg'), list)
              and isinstance(e.get('entrants_total'), int)
              for e in _ev_by_id.values()), str(_ents))
    check('game clubs: Alpha entrants per leg (terminal DNF stage does not count)',
          _ev_by_id.get('evt-smoke-alpha', {}).get('entrants_by_leg') == [2, 0]
          and _ev_by_id['evt-smoke-alpha']['entrants_total'] == 2, str(_ents))
    check('game clubs: Beta entrants (legacy event = one synthetic leg)',
          _ev_by_id.get('evt-smoke-beta', {}).get('entrants_by_leg') == [1]
          and _ev_by_id['evt-smoke-beta']['entrants_total'] == 1, str(_ents))
    check('game clubs: Season entrants (no completed stages yet)',
          _ev_by_id.get('evt-smoke-season', {}).get('entrants_by_leg') == [0, 0, 0]
          and _ev_by_id['evt-smoke-season']['entrants_total'] == 0, str(_ents))

    # 21d. (dashboard pins dropped with the design swap — no root twin exists;
    # the ordering behavior they shared is covered by the game-API checks above.)

    # 21f. LO club-info footer over /lo/: Clubs[] entries carry Description +
    # MemberCount and the served Challenge carries NumEntrants (Filipe's
    # dr3_club_info_footer spec). The dispatcher has no DB access — it consumes
    # the counts precomputed into the REST snapshot, so spy get_clubs with a
    # pre-captured /api/game/clubs response (the test client cannot serve the
    # dispatcher's 127.0.0.1 loopback itself).
    _FL_DESC = 'Footer Lab: two members on one Monte Carlo leg.'
    _FL_BETA_DESC = 'Order Beta club: a single member.'
    with app.app_context():
        now = _utcnow()
        sd = User.query.filter_by(username='smokedriver').first()
        other = User.query.filter(User.username != 'smokedriver').first()
        fl = Club(id='club-footer-lab', name='Footer Lab', description=_FL_DESC,
                  visibility='public', join_policy='open', created_by=sd.id)
        db.session.add(fl)
        db.session.flush()
        # The creator is NOT auto-added as a member (the /clubs POST flow
        # does that) — and /api/game/clubs filters by membership, so both
        # users need explicit ClubMember rows.
        _add_member(fl, sd)
        _add_member(fl, other)
        # Real resolvable location/class so the single-path challenge builds:
        # Monte Carlo tracks are verified, Group A is a confirmed class. One
        # leg (layout [2]) keeps it on the one-Challenge path, and the
        # top-level fields mirror what the builder stores for leg 1.
        db.session.add(Event(
            id='evt-footer-lab', name='Footer Lab', club_id=fl.id,
            start_time=now - _td(hours=1), end_time=now + _td(days=3),
            location='Monte Carlo', car_class='Group A',
            # LO tyre rules fixture: allowed compounds, fitted defaults and a
            # locked setup on the challenge; per-stage new_tyres (stage 2's
            # service does not add a set to the pool).
            settings_json=json.dumps({'mode': 'multi', 'tyre_compounds': [2, 3],
                                      'tyre_default': {'dry': 3, 'wet': 2},
                                      'tuning': False}),
            stages_json=json.dumps([{'id': 'fl1', 'name': 'FL Stage 1'},
                                    {'id': 'fl2', 'name': 'FL Stage 2'}]),
            legs_json=json.dumps([{
                'location': 'Monte Carlo', 'car_class': 'Group A',
                'surface': 'Gravel',
                'duration': {'days': 3, 'hours': 0, 'mins': 0},
                'stages': [{'id': 'fl1', 'name': 'FL Stage 1', 'new_tyres': True},
                           {'id': 'fl2', 'name': 'FL Stage 2', 'new_tyres': False}]}]),
            active=True))
        # Distinct members each complete a different stage (flat 0 / flat 1):
        # both count for the single leg and for the championship total.
        db.session.add(_Result21(event_id='evt-footer-lab', username='smokedriver',
                                 total_time_ms=50000,
                                 stages_json=json.dumps([{'time_ms': 50000}])))
        db.session.add(_Result21(event_id='evt-footer-lab', username=other.username,
                                 total_time_ms=52000,
                                 stages_json=json.dumps([{}, {'time_ms': 52000}])))
        beta = Club.query.filter_by(name='Order Beta').first()
        beta.description = _FL_BETA_DESC
        db.session.commit()
    snap = client.get('/api/game/clubs', headers=headers).get_json() or {}
    check('footer lab: REST snapshot carries the fixture counts',
          snap.get('ok') is True
          and {e.get('id'): e for e in snap.get('events', []) or []}
              .get('evt-footer-lab', {}).get('entrants_by_leg') == [2]
          and {e.get('id'): e for e in snap.get('events', []) or []}
              .get('evt-footer-lab', {}).get('entrants_total') == 2, str(snap))
    from dr2server.api_client import UpstreamClient as _UpstreamClientFL
    _real_get_clubs = _UpstreamClientFL.get_clubs

    def _spy_get_clubs(self):
        return {'clubs': snap.get('clubs', []), 'events': snap.get('events', [])}

    _UpstreamClientFL.get_clubs = _spy_get_clubs
    try:
        # Production shape (2027-01-02): released DLLs stamp their own version
        # in the URL path and send the game's Codemasters-Egonet UA (no LO
        # version) — the PATH version is what gates them.  0.7.46 (>= 0.7.44)
        # passes the tyre-rule version gate.
        r = client.post('/lo/orig/clubs/0.7.46/RP17/1.18.0/STEAM/x',
                        headers={'Content-Type': 'application/egonet-stream',
                                 'X-EgoNet-SessionID': token,
                                 'X-EgoNet-Function': 'Clubs.GetClubs',
                                 'User-Agent': 'Codemasters-Egonet'},
                        data=encode_stream({}))
        try:
            gc = decode_stream(r.data) if r.data else {}
        except Exception:
            gc = {'_decode_error': True}
        check('lo GetClubs answers ok with Clubs + Challenges',
              r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
              and isinstance(gc.get('Clubs'), list)
              and isinstance(gc.get('Challenges'), list), f'{r.status_code} {gc}')
        _c_names = [c.get('Name') for c in gc.get('Clubs', [])]
        check('lo GetClubs: Clubs[] is exactly [Order Beta, Footer Lab]',
              _c_names == ['Order Beta', 'Footer Lab'], str(_c_names))
        _fl_out = next((c for c in gc.get('Clubs', []) if c.get('Name') == 'Footer Lab'), {})
        _beta_out = next((c for c in gc.get('Clubs', []) if c.get('Name') == 'Order Beta'), {})
        check('lo GetClubs: Footer Lab carries Description + MemberCount=2',
              _fl_out.get('Description') == _FL_DESC and _fl_out.get('MemberCount') == 2,
              str(_fl_out))
        check('lo GetClubs: Order Beta carries Description + MemberCount=1',
              _beta_out.get('Description') == _FL_BETA_DESC
              and _beta_out.get('MemberCount') == 1, str(_beta_out))
        _chals = gc.get('Challenges', [])
        check('lo GetClubs: exactly one Challenge (Footer Lab), NumEntrants=2',
              len(_chals) == 1 and _chals[0].get('NumEntrants') == 2
              and int(getattr(_chals[0].get('ClubId'), 'value', -1))
              == int(getattr(_fl_out.get('Id'), 'value', -2)), str(_chals))
        _ch = _chals[0] if _chals else {}
        _ch_stages = ((_ch.get('Events') or [{}])[0].get('Stages') or [])
        check('lo GetClubs: challenge carries the LO tyre rules',
              _ch.get('tyre_compounds') == [2, 3]
              and _ch.get('tyre_default') == {'dry': 3, 'wet': 2}
              and _ch.get('tuning') is False,
              f"compounds={_ch.get('tyre_compounds')!r} default={_ch.get('tyre_default')!r} tuning={_ch.get('tuning')!r}")
        check('lo GetClubs: per-stage new_tyres served (True then False)',
              len(_ch_stages) == 2
              and _ch_stages[0].get('new_tyres') is True
              and _ch_stages[1].get('new_tyres') is False,
              str([s.get('new_tyres') for s in _ch_stages]))
        # UA fallback: when the path segment is unparseable (1.0.0 placeholder),
        # the agreed User-Agent suffix decides — 0.96 (>= v0.95 / DLL 0.7.44)
        # passes the gate.
        r_ua = client.post('/lo/orig/mod/1.0.0/mod',
                           headers={'Content-Type': 'application/egonet-stream',
                                    'X-EgoNet-SessionID': token,
                                    'X-EgoNet-Function': 'Clubs.GetClubs',
                                    'User-Agent': 'Legacy Overhaul/0.96'},
                           data=encode_stream({}))
        try:
            gc_ua = decode_stream(r_ua.data) if r_ua.data else {}
        except Exception:
            gc_ua = {'_decode_error': True}
        _ch_ua = (gc_ua.get('Challenges') or [{}])[0] if gc_ua.get('Challenges') else {}
        check('lo GetClubs: unparseable path falls back to the UA (0.96 passes)',
              r_ua.status_code == 200
              and _ch_ua.get('tyre_compounds') == [2, 3]
              and _ch_ua.get('tyre_default') == {'dry': 3, 'wet': 2}
              and _ch_ua.get('tuning') is False,
              f"keys={list(_ch_ua.keys())}")
        # Version gate: a client that reports no version (or < DLL 0.7.44 /
        # v0.95) receives NO tyre keys at all — an older client would leave
        # them in the dict and crash the game's parser.  The dispatcher is
        # cached per token, so the per-request stamp must override it.
        r_old = client.post('/lo/orig/mod/1.0.0/mod',
                            headers={'Content-Type': 'application/egonet-stream',
                                     'X-EgoNet-SessionID': token,
                                     'X-EgoNet-Function': 'Clubs.GetClubs'},
                            data=encode_stream({}))
        try:
            gc_old = decode_stream(r_old.data) if r_old.data else {}
        except Exception:
            gc_old = {'_decode_error': True}
        _ch_old = (gc_old.get('Challenges') or [{}])[0] if gc_old.get('Challenges') else {}
        _st_old = ((_ch_old.get('Events') or [{}])[0].get('Stages') or [])
        check('lo GetClubs: no-version client gets no tyre keys (version gate)',
              r_old.status_code == 200 and 'tyre_compounds' not in _ch_old
              and 'tyre_default' not in _ch_old and 'tuning' not in _ch_old
              and bool(_st_old) and all('new_tyres' not in s for s in _st_old),
              f"keys={list(_ch_old.keys())} stages={_st_old}")
        # An explicitly older version is gated out too (build form 0.7.43 < 0.7.44).
        r_pre = client.post('/lo/orig/mod/1.0.0/mod',
                            headers={'Content-Type': 'application/egonet-stream',
                                     'X-EgoNet-SessionID': token,
                                     'X-EgoNet-Function': 'Clubs.GetClubs',
                                     'User-Agent': 'Legacy Overhaul/0.7.43'},
                            data=encode_stream({}))
        try:
            gc_pre = decode_stream(r_pre.data) if r_pre.data else {}
        except Exception:
            gc_pre = {'_decode_error': True}
        _ch_pre = (gc_pre.get('Challenges') or [{}])[0] if gc_pre.get('Challenges') else {}
        check('lo GetClubs: pre-0.7.44 version (0.7.43) gets no tyre keys',
              r_pre.status_code == 200 and 'tyre_compounds' not in _ch_pre
              and 'tyre_default' not in _ch_pre and 'tuning' not in _ch_pre,
              f"keys={list(_ch_pre.keys())}")
    finally:
        _UpstreamClientFL.get_clubs = _real_get_clubs

    # 21f-b. Per-leg tyre pools (2026-12-31): unit-check the dispatcher's
    # resolution rules — an owner-set leg key wins over the championship
    # settings, an explicit empty pool does NOT fall back, legacy legs (no
    # key) do, and a challenge carrying every leg unions (or omits) the pools.
    from dr2server.dispatcher import RpcDispatcher as _RD
    _wevt_legs = {
        'settings': {'tyre_compounds': [2, 3], 'tyre_default': {'dry': 3, 'wet': 2}},
        'events': [
            {'tyre_compounds': [2]},
            {'tyre_compounds': []},
            {},  # legacy leg: stored before the per-event picker
        ],
    }
    _leg0 = _wevt_legs['events'][0]
    _leg1 = _wevt_legs['events'][1]
    _leg2 = _wevt_legs['events'][2]
    check('per-leg pool: owner-set leg key wins over championship settings',
          _RD._leg_tyre_pool(_wevt_legs, _leg0) == [2], '')
    check('per-leg pool: explicit empty pool does NOT fall back to settings',
          _RD._leg_tyre_pool(_wevt_legs, _leg1) == [], '')
    check('per-leg pool: legacy leg (no key) falls back to settings',
          _RD._leg_tyre_pool(_wevt_legs, _leg2) == [2, 3], '')
    check('per-leg pool: leg=None always uses the championship settings',
          _RD._leg_tyre_pool(_wevt_legs, None) == [2, 3], '')
    _d = _RD.__new__(_RD)  # no __init__ — these helpers only read the wevt
    check('all-legs challenge: any unrestricted leg omits the key (never over-restricts), identical legacy defaults emitted',
          _d._challenge_tyre_leg(_wevt_legs) == {'tyre_compounds': [], 'tyre_default': {'dry': 3, 'wet': 2}},
          str(_d._challenge_tyre_leg(_wevt_legs)))
    _wevt_all = {'settings': {}, 'events': [
        {'tyre_compounds': [2]}, {'tyre_compounds': [13, 2]}]}
    check('all-legs challenge: all legs restricted -> union pool, no defaults anywhere -> empty dict',
          _d._challenge_tyre_leg(_wevt_all) == {'tyre_compounds': [2, 13], 'tyre_default': {}},
          str(_d._challenge_tyre_leg(_wevt_all)))
    check('all-legs resolution: an explicit leg passes through untouched',
          _d._challenge_tyre_leg(_wevt_legs, leg=_leg0) is _leg0, '')
    # Per-leg default dry/wet tyres (2026-12-31): same resolution model as the
    # pools — owner-set leg key wins, explicit {} = game defaults (NO fallback),
    # legacy leg / leg=None take the settings.
    check('per-leg defaults: owner-set leg key wins over championship settings',
          _RD._leg_tyre_default(_wevt_legs, {'tyre_default': {'dry': 5}}) == {'dry': 5}, '')
    check('per-leg defaults: explicit {} does NOT fall back to settings',
          _RD._leg_tyre_default(_wevt_legs, {'tyre_default': {}}) == {}, '')
    check('per-leg defaults: legacy leg (no key) falls back to settings',
          _RD._leg_tyre_default(_wevt_legs, _leg2) == {'dry': 3, 'wet': 2}, '')
    check('per-leg defaults: leg=None always uses the championship settings',
          _RD._leg_tyre_default(_wevt_legs, None) == {'dry': 3, 'wet': 2}, '')
    _wevt_defdiff = {'settings': {}, 'events': [
        {'tyre_default': {'dry': 5}}, {'tyre_default': {'wet': 7}}]}
    check('all-legs challenge: differing per-leg defaults omit the key (never emit the wrong value)',
          _RD._all_legs_tyre_default(_wevt_defdiff) == {}, '')
    _wevt_defsame = {'settings': {}, 'events': [
        {'tyre_default': {'dry': 5}}, {'tyre_default': {'dry': 5, 'wet': 7}}]}
    check('all-legs challenge: differing defaults still omit even when one leg is a subset',
          _RD._all_legs_tyre_default(_wevt_defsame) == {}, '')
    _wevt_defident = {'settings': {}, 'events': [
        {'tyre_default': {'dry': 5, 'wet': 7}}, {'tyre_default': {'dry': 5, 'wet': 7}}]}
    check('all-legs challenge: every leg identical -> that value is emitted',
          _RD._all_legs_tyre_default(_wevt_defident) == {'dry': 5, 'wet': 7}, '')

    # 21f-c. DLL version from the EgoNet URL path (2027-01-02): the DLL
    # assembles the URL itself and stamps its own version in the third segment
    # (live: .../clubs/0.7.46/RP17/1.18.0/STEAM/), and released builds send the
    # game's Codemasters-Egonet UA — so the path is the authoritative signal
    # and the UA suffix is the fallback.  Unit pins for the parser + resolver
    # + the car-list (Type=0) gate at DLL 0.7.48.
    from app.lo_api import parse_path_lo_version
    check('path version: live shape parses the third segment (0.7.46)',
          parse_path_lo_version('orig/clubs/0.7.46/RP17/1.18.0/STEAM/x') == (0, 7, 46), '')
    check('path version: build suffix stripped (0.7.36-cl1)',
          parse_path_lo_version('orig/mod/0.7.36-cl1/RP17/1.18.0/STEAM/x') == (0, 7, 36), '')
    check('path version: non-0 major placeholder rejected (1.0.0)',
          parse_path_lo_version('orig/mod/1.0.0/mod') is None, '')
    check('path version: malformed / missing segments -> None',
          parse_path_lo_version('orig/mod/abc/RP17/1.18.0/STEAM') is None
          and parse_path_lo_version('orig/mod') is None
          and parse_path_lo_version('') is None, '')
    _dv = _RD.__new__(_RD)
    _dv._current_dll_version = (0, 7, 46)
    _dv._current_lo_version = (0, 94)  # even a capable-looking UA loses to the path
    check('effective version: a parseable path version is authoritative over the UA',
          _dv._effective_lo_version() == (0, 7, 46), '')
    _dv._current_dll_version = None
    check('effective version: unparseable path falls back to the UA',
          _dv._effective_lo_version() == (0, 94), '')
    _dv._current_dll_version = None
    _dv._current_lo_version = None
    check('vehicle restrictions: no version signal -> gated out (safe direction)',
          _dv._supports_vehicle_restrictions() is False, '')
    _dv._current_lo_version = (0, 99)  # 2-part public form: no agreed 0.7.48 equivalent
    check('vehicle restrictions: 2-part mod form never counts (only 3-part DLL form)',
          _dv._supports_vehicle_restrictions() is False, '')
    for _dll, _expect in (((0, 7, 47), False), ((0, 7, 48), True), ((0, 7, 49), True)):
        _dv._current_dll_version = _dll
        _dv._current_lo_version = None
        check(f'vehicle restrictions: DLL {_dll[1]}.{_dll[2]} -> {str(_expect).lower()}',
              _dv._supports_vehicle_restrictions() is _expect, '')
    # _vehicle_requirements: Type=0 entries served only at DLL >= 0.7.48; below
    # it the helper returns None and the caller falls back to the class-only
    # requirement (never a Type=0 entry the game cannot consume).
    from dr2server.game_data import CONFIRMED_VEHICLE_CLASS_IDS, VEHICLES as _VEHICLES
    _vid = next(iter(sorted(_VEHICLES)))
    _vclass = min(CONFIRMED_VEHICLE_CLASS_IDS) if CONFIRMED_VEHICLE_CLASS_IDS else 0
    _dv._current_dll_version = (0, 7, 48)
    _reqs = _dv._vehicle_requirements({'settings': {'vehicle_ids': [_vid]}}, _vclass)
    check('car list: DLL 0.7.48 gets class-first shape + Type=0 entry',
          _reqs is not None and len(_reqs) == 2
          and _reqs[0]['Type'] == 1 and int(getattr(_reqs[0]['Value'], 'value', -1)) == _vclass
          and _reqs[1]['Type'] == 0 and int(getattr(_reqs[1]['Value'], 'value', -1)) == _vid,
          str(_reqs))
    _dv._current_dll_version = (0, 7, 47)
    check('car list: DLL 0.7.47 predates filtering -> class-only fallback (None)',
          _dv._vehicle_requirements({'settings': {'vehicle_ids': [_vid]}}, _vclass) is None, '')

    # 21g. X-LO-Board (DLL 0.7.50+): the request header lists the board
    # features the build can render ("stage, class, splits, all"); the reply
    # header carries the SUBSET DR3 actually applied, in request order. No
    # request header -> byte-identical pre-0.7.50 replies (old-DLL invariant).
    # Direct-dispatch pins (the loopback REST is unreachable under the test
    # client, so seed the in-memory maps + a fake api_client). Real track
    # ids: 672 -> 900000 ms game limit, 673 -> 1800000 (the item-8 DNF caps).
    import threading as _th

    class _FakeBoardApi:
        """api_client stub answering only what the board paths call."""

        def __init__(self, entries, wevt, bogeys, tt_entries=()):
            self._entries = entries
            self._wevt = wevt
            self._bogeys = bogeys
            self._tt = list(tt_entries)

        def get_leaderboard_full(self, event_id, physics=None):
            return self._entries, self._bogeys

        def get_time_trial_leaderboard(self, vclass, track,
                                       conditions, category, physics=None):
            return self._tt

        def get_event(self, event_id):
            return self._wevt

        def resolve_location_id(self, name):
            return None  # unknown location -> never rallycross

        def submit_stage(self, **kw):
            raise AssertionError('board pins must not pre-persist (PlayerBest>0)')

        def test_token(self):
            return None

    def _mk_board_disp(api):
        d = _RD.__new__(_RD)
        d.api_client = api
        d._tt_lb_map = {}
        d._challenge_event_map = {1_000_000: 'evt-smoke-board'}
        d._challenge_subevent_map = {}
        d._club_id_map = {}
        d._clubs_snapshot = None
        d._my_username = None
        d._current_physics = None
        d._lo_board_features = []
        d._lo_board_reply = None
        d._state_lock = _th.Lock()
        return d

    # Two-stage multi-mode championship; stage 2 (user-facing) = flat
    # ordinal 1 = lb_id base*10 + 1. alice finishes both stages; bob DNFs
    # stage 2 (stored close-out 120000); dave never attempted stage 2 (his
    # capped total fills it with the 1800000 bogey -> 1890000).
    _WEVT_B = {
        'settings': {'mode': 'multi'},
        'events': [{'location': 'Smoke', 'stages': [
            {'name': 'S1', 'track_id': 672},
            {'name': 'S2', 'track_id': 673},
        ]}],
    }
    _ENTRIES_B = [
        {'username': 'alice', 'vehicle_id': 1, 'nationality_id': 5, 'rank': 1,
         'total_time_ms': 300000, 'stages': [
             {'time_ms': 100000, 'penalties_ms': 0, 'race_status': 0,
              'splits': [25.0, 30.25]},
             {'time_ms': 200000, 'penalties_ms': 0, 'race_status': 0,
              'splits': [66.666, 66.666, 66.668]}]},
        {'username': 'bob', 'vehicle_id': 2, 'nationality_id': 6, 'rank': 2,
         'total_time_ms': 225000, 'stages': [
             {'time_ms': 105000, 'penalties_ms': 0, 'race_status': 0,
              'splits': [25.5, 30.0]},
             {'time_ms': 120000, 'penalties_ms': 0, 'race_status': 1,
              'splits': [60.0]}]},
        {'username': 'dave', 'vehicle_id': 3, 'nationality_id': 7, 'rank': 3,
         'total_time_ms': 90000, 'stages': [
             {'time_ms': 90000, 'penalties_ms': 0, 'race_status': 0}]},
    ]
    _BOGEYS_B = [900000, 1800000]
    _LB_S2 = 10_000_001  # base*10 + flat ordinal 1

    # PB view (SortCumulative=false): ranked by this stage's time, only rows
    # with a result on it; the DNF row carries the item-8 synthetic time
    # (slowest finisher + 10% = 220000, below the 1800000 limit) and
    # per-sector LoSplits in integer ms.
    _db = _mk_board_disp(_FakeBoardApi(_ENTRIES_B, _WEVT_B, _BOGEYS_B))
    _db._lo_board_features = ['stage', 'splits']
    _res = _db._leaderboard({'LeaderboardId': _LB_S2, 'SortCumulative': False,
                             'PlayerBest': 0})
    _be = _res['Entries']
    check('lo board stage view (PB): only this stage\'s rows, clean first, DNF synthetic',
          _res.get('ok') is True and _res['TotalEntries'] == 2
          and [_e['Presence']['Name'] for _e in _be] == ['alice', 'bob']
          and [_e['Rank'] for _e in _be] == [1, 2]
          and [_e['PersonalBest'].value for _e in _be] == [200000, 220000],
          f"entries={[(e['Presence']['Name'], e['PersonalBest'].value) for e in _be]}")
    check('lo board stage view (PB): TimeDiff vs fastest + CumulativeBest/Diff over shown rows',
          [_e['TimeDiff'].value for _e in _be] == [0, 20000]
          and [_e['CumulativeBest'].value for _e in _be] == [300000, 225000]
          and [_e['CumulativeDiff'].value for _e in _be] == [75000, 1],
          f"rows={[(e['Presence']['Name'], e['TimeDiff'].value, e['CumulativeDiff'].value) for e in _be]}")
    check('lo board stage view (PB): LoSplits = stored seconds * 1000 rounded (penalty in last)',
          _be[0]['LoSplits'] == [66666, 66666, 66668]
          and _be[1]['LoSplits'] == [60000],
          f"splits={[_e.get('LoSplits') for _e in _be]}")
    check('lo board stage view (PB): reply header = applied subset (stage, splits)',
          _db._lo_board_reply == 'stage, splits', f"reply={_db._lo_board_reply!r}")

    # Cumulative view (SortCumulative=true): every attempted row stays,
    # un-attempted rows score PB 0 / TimeDiff 0, and "splits" is NOT applied
    # (it only comes with an explicit SortCumulative=false).
    _db2 = _mk_board_disp(_FakeBoardApi(_ENTRIES_B, _WEVT_B, _BOGEYS_B))
    _db2._lo_board_features = ['stage', 'splits']
    _res2 = _db2._leaderboard({'LeaderboardId': _LB_S2, 'SortCumulative': True,
                               'PlayerBest': 0})
    _ce = _res2['Entries']
    check('lo board stage view (CB): capped order kept, un-attempted rows score PB 0',
          _res2['TotalEntries'] == 3
          and [_e['Presence']['Name'] for _e in _ce] == ['alice', 'bob', 'dave']
          and [_e['PersonalBest'].value for _e in _ce] == [200000, 220000, 0]
          and [_e['TimeDiff'].value for _e in _ce] == [0, 20000, 0]
          and [_e['CumulativeBest'].value for _e in _ce] == [300000, 225000, 1890000]
          and [_e['CumulativeDiff'].value for _e in _ce] == [75000, 1, 1665000],
          f"rows={[(e['Presence']['Name'], e['PersonalBest'].value, e['CumulativeBest'].value, e['CumulativeDiff'].value) for e in _ce]}")
    check('lo board stage view (CB): no LoSplits without explicit false; reply = stage only',
          all('LoSplits' not in _e for _e in _ce)
          and _db2._lo_board_reply == 'stage',
          f"keys={[sorted(_e.keys()) for _e in _ce]} reply={_db2._lo_board_reply!r}")

    # No request header: the legacy shape is byte-identical — PB mirrors the
    # capped partial total, no CumulativeDiff key anywhere, no LoSplits, and
    # no reply stashed.
    _db3 = _mk_board_disp(_FakeBoardApi(_ENTRIES_B, _WEVT_B, _BOGEYS_B))
    _res3 = _db3._leaderboard({'LeaderboardId': _LB_S2, 'PlayerBest': 0})
    _le = _res3['Entries']
    _LEGACY_KEYS = {'Presence', 'PersonalBest', 'CumulativeBest', 'TimeDiff',
                    'Rank', 'VehicleId', 'IsFounder', 'IsVIP', 'Nationality',
                    'GhostAvailable', 'LiveryId'}
    check('lo board no header: legacy stage board unchanged (partial totals, no new keys)',
          _res3['TotalEntries'] == 3
          and all(set(_e.keys()) == _LEGACY_KEYS for _e in _le)
          and [_e['PersonalBest'].value for _e in _le] == [300000, 225000, 1890000]
          and [_e['TimeDiff'].value for _e in _le] == [0, 1, 1590000]
          and _db3._lo_board_reply is None,
          f"keys={[sorted(_e.keys()) for _e in _le]}")

    # The "stage" feature never applies to a non-stage board (event-level id
    # = base + 900000): even with the header, the legacy shape stands.
    _db4 = _mk_board_disp(_FakeBoardApi(_ENTRIES_B, _WEVT_B, _BOGEYS_B))
    _db4._lo_board_features = ['stage', 'splits']
    _res4 = _db4._leaderboard({'LeaderboardId': 1_900_000, 'PlayerBest': 0})
    _ee = _res4['Entries']
    check('lo board stage feature: event-level board stays legacy (no CumulativeDiff)',
          _res4['TotalEntries'] == 3
          and all('CumulativeDiff' not in _e and 'LoSplits' not in _e for _e in _ee)
          and _db4._lo_board_reply is None,
          f"keys={[sorted(_e.keys()) for _e in _ee]} reply={_db4._lo_board_reply!r}")

    # Championship standings (Clubs.GetChampionshipLeaderboard) apply no board
    # features at all — the reply stays empty whatever the request listed.
    _db5 = _mk_board_disp(_FakeBoardApi(_ENTRIES_B, _WEVT_B, _BOGEYS_B))
    _db5._lo_board_features = ['stage', 'splits', 'all']
    _res5 = _db5._clubs_leaderboard({'ClubId': 123, 'StartRank': 0, 'Limit': 50})
    check('lo board championship standings: no features, empty reply',
          _res5.get('ok') is True and _db5._lo_board_reply is None,
          f"reply={_db5._lo_board_reply!r}")

    # Item-8 DNF scoring, the two no-finisher cases: with a known game limit
    # (track 673) the synthetic time IS the limit; with an unknown one
    # (track_id 0 -> no CSV row) the stored close-out time stands.
    _WEVT_DNF = {
        'settings': {'mode': 'multi'},
        'events': [{'location': 'Smoke', 'stages': [
            {'name': 'S1', 'track_id': 673},
            {'name': 'S2', 'track_id': 673},
        ]}],
    }
    _ENTRIES_DNF = [
        {'username': 'carol', 'vehicle_id': 4, 'nationality_id': 8, 'rank': 1,
         'total_time_ms': 140000, 'stages': [
             {'time_ms': 90000, 'penalties_ms': 0, 'race_status': 0,
              'splits': []},
             {'time_ms': 50000, 'penalties_ms': 0, 'race_status': 1,
              'splits': []}]},
    ]
    _dbd = _mk_board_disp(_FakeBoardApi(_ENTRIES_DNF, _WEVT_DNF, [900000, 1800000]))
    _dbd._lo_board_features = ['stage', 'splits']
    _rd1 = _dbd._leaderboard({'LeaderboardId': _LB_S2, 'SortCumulative': False,
                             'PlayerBest': 0})
    check('lo board item-8: no finisher + known limit -> the limit is the DNF time',
          _rd1['TotalEntries'] == 1
          and _rd1['Entries'][0]['PersonalBest'].value == 1800000
          and _rd1['Entries'][0]['LoSplits'] == [],
          f"rows={[(e['Presence']['Name'], e['PersonalBest'].value, e.get('LoSplits')) for e in _rd1['Entries']]}")
    _dbd2 = _mk_board_disp(_FakeBoardApi(
        _ENTRIES_DNF, {'settings': {'mode': 'multi'}, 'events': [
            {'location': 'Smoke', 'stages': [
                {'name': 'S1', 'track_id': 0}, {'name': 'S2', 'track_id': 0}]}]},
        [900000, 1800000]))
    _dbd2._lo_board_features = ['stage', 'splits']
    _rd2 = _dbd2._leaderboard({'LeaderboardId': _LB_S2, 'SortCumulative': False,
                               'PlayerBest': 0})
    check('lo board item-8: no finisher + unknown limit -> stored close-out time',
          _rd2['TotalEntries'] == 1
          and _rd2['Entries'][0]['PersonalBest'].value == 50000
          and _rd2['Entries'][0]['LoSplits'] == [],
          f"rows={[(e['Presence']['Name'], e['PersonalBest'].value) for e in _rd2['Entries']]}")

    # An empty LoSplits list must survive the response sanitize + the EgoNet
    # encode/decode round-trip (the DLL reads [] as "no splits stored").
    from app.lo_api import _sanitize_egonet_value
    _san = _sanitize_egonet_value({'LoSplits': [], 'Presence': {'Name': 'x'}})
    _enc = encode_stream({'LoSplits': []})
    check('lo board: empty LoSplits [] survives sanitize + egonet round-trip',
          _san == {'LoSplits': [], 'Presence': {'Name': 'x'}}
          and decode_stream(_enc).get('LoSplits') == [], str(_san))

    # TT boards on the /lo/all/ merged view: "all" swaps the "Name [SIM]"
    # suffix for a plain name + LoPhysics, "splits" adds LoSplits — and
    # "all" is listed on MOD-CONTENT boards only (ids 14,000,000-14,089,999).
    _TT_B = [
        {'username': 'alice', 'stage_time_ms': 50000, 'vehicle_id': 1,
         'livery_id': 0, 'nationality_id': 5, 'rank': 1, 'physics': 'orig',
         'splits': [25.0, 25.0], 'has_ghost': False},
        {'username': 'bob', 'stage_time_ms': 51000, 'vehicle_id': 2,
         'livery_id': 0, 'nationality_id': 6, 'rank': 2, 'physics': 'sim',
         'splits': [25.5, 25.5], 'has_ghost': False},
    ]
    _dtt = _mk_board_disp(_FakeBoardApi([], _WEVT_B, [], tt_entries=_TT_B))
    _dtt._tt_lb_map = {14_000_001: (109, 672, 1, 0), 5_000_001: (109, 673, 1, 0)}
    _dtt._current_physics = 'all'
    _dtt._lo_board_features = ['splits', 'all']
    _r1 = _dtt._leaderboard({'LeaderboardId': 14_000_001, 'SortCumulative': False})
    _t1 = _r1['Entries']
    check('lo board TT (all): plain Name + LoPhysics replaces the [TAG] suffix, LoSplits in ms',
          [(_e['Presence']['Name'], _e.get('LoPhysics')) for _e in _t1]
          == [('alice', 'orig'), ('bob', 'sim')]
          and [_e['LoSplits'] for _e in _t1] == [[25000, 25000], [25500, 25500]]
          and _dtt._lo_board_reply == 'splits, all',
          f"rows={[(e['Presence']['Name'], e.get('LoPhysics'), e.get('LoSplits')) for e in _t1]}")
    _dtt._lo_board_features = []
    _dtt._lo_board_reply = None
    _r2 = _dtt._leaderboard({'LeaderboardId': 14_000_001})
    _t2 = _r2['Entries']
    check('lo board TT no header: [TAG] suffix kept, no LoPhysics/LoSplits, empty reply',
          [_e['Presence']['Name'] for _e in _t2] == ['alice [ORIG]', 'bob [SIM]']
          and all('LoPhysics' not in _e and 'LoSplits' not in _e for _e in _t2)
          and _dtt._lo_board_reply is None,
          f"names={[e['Presence']['Name'] for e in _t2]}")
    _dtt._lo_board_features = ['all', 'splits']
    _dtt._lo_board_reply = None
    _r3 = _dtt._leaderboard({'LeaderboardId': 5_000_001, 'SortCumulative': False})
    # "all" still APPLIES (plain name + LoPhysics) — the DLL lists it because
    # the request carried it; only the REPLY omits it (no All view exists on
    # vanilla-band boards), so the DLL won't render the model from it.
    check('lo board TT: "all" never listed on a vanilla-band board id (rows still carry it)',
          _dtt._lo_board_reply == 'splits'
          and _r3['Entries'][0]['Presence']['Name'] == 'alice'
          and _r3['Entries'][0].get('LoPhysics') == 'orig',
          f"reply={_dtt._lo_board_reply!r} "
          f"rows={[(e['Presence']['Name'], e.get('LoPhysics')) for e in _r3['Entries']]}")

    # Reply-header plumbing over HTTP: the request header is stamped onto the
    # cached per-token dispatcher, and the board replies carry the applied
    # subset back (an empty board still lists what it WOULD have applied —
    # the loopback REST is unreachable, so entries are empty here).
    r = client.post('/lo/all/mod/0.7.50/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers,
                             'X-EgoNet-Function':
                             'RaceNetLeaderboard.GetLeaderboardEntries',
                             'X-LO-Board': 'splits, all'},
                    data=encode_stream({'LeaderboardId': Int64(_tt_lb_id),
                                        'SortCumulative': False}))
    with _cache_lock:
        _bd_entry = _dispatcher_cache.get(token)
    _bdisp = _bd_entry[0] if _bd_entry else None
    check('lo board HTTP: X-LO-Board reply header = applied subset (splits, all)',
          r.status_code == 200 and r.headers.get('X-EgoNet-Result') == '0'
          and r.headers.get('X-LO-Board') == 'splits, all'
          and _bdisp is not None
          and _bdisp._tt_lb_map.get(_tt_lb_id) == (109, 672, 1, 0),
          f"status={r.status_code} hdr={r.headers.get('X-LO-Board')!r} "
          f"map={getattr(_bdisp, '_tt_lb_map', None)}")
    r = client.post('/lo/all/mod/0.7.50/RP17/1.18.0/STEAM/x',
                    headers={**lo_headers,
                             'X-EgoNet-Function':
                             'RaceNetLeaderboard.GetLeaderboardEntries'},
                    data=encode_stream({'LeaderboardId': Int64(_tt_lb_id)}))
    check('lo board HTTP: no request header -> no reply header (old-DLL invariant)',
          r.status_code == 200 and 'X-LO-Board' not in r.headers,
          f"hdr={r.headers.get('X-LO-Board')!r}")

    # game_api: the TT board entries now carry their stored per-sector
    # splits (seconds) for the dispatcher's LoSplits conversion — the
    # fastest mirror e2e row above is the fixture (44750 ms, splits
    # [14.0, 30.75]).
    r = client.get('/api/game/time-trial-leaderboard?vclass=101&track=673'
                   '&conditions=1', headers=headers)
    _tb_entries = (r.get_json() or {}).get('entries') or []
    _tb_mirpilot = [e for e in _tb_entries if e.get('username') == 'mirpilot']
    check('tt board REST: entries carry stored splits (seconds list, [] when none)',
          r.status_code == 200 and len(_tb_entries) >= 1
          and all(isinstance(e.get('splits'), list) for e in _tb_entries)
          and len(_tb_mirpilot) == 1
          and _tb_mirpilot[0]['splits'] == [14.0, 30.75]
          and _tb_mirpilot[0]['stage_time_ms'] == 44750,
          f"status={r.status_code} rows={[(e.get('username'), e.get('splits')) for e in _tb_entries]}")

    # 23. home page: site stats + footer social links (backlog #25-#29)
    r = client.get('/')
    html = r.get_data(as_text=True)
    check('home renders', r.status_code == 200, f'status={r.status_code}')
    check('footer links: github/ko-fi/twitch/discord',
          'github.com/Agersi/DR3' in html and 'ko-fi.com/agersi' in html
          and 'twitch.tv/agersi' in html
          and 'discord.com/invite/U3h9dWGgGY' in html
          and 'Join the community' in html)
    check('footer shows brand line + donate',
          'DR3 - The backend server for LegacyOverhaul' in html
          and 'Donate' in html)
    check('footer shows trademark notice',
          'trademark of Codemasters' in html
          and 'not affiliated with Codemasters or EA' in html)
    with app.app_context():
        from sqlalchemy import func as _func
        from app.models import Result as _Result2, StageRun as _StageRun
        n_drivers = User.query.count()
        n_clubs = Club.query.count()
        # Same definitions as /drivers: every recorded run (club + official +
        # time trial) counts as driven; cleanly finished rows give the survival
        # rate (DNF markers stored at their stage limit are not finished).
        n_stages = _StageRun.query.filter(_StageRun.player_finished.is_(True)).count()
        n_driven = _StageRun.query.count()
        dist_m = int(db.session.query(_func.sum(_StageRun.distance_m)).scalar() or 0)
    stats = {label: value for value, label in _re.findall(
        r'dr3-stat__value">([^<]+)</div>\s*<span class="dr3-stat__label">([^<]+)<', html)}
    check('home stat cards match DB counts',
          stats.get('Drivers') == f'{n_drivers:,}' and stats.get('Clubs') == f'{n_clubs:,}'
          and stats.get('Stages driven') == f'{n_driven:,}', str(stats))
    # Survival rate = clean finishes / all runs, one decimal.
    check('home survival rate matches stage_runs finish ratio',
          (f'{n_stages / n_driven * 100:.1f}%' if n_driven else '—') in html,
          f'done={n_stages} driven={n_driven}')
    # Distance card: km only (the DR2 kit dropped the miles line).
    check('home distance card shows km from stage_runs sum',
          f'{dist_m / 1000.0:,.0f}' in html, str(dist_m))
    check('home lists recent stage time (smokedriver 6:59.000)',
          'Smoke Driver' in html and '6:59.000' in html)
    # stat cards link out; distance/stages/survival/terminal cards stay static
    check('home stat cards: drivers + clubs links (all / active)',
          '<a class="dr3-stat" href="/drivers">' in html
          and '<a class="dr3-stat" href="/clubs">' in html
          and '<a class="dr3-stat" href="/clubs?active=1">' in html
          and 'Kilometres driven' in html
          and 'Stages driven' in html
          and 'Days without a Terminal Damage' in html)
    # terminal-damage card reflects the newest non-zero-status stage slot
    # that carries a submitted_at (game-flow close-outs only; cron DNFs are
    # flagged without one and must not count)
    with app.app_context():
        from datetime import datetime as _dt
        last_at, last_user = None, None
        for rr in _Result2.query.all():
            for s in json.loads(rr.stages_json or '[]'):
                if int(s.get('race_status', 0) or 0) == 0:
                    continue
                sa = s.get('submitted_at')
                if sa and (last_at is None or sa > last_at):
                    last_at, last_user = sa, rr.username
        names = {u.username: u.display_name for u in User.query.all()}
    _td_pos = html.find('Days without a Terminal Damage')
    days_card = (html[max(_td_pos - 200, 0):_td_pos + 400] if _td_pos >= 0 else '')
    if last_at:
        exp_days = max((utcnow() - _dt.fromisoformat(last_at)).days, 0)
        check('home terminal-damage card shows days + most recent driver',
              f'>{exp_days}</div>' in days_card
              and 'Days without a Terminal Damage' in days_card
              and f'last: {names[last_user]}' in days_card, str(exp_days))
    else:
        check('home terminal-damage card empty state',
              'none recorded yet' in days_card, '')
    # /drivers lists every registered driver with stats + profile links
    r = client.get('/drivers')
    dhtml = r.get_data(as_text=True)
    with app.app_context():
        all_users = User.query.all()
    check('drivers page renders every registered driver',
          r.status_code == 200
          and all(f'data-url="/profile/{u.username}"' in dhtml for u in all_users),
          f'status={r.status_code}')
    check('drivers page: Stages completed + Account age columns, no Clubs column',
          '<th>Stages driven</th><th>Stages completed</th><th>Distance</th><th>Account age</th>' in dhtml
          and '<th>Clubs</th>' not in dhtml, '')

    # 24. club delete: confirm page, owner-only, destructive cascade
    r = client.post('/clubs', data={
        'name': 'Doomed Club', 'description': '',
        'visibility': 'public', 'join_policy': 'open',
    }, follow_redirects=False)
    check('delete fixture club created', r.status_code == 302, f'status={r.status_code}')
    doomed_id = r.headers.get('Location', '').rstrip('/').split('/')[-1]
    with app.app_context():
        from datetime import timedelta as _td3
        from app.models import Result as _ResD, utcnow as _utcnow_d
        nowd = _utcnow_d()
        db.session.add(Event(id='evt-smoke-doomed', name='Doomed Champ', club_id=doomed_id,
                             start_time=nowd - _td3(hours=1), end_time=nowd + _td3(days=2),
                             active=True))
        db.session.add(_ResD(event_id='evt-smoke-doomed', username='smokedriver',
                             car='Test Car', total_time_ms=90000,
                             stages_json=json.dumps([{'time_ms': 45000, 'penalties_ms': 0}])))
        db.session.add(_CSS(event_id='evt-smoke-doomed', username='smokedriver',
                            flat_stage_index=0, tuning_setup_b64='dGVzdA=='))
        db.session.commit()
    r = client.get(f'/club/{doomed_id}/delete')
    check('club delete confirm renders',
          r.status_code == 200 and b'Delete club' in r.data and b'Doomed Club' in r.data,
          f'status={r.status_code}')
    client2.post('/login', data={'username': 'secondpilot', 'password': 'password123'},
                 follow_redirects=False)
    r = client2.get(f'/club/{doomed_id}/delete')
    check('non-owner club delete rejected', r.status_code == 403, f'status={r.status_code}')
    r = client.post(f'/clubs/{doomed_id}/delete', follow_redirects=False)
    check('club delete redirects to club list',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == '/clubs',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        check('club row deleted', db.session.get(Club, doomed_id) is None, '')
        check('club events deleted', Event.query.filter_by(club_id=doomed_id).count() == 0, '')
        check('club results deleted', _ResD.query.filter_by(event_id='evt-smoke-doomed').count() == 0, '')
        check('club stage states deleted', _CSS.query.filter_by(event_id='evt-smoke-doomed').count() == 0, '')
        check('club members removed', ClubMember.query.filter_by(club_id=doomed_id).count() == 0, '')
    # The name still appears in the success flash, so assert on the card link.
    r = client.get('/clubs')
    check('deleted club gone from list', f'/club/{doomed_id}' not in r.get_data(as_text=True))

    # 25. account delete: confirm page, owner-block, full cascade
    client5 = app.test_client()
    client5.post('/register', data={
        'username': 'doomedpilot', 'email': 'doomed@example.com',
        'password': 'password123', 'confirm': 'password123',
        'display_name': 'Doomed Pilot', 'country': 'Norway',
    })
    with app.app_context():
        u5 = User.query.filter_by(username='doomedpilot').first()
        v5 = u5.verify_token if u5 else ''
        pilot_uid = u5.id if u5 else 0
    client5.get(f'/verify_email/{v5}', follow_redirects=True)

    r = client5.post('/clubs', data={
        'name': 'Pilot Club', 'description': '',
        'visibility': 'public', 'join_policy': 'open',
    }, follow_redirects=False)
    check('account-delete fixture club created', r.status_code == 302, f'status={r.status_code}')
    pilot_id = r.headers.get('Location', '').rstrip('/').split('/')[-1]

    with app.app_context():
        from datetime import timedelta as _td5
        from app.models import ChampionshipDraft as _Draft, Result as _Res5, utcnow as _utcnow5
        now5 = _utcnow5()
        db.session.add(Event(id='evt-smoke-pilot', name='Pilot Champ', club_id=club_id,
                             start_time=now5 - _td5(hours=1), end_time=now5 + _td5(days=2),
                             active=True))
        db.session.add(_Res5(event_id='evt-smoke-pilot', username='doomedpilot',
                             car='Test Car', total_time_ms=60000,
                             stages_json=json.dumps([{'time_ms': 30000, 'penalties_ms': 0}])))
        db.session.add(_CSS(event_id='evt-smoke-pilot', username='doomedpilot',
                            flat_stage_index=0, comp_damage_json='{}'))
        db.session.add(_Draft(id='draft-smoke-pilot', club_id=club_id, owner='doomedpilot',
                              data_json='{}'))
        db.session.commit()
    r = client5.post(f'/clubs/{club_id}/join', follow_redirects=False)
    check('account-delete fixture joined main club', r.status_code == 302, f'status={r.status_code}')

    r = client5.get('/account/delete')
    html = r.get_data(as_text=True)
    check('account delete confirm renders',
          r.status_code == 200 and 'Delete account' in html and 'Pilot Club' in html,
          f'status={r.status_code}')

    r = client5.post('/account/delete', follow_redirects=False)
    check('delete blocked while owning a club',
          r.status_code == 302 and '/account/delete' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        check('user still exists after blocked delete',
              User.query.filter_by(username='doomedpilot').first() is not None, '')

    r = client5.post(f'/clubs/{pilot_id}/delete', follow_redirects=False)
    check('owned club deleted first', r.status_code == 302, f'status={r.status_code}')

    r = client5.post('/account/delete', follow_redirects=False)
    check('account delete redirects to login',
          r.status_code == 302 and r.headers.get('Location') == '/login',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        check('user row deleted', User.query.filter_by(username='doomedpilot').first() is None, '')
        check('memberships removed', ClubMember.query.filter_by(user_id=pilot_uid).count() == 0, '')
        check('results deleted', _Res5.query.filter_by(username='doomedpilot').count() == 0, '')
        check('stage states deleted', _CSS.query.filter_by(username='doomedpilot').count() == 0, '')
        check('drafts deleted', _Draft.query.filter_by(owner='doomedpilot').count() == 0, '')
        check('owned club gone', db.session.get(Club, pilot_id) is None, '')

    # 22. subpath deployment (production serves under /rally; nginx strips the
    #     prefix so routes stay root-level, but url_for must emit prefixed URLs)
    from app import _apply_subpath
    app2 = create_app()
    app2.config['SITE_URL'] = 'https://byagersi.com/rally'
    _apply_subpath(app2)
    c2 = app2.test_client()
    r = c2.get('/login')
    html = r.get_data(as_text=True)
    check('subpath: root-level routes still resolve', r.status_code == 200, f'status={r.status_code}')
    check('subpath: links are /rally-prefixed', '/rally/login' in html and 'href="/login"' not in html)
    # SEO URLs must carry the /rally prefix exactly once (SITE_URL already
    # includes it; SCRIPT_NAME adds it again per-request).
    html = c2.get('/').get_data(as_text=True)
    check('subpath: canonical + og URLs never double the /rally prefix',
          'byagersi.com/rally/rally' not in html
          and 'rel="canonical" href="https://byagersi.com/rally/"' in html, '')
    r = c2.get('/robots.txt')
    check('subpath: robots sitemap URL keeps a single /rally',
          b'Sitemap: https://byagersi.com/rally/sitemap.xml' in r.data,
          r.get_data(as_text=True)[:120])
    r = c2.get('/sitemap.xml')
    check('subpath: sitemap loc URLs keep a single /rally',
          b'byagersi.com/rally/rally' not in r.data
          and b'<loc>https://byagersi.com/rally/</loc>' in r.data, '')
    # The DR2 root login re-renders on failure (no redirect), so pin the
    # prefixed-redirect contract with a flow that always redirects: the
    # forgot-password POST lands back on /login via url_for.
    r = c2.post('/forgot_password', data={'email': 'nobody-subpath@example.com'},
                follow_redirects=False)
    check('subpath: redirects are /rally-prefixed',
          r.status_code == 302 and r.headers.get('Location') == '/rally/login',
          f"loc={r.headers.get('Location')}")
    # 22b. login "next" carries the subpath prefix (request.path excludes it),
    #      and legacy unprefixed next values are restored on post
    from app.models import Club as _Club22
    with app2.app_context():
        owner = User.query.filter_by(username='smokedriver').first()
        db.session.add(_Club22(id='club-subpath', name='Subpath Club', description='',
                               created_by=owner.id))
        db.session.commit()
    r = c2.get('/club/club-subpath')
    html = r.get_data(as_text=True)
    check('subpath: club login link next is /rally-prefixed',
          'next=/rally/club/club-subpath' in html,
          re.search(r'href="[^"]*login[^"]*next[^"]*"', html).group(0) if 'next=' in html else html[:400])
    r = c2.post('/login?next=/club/club-subpath',
                data={'username': 'smokedriver', 'password': 'password123'},
                follow_redirects=False)
    check('subpath: legacy unprefixed next restored on login',
          r.headers.get('Location') == '/rally/club/club-subpath',
          f"loc={r.headers.get('Location')}")
    r = c2.post('/login?next=https%3A%2F%2Fevil.example.com%2Fx',
                data={'username': 'smokedriver', 'password': 'password123'},
                follow_redirects=False)
    check('subpath: external next rejected',
          r.headers.get('Location', '').startswith('/rally/'), f"loc={r.headers.get('Location')}")

    # 22d. the invite-link copy box (site_url + url_for) must carry the /rally
    #      prefix exactly once — SITE_URL already ends in it, SCRIPT_NAME adds
    #      it per request; doubling it 404s in production (backlog #51).
    from app.models import ClubInvite as _ClubInvite22
    with app2.app_context():
        owner = User.query.filter_by(username='smokedriver').first()
        db.session.add(_ClubInvite22(token='subpathinvite', club_id='club-subpath',
                                     created_by=owner.id))
        db.session.commit()
    html = c2.get('/club/club-subpath').get_data(as_text=True)
    check('subpath: invite link URL carries a single /rally prefix',
          'https://byagersi.com/rally/club/club-subpath/join/subpathinvite' in html
          and 'byagersi.com/rally/rally' not in html, '')

    # 22c. DNF close-out: once a round's window has ended, the cron sweep flags
    #      every stage a started driver left unfinished as DNF (race_status=4) —
    #      clean finishes and non-participants stay untouched, open windows are
    #      never touched, and a second pass changes nothing.
    from app.events_generator import run_cron_tick
    with app.app_context():
        from datetime import timedelta as _co_td
        from app.models import Result as _CoResult
        _now = utcnow()
        _co_stg = {'surface_deg': 'Medium', 'service_area': 'Medium'}
        _co_leg = {
            'location': '', 'car_class': '', 'surface': 'Gravel',
            'duration': {'days': 1, 'hours': 0, 'mins': 0},
            'stages': [dict(_co_stg), dict(_co_stg)],
        }
        # Season: both leg windows already ended.
        db.session.add(Event(
            id='evt-smoke-closeout-season', name='Closeout Season', club_id=club_id,
            start_time=_now - _co_td(days=3), end_time=_now - _co_td(days=1),
            settings_json=json.dumps({'mode': 'season'}),
            legs_json=json.dumps([dict(_co_leg), dict(_co_leg)]), active=True))
        # Multi: whole window still open.
        db.session.add(Event(
            id='evt-smoke-closeout-open', name='Closeout Open', club_id=club_id,
            start_time=_now - _co_td(hours=2), end_time=_now + _co_td(days=1),
            settings_json=json.dumps({'mode': 'multi'}),
            legs_json=json.dumps([dict(_co_leg)]), active=True))
        # Clean finisher: all four season stages done.
        db.session.add(_CoResult(
            event_id='evt-smoke-closeout-season', username='smokedriver', car='Test Car',
            total_time_ms=400000,
            stages_json=json.dumps([{'time_ms': t, 'penalties_ms': 0}
                                    for t in (100000, 100000, 100000, 100000)])))
        # Partial starter: ran leg 1's first stage only; never touched leg 2.
        db.session.add(_CoResult(
            event_id='evt-smoke-closeout-season', username='secondpilot', car='Test Car',
            total_time_ms=90000,
            stages_json=json.dumps([{'time_ms': 90000, 'penalties_ms': 0}, {}])))
        # Non-participant: empty result row.
        db.session.add(_CoResult(
            event_id='evt-smoke-closeout-season', username='thirdpilot', car='Test Car',
            total_time_ms=0, stages_json=json.dumps([])))
        # Mid-stage when the window closed: in_progress entry on leg 1 stage 2.
        db.session.add(_CoResult(
            event_id='evt-smoke-closeout-season', username='fourthpilot', car='Test Car',
            total_time_ms=0, stages_json=json.dumps([]),
            in_progress_json=json.dumps({'1': {'tyre_compound': 2, 'tyres_remaining': 3}})))
        # Same partial shape inside the OPEN window — must stay untouched.
        db.session.add(_CoResult(
            event_id='evt-smoke-closeout-open', username='secondpilot', car='Test Car',
            total_time_ms=90000,
            stages_json=json.dumps([{'time_ms': 90000, 'penalties_ms': 0}, {}])))
        db.session.commit()

        tick = run_cron_tick(_now)
        check('close-out: ended season event closed out, open window not',
              'evt-smoke-closeout-season' in (tick.get('closed_out') or [])
              and 'evt-smoke-closeout-open' not in (tick.get('closed_out') or []),
              str(tick))

        def _co_stages(eid: str, user: str):
            row = _CoResult.query.filter_by(event_id=eid, username=user).first()
            return json.loads(row.stages_json or '[]') if row else None

        fin = _co_stages('evt-smoke-closeout-season', 'smokedriver')
        check('close-out: clean finisher untouched',
              fin is not None and len(fin) == 4
              and all(int(s.get('race_status', 0) or 0) == 0 for s in fin), str(fin))
        part = _co_stages('evt-smoke-closeout-season', 'secondpilot')
        check('close-out: unfinished stages of a started round flagged, clean finish kept, leg 2 blank',
              part is not None and len(part) == 2
              and int(part[0].get('time_ms', 0) or 0) == 90000
              and int(part[0].get('race_status', 0) or 0) == 0
              and int(part[1].get('race_status', 0) or 0) == 4, str(part))
        none_ = _co_stages('evt-smoke-closeout-season', 'thirdpilot')
        check('close-out: non-participant stays blank', none_ == [], str(none_))
        mid = _co_stages('evt-smoke-closeout-season', 'fourthpilot')
        check('close-out: mid-stage driver flagged DNF on the round they were in',
              mid is not None and len(mid) == 2
              and int(mid[0].get('race_status', 0) or 0) == 4
              and int(mid[1].get('race_status', 0) or 0) == 4, str(mid))
        open_ = _co_stages('evt-smoke-closeout-open', 'secondpilot')
        check('close-out: open window untouched',
              open_ is not None and len(open_) == 2
              and int(open_[1].get('race_status', 0) or 0) == 0, str(open_))

        snap = {r.id: (r.stages_json, r.in_progress_json) for r in _CoResult.query.all()}
        tick2 = run_cron_tick(_now)
        after = {r.id: (r.stages_json, r.in_progress_json) for r in _CoResult.query.all()}
    check('close-out: second pass is a no-op',
          (tick2.get('closed_out') or []) == [] and snap == after, str(tick2))

    # Final fixture (no check here — render_check pins it): a recent-times row
    # that survives the whole run, carrying both a tyre compound and a damage
    # snapshot. The home page renders its data-td attribute from tojson output,
    # which must survive HTML escaping in a double-quoted attribute (the
    # tyre-click popup reads it back with JSON.parse). A dedicated user keeps
    # this out of every pinned per-user stat.
    with app.app_context():
        from datetime import timedelta
        from app.models import ClubStageState, Event as _HdEvent, Result as _HdResult, StageRun as _HdRun
        create_user('homedmglr', 'home-dmg@example.com', 'homedmg-pass123',
                    display_name='Home Dmg Lr', country='Norway')
        _hd_stage = {'name': 'HD Stage', 'track_id': 21, 'distance_km': 4.0,
                     'conditions_id': 5, 'conditions': 'Dry',
                     'surface_deg': 'Medium', 'service_area': 'Medium'}
        db.session.add(_HdEvent(
            id='smoke-home-dmg-event', schema_version=2, name='Home Dmg Event',
            type='daily', location='Lydden Hill', car_class='Rally GT',
            surface='Gravel', conditions='Dry',
            stages_json=json.dumps([_hd_stage]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'Rally GT',
                'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 1, 'mins': 0},
                'stages': [_hd_stage],
            }]),
            start_time=utcnow() - timedelta(minutes=2),
            end_time=utcnow() + timedelta(hours=1),
            active=True, featured=False, club_id=None, system=False))
        db.session.add(_HdResult(
            event_id='smoke-home-dmg-event', username='homedmglr', vehicle_id=565,
            total_time_ms=300000, stages_json=json.dumps([
                {'time_ms': 300000, 'submitted_at': utcnow().isoformat()}])))
        db.session.add(_HdRun(
            username='homedmglr', event_id='smoke-home-dmg-event',
            flat_stage_index=0, time_ms=300000, player_finished=True,
            tyre_compound=2))
        _hd_dmg = {'engine': 0.25, 'wheels_wear': 7}
        db.session.add(ClubStageState(
            event_id='smoke-home-dmg-event', username='homedmglr',
            flat_stage_index=0, comp_damage_json=json.dumps(_hd_dmg)))
        db.session.commit()

    # SEO: meta description / canonical / OG card, noindex on private pages,
    # robots.txt + sitemap.xml.
    home_html = client.get('/').get_data(as_text=True)
    check('seo: home has description, canonical + share image',
          'name="description"' in home_html and 'rel="canonical"' in home_html
          and '/static/dr2/splash.png' in home_html
          and 'property="og:type" content="website"' in home_html
          and 'name="twitter:card" content="summary_large_image"' in home_html, '')
    check('seo: footer brand line',
          'DR3 - The backend server for LegacyOverhaul' in home_html, '')
    check('seo: auth pages noindex, public pages indexable',
          'noindex' in client.get('/login').get_data(as_text=True)
          and 'noindex' in client.get('/register').get_data(as_text=True)
          and 'noindex' not in client.get('/clubs').get_data(as_text=True), '')
    client.post('/login', data={'username': 'smokedriver', 'password': 'password123'})
    check('seo: account page noindex when logged in',
          'noindex' in client.get('/account').get_data(as_text=True), '')
    with app.app_context():
        _seo_club = _AjClub.query.filter_by(id='club-autojoin-test').first()
        _seo_club.description = 'Smoke club for testing auto-join.'
        db.session.commit()
    cd_html = client.get('/club/club-autojoin-test').get_data(as_text=True)
    check('seo: club page meta description uses the club description',
          'name="description" content="Smoke club for testing auto-join."' in cd_html, '')
    r = client.get('/robots.txt')
    check('seo: robots.txt allows all + points at the sitemap',
          r.status_code == 200 and b'User-agent: *' in r.data
          and b'Sitemap:' in r.data and b'/sitemap.xml' in r.data,
          f'status={r.status_code}')
    r = client.get('/sitemap.xml')
    sm = r.get_data(as_text=True)
    check('seo: sitemap lists main pages, clubs + vehicles',
          r.status_code == 200 and '<urlset' in sm and '</urlset>' in sm
          and '/club/club-autojoin-test</loc>' in sm
          and '/leaderboard</loc>' in sm and 'vehicles?vehicle=' in sm,
          f'status={r.status_code}')

    # ── Phase 1 hardening (W1–W6) ────────────────────────
    from datetime import timedelta as _td
    from app.models import Event as _Ev, GameToken as _GT

    # W6: security headers on every response.
    r = client.get('/')
    check('harden W6: security headers present',
          r.headers.get('X-Content-Type-Options') == 'nosniff'
          and r.headers.get('X-Frame-Options') == 'DENY'
          and (r.headers.get('Strict-Transport-Security') or '').startswith('max-age=31536000'),
          str(dict(r.headers)))

    # W5: logout is POST-only.
    r = client.get('/logout')
    check('harden W5: GET /logout rejected (POST only)', r.status_code == 405, f'status={r.status_code}')
    r = client.post('/logout', follow_redirects=False)
    check('harden W5: POST /logout redirects home',
          r.status_code == 302 and '/dashboard' not in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    client.post('/login', data={'username': 'smokedriver', 'password': 'password123'})

    # W5: login brute-force budget (lowered for these requests only).
    from app.ratelimit import limiter as _rl
    saved_max = app.config['RATE_LIMIT_LOGIN_MAX']
    app.config['RATE_LIMIT_LOGIN_MAX'] = 1
    r = client.post('/login', data={'username': 'smokedriver', 'password': 'wrongpass999'},
                    follow_redirects=True)
    app.config['RATE_LIMIT_LOGIN_MAX'] = saved_max
    check('harden W5: over-budget login blocked with wait message',
          'Too many login attempts' in r.get_data(as_text=True), '')
    _rlk = f'login:selftest:{time.time_ns()}'
    check('harden W5: fixed-window limiter allows budget then blocks',
          _rl.hit(_rlk, 2, 900) and _rl.hit(_rlk, 2, 900) and not _rl.hit(_rlk, 2, 900), '')

    # W5: duplicate-email register gives a generic message (no enumeration).
    r = client.post('/register', data={
        'username': 'smokenewguy', 'email': 'smoke@example.com',
        'password': 'password123', 'confirm': 'password123',
    }, follow_redirects=True)
    with app.app_context():
        _dupe = User.query.filter_by(username='smokenewguy').first()
    check('harden W5: duplicate-email register is generic, no row created',
          'Unable to create an account' in r.get_data(as_text=True) and _dupe is None, '')

    # W5: expired verify/reset links are rejected.
    with app.app_context():
        _vu = create_user('hardenverify', 'hardenverify@example.com', 'password123')
        _vu.verify_token_created_at = utcnow() - _td(days=8)
        _rt = create_user('hardenreset', 'hardenreset@example.com', 'password123',
                          email_verified=True)
        _rt.reset_token = 'hard-reset-token'
        _rt.reset_token_created_at = utcnow() - _td(hours=25)
        db.session.commit()
        _vlink = _vu.verify_token
    r = client.get(f'/verify_email/{_vlink}', follow_redirects=True)
    check('harden W5: expired verify link rejected',
          'expired' in r.get_data(as_text=True) and '/dashboard' not in r.request.path,
          r.request.path)
    r = client.get('/reset_password/hard-reset-token', follow_redirects=True)
    check('harden W5: expired reset link rejected',
          'invalid or expired' in r.get_data(as_text=True), '')

    # W5: a valid reset link renders the DR2 form and applies a new password.
    with app.app_context():
        _rt = User.query.filter_by(username='hardenreset').first()
        _rt.reset_token = 'hard-reset-token-2'
        _rt.reset_token_created_at = utcnow()
        db.session.commit()
    r = client.get('/reset_password/hard-reset-token-2')
    check('harden W5: valid reset link renders the form',
          r.status_code == 200 and 'Reset password' in r.get_data(as_text=True),
          f'status={r.status_code}')
    r = client.post('/reset_password/hard-reset-token-2',
                    data={'password': 'short', 'confirm': 'short'}, follow_redirects=True)
    check('harden W5: short reset password rejected on re-render',
          'at least 8 characters' in r.get_data(as_text=True), '')
    r = client.post('/reset_password/hard-reset-token-2',
                    data={'password': 'newpass456', 'confirm': 'otherpass7'}, follow_redirects=True)
    check('harden W5: mismatched reset password rejected on re-render',
          'do not match' in r.get_data(as_text=True), '')
    r = client.post('/reset_password/hard-reset-token-2',
                    data={'password': 'newpass456', 'confirm': 'newpass456'},
                    follow_redirects=False)
    check('harden W5: valid reset redirects to login',
          r.status_code == 302 and '/login' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        from app.auth import check_password as _cp
        _rt = User.query.filter_by(username='hardenreset').first()
        check('harden W5: reset clears token; old password dead, new one valid',
              _rt.reset_token is None
              and not _cp('password123', _rt) and _cp('newpass456', _rt), '')

    # W1/W3 fixtures: live 2-stage event, long-closed event, private club + event.
    with app.app_context():
        _now = utcnow()
        _hs = {
            'name': 'Harden Stage', 'track_id': 11, 'distance_km': 8.0,
            'conditions_id': 5, 'conditions': 'Wet',
            'surface_deg': 'Medium', 'service_area': 'Medium',
        }
        # H2 (RWD) = class id 97; vid 385 (Mini Cooper S) is H1 FWD = 101.
        _leg = {
            'location': 'Lydden Hill', 'car_class': 'H2 (RWD)', 'surface': 'Gravel',
            'duration': {'days': 0, 'hours': 2, 'mins': 0}, 'stages': [_hs, dict(_hs)],
        }
        db.session.add(_Ev(
            id='smoke-harden-event', schema_version=2, name='Harden Event',
            type='daily', location='Lydden Hill', car_class='H2 (RWD)',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([_hs, dict(_hs)]), settings_json=json.dumps({}),
            legs_json=json.dumps([dict(_leg)]),
            start_time=_now - _td(minutes=5), end_time=_now + _td(hours=1),
            active=True, featured=False, club_id=None, system=False))
        db.session.add(_Ev(
            id='smoke-harden-closed', schema_version=2, name='Harden Closed',
            type='daily', location='Lydden Hill', car_class='H2 (RWD)',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([_hs]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'H2 (RWD)', 'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 2, 'mins': 0}, 'stages': [_hs]}]),
            start_time=_now - _td(hours=3), end_time=_now - _td(hours=1),
            active=True, featured=False, club_id=None, system=False))
        # Owned by a foreign user — smokedriver must be an outsider for the
        # visibility gate to hide the club's events from him.
        _owner = create_user('hardenowner', 'hardenowner@example.com', 'password123',
                             email_verified=True)
        db.session.add(_AjClub(id='club-private-hard', name='Private Hard',
                               description='', visibility='private', join_policy='invite',
                               created_by=_owner.id))
        db.session.add(_Ev(
            id='smoke-harden-private', schema_version=2, name='Private Hard Event',
            type='daily', location='Lydden Hill', car_class='H2 (RWD)',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([_hs]), settings_json=json.dumps({}),
            legs_json=json.dumps([{
                'location': 'Lydden Hill', 'car_class': 'H2 (RWD)', 'surface': 'Gravel',
                'duration': {'days': 0, 'hours': 2, 'mins': 0}, 'stages': [_hs]}]),
            start_time=_now - _td(minutes=5), end_time=_now + _td(hours=1),
            active=True, featured=False, club_id='club-private-hard', system=False))
        db.session.commit()

    # W1: submission validation.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-harden-closed', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 0, 'time_ms': 123456,
    })
    check('harden W1: closed-window submission rejected (410)',
          r.status_code == 410 and (r.get_json() or {}).get('error') == 'event is not active',
          str(r.get_json()))
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': 'smoke-harden-event', 'stage_index': 9, 'event_index': 0,
        'livery_id': 1, 'vehicle_id': 1,
    })
    check('harden W1: out-of-bounds stage position rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid stage position',
          str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-harden-event', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 0, 'time_ms': 9_000_000_000,
    })
    check('harden W1: absurd time_ms rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid time_ms',
          str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-harden-event', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 0, 'time_ms': 123456, 'tyre_compound': 'abc',
    })
    check('harden W1: non-numeric tyre_compound rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid tyre_compound',
          str(r.get_json()))
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': 'smoke-harden-event', 'stage_index': 0, 'event_index': 0,
        'livery_id': 1, 'vehicle_id': 1, 'tuning_setup_b64': 'A' * 70_000,
    })
    check('harden W1: oversized tuning blob rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid tuning_setup_b64',
          str(r.get_json()))
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-harden-event', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 0, 'time_ms': 123456,
        'mark_dnf': True, 'dnf_stages': [{'stage_index': 99}],
    })
    check('harden W1: invalid dnf_stages targets rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid dnf_stages',
          str(r.get_json()))
    # vid 385 = Mini Cooper S (H1 FWD) vs the event's Gravel 1 class.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-harden-event', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 0, 'time_ms': 123456, 'vehicle_id': 385,
    })
    check('harden W1: wrong-class vehicle rejected (403)',
          r.status_code == 403
          and (r.get_json() or {}).get('error') == 'vehicle class does not match the event',
          str(r.get_json()))
    # Season mode: each leg may carry its own class and the dispatcher serves
    # the driven leg's, so the check must use that leg — not the top-level
    # first-leg class (regression for per-leg season classes).
    with app.app_context():
        _sleg0 = {
            'location': 'Lydden Hill', 'car_class': 'H2 (RWD)', 'surface': 'Gravel',
            'duration': {'days': 2, 'hours': 0, 'mins': 0}, 'stages': [_hs, dict(_hs)],
        }
        _sleg1 = {
            'location': 'Lydden Hill', 'car_class': 'H1 FWD', 'surface': 'Gravel',
            'duration': {'days': 2, 'hours': 0, 'mins': 0}, 'stages': [_hs, dict(_hs)],
        }
        db.session.add(_Ev(
            id='smoke-season-class', schema_version=2, name='Season Class Event',
            type='daily', location='Lydden Hill', car_class='H2 (RWD)',
            surface='Gravel', conditions='Wet',
            stages_json=json.dumps([_hs, dict(_hs)]),
            settings_json=json.dumps({'mode': 'season'}),
            legs_json=json.dumps([dict(_sleg0), dict(_sleg1)]),
            start_time=_now - _td(hours=48), end_time=_now + _td(hours=2),
            active=True, featured=False, club_id=None, system=False))
        db.session.commit()
    # Leg 1 is H1 FWD: vid 385 (Mini, H1 FWD) matches the driven leg even
    # though the top-level class is H2 (RWD) — must be accepted.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-season-class', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 1, 'time_ms': 234567, 'vehicle_id': 385,
    })
    check('harden W1: season leg class matches driven leg (accepted)',
          r.status_code == 200 and (r.get_json() or {}).get('ok') is True,
          str(r.get_json()))
    # Same leg with an H2 RWD car (vid 399) — mismatch against the driven leg.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-season-class', 'username': 'smokedriver',
        'stage_index': 0, 'event_index': 1, 'time_ms': 234567, 'vehicle_id': 399,
    })
    check('harden W1: season leg wrong-class vehicle rejected (403)',
          r.status_code == 403
          and (r.get_json() or {}).get('error') == 'vehicle class does not match the event',
          str(r.get_json()))
    # Leaderboard pre-persist path: event_index=0 with a FLAT index into leg 1.
    r = client.post('/api/game/stage-complete', headers=headers, json={
        'event_id': 'smoke-season-class', 'username': 'smokedriver',
        'stage_index': 2, 'event_index': 0, 'time_ms': 345678, 'vehicle_id': 385,
    })
    check('harden W1: flat-index pre-persist resolves leg class (accepted)',
          r.status_code == 200 and (r.get_json() or {}).get('ok') is True,
          str(r.get_json()))
    # The accepted submissions above persist Result/StageRun rows that would
    # leak into the home recent-times pins — wipe the fixture's data.
    from app.models import ClubStageState as _CSS, Result as _Res, StageRun as _SR
    with app.app_context():
        for _m in (_SR, _Res, _CSS):
            db.session.query(_m).filter(_m.event_id == 'smoke-season-class') \
                .delete(synchronize_session=False)
        db.session.delete(db.session.get(_Ev, 'smoke-season-class'))
        db.session.commit()

    # W3: private-club events hidden from non-members.
    r = client.get('/api/game/leaderboard/smoke-harden-private', headers=headers)
    check('harden W3: private-club leaderboard 404 for non-members',
          r.status_code == 404, f'status={r.status_code}')
    r = client.get('/api/game/events/smoke-harden-private', headers=headers)
    check('harden W3: private-club event detail 404 for non-members',
          r.status_code == 404, f'status={r.status_code}')
    r = client.post('/api/game/stage-begin', headers=headers, json={
        'event_id': 'smoke-harden-private', 'stage_index': 0, 'event_index': 0,
        'livery_id': 1, 'vehicle_id': 1,
    })
    check('harden W3: stage-begin on private-club event rejected (403)',
          r.status_code == 403, f'status={r.status_code}')
    j = client.get('/api/game/clubs', headers=headers).get_json() or {}
    check('harden W3: foreign private club not listed for the game client',
          'club-private-hard' not in [c.get('id') for c in (j.get('clubs') or [])], '')

    # W4: Steam link only touches the caller's own account.
    r = client.post('/api/game/auth', headers=headers, json={'steam_name': 'SomeOtherGuy'})
    check('harden W4: linking to another account rejected (403)',
          r.status_code == 403
          and (r.get_json() or {}).get('error') == 'cannot link to another account',
          str(r.get_json()))
    r = client.post('/api/game/auth', headers=headers,
                    json={'steam_name': 'smokedriver', 'account_id': 'abc'})
    check('harden W4: non-numeric account_id rejected',
          r.status_code == 400 and (r.get_json() or {}).get('error') == 'invalid account_id',
          str(r.get_json()))
    r = client.post('/api/game/auth', headers=headers,
                    json={'steam_name': 'smokedriver', 'account_id': 123456789})
    with app.app_context():
        _su = User.query.filter_by(username='smokedriver').first()
        _linked = _su.steam_account_id
    check('harden W4: self-link stores the account id',
          (r.get_json() or {}).get('ok') is True and _linked == 123456789, str(r.get_json()))

    # W5: password change revokes game tokens + issues a fresh one.
    client2 = app.test_client()
    with app.app_context():
        create_user('hardenpw', 'hardenpw@example.com', 'password123', email_verified=True)
        _pu = User.query.filter_by(username='hardenpw').first()
        db.session.add(_GT(user_id=_pu.id, token='dr3_hardpw_' + 'b' * 40))
        db.session.commit()
    r = client2.post('/login', data={'username': 'hardenpw', 'password': 'password123'},
                     follow_redirects=False)
    check('harden W5: password-change user logs in', r.status_code == 302, f'status={r.status_code}')
    r = client2.post('/account', data={'action': 'password', 'current': 'password123',
                                       'new': 'newpassword456'}, follow_redirects=True)
    check('harden W5: password change accepted',
          'Password changed' in r.get_data(as_text=True), '')
    with app.app_context():
        _pu = User.query.filter_by(username='hardenpw').first()
        _toks = list(_pu.tokens)
    _active = [t for t in _toks if t.revoked_at is None]
    check('harden W5: old game token revoked, exactly one fresh active token',
          any(t.token.startswith('dr3_hardpw_') and t.revoked_at is not None for t in _toks)
          and len(_active) == 1,
          str([(t.token[:14], t.revoked_at is not None) for t in _toks]))
    r = client2.post('/login', data={'username': 'hardenpw', 'password': 'newpassword456'},
                     follow_redirects=False)
    check('harden W5: new password works after change', r.status_code == 302, f'status={r.status_code}')

    # W2: penalty parsing survives garbage stored values.
    from app.results_view import _penalty_ms
    check('harden W2: penalty parsing ignores non-numeric values',
          _penalty_ms({'penalties_ms': 'garbage', 'repair_penalty_ms': 123}) == 123
          and _penalty_ms(None) == 0, '')

    # ── Docs & client-script consistency ─────────────────
    # The install page's manual-setup panel and the bundled player scripts
    # must stay in sync with the legacy client sources.
    # Values are parsed from source files (no dr3_app import - tkinter) so
    # this runs on headless CI too. When any of these drifts, update docs +
    # scripts + source together.
    _dr3_src = (HERE.parent / 'dr3_app.py').read_text(encoding='utf-8')
    _m_begin = re.search(r'^HOSTS_BEGIN\s*=\s*(.+)$', _dr3_src, re.M)
    _m_end = re.search(r'^HOSTS_END\s*=\s*(.+)$', _dr3_src, re.M)
    _m_dom = re.search(r'^REDIRECT_DOMAINS\s*=\s*\[(.*?)\]', _dr3_src, re.M | re.S)
    check('docs: dr3_app.py exposes hosts markers + redirect domains',
          bool(_m_begin and _m_end and _m_dom), '')
    if _m_begin and _m_end and _m_dom:
        _app_begin = _m_begin.group(1).strip().strip('"')
        _app_end = _m_end.group(1).strip().strip('"')
        _app_domains = re.findall(r'"([^"]+)"', _m_dom.group(1))

        _scripts = HERE.parent / 'scripts'
        _setup_ps1 = (_scripts / 'setup_windows_redirect.ps1').read_text(encoding='utf-8')
        _remove_ps1 = (_scripts / 'remove_windows_redirect.ps1').read_text(encoding='utf-8')
        _cert_ps1 = (_scripts / 'install_dev_cert.ps1').read_text(encoding='utf-8')

        check('docs: setup ps1 uses the app hosts markers',
              _app_begin in _setup_ps1 and _app_end in _setup_ps1, '')
        _m_psdom = re.search(r'\$domains\s*=\s*@\s*\((.*?)\)', _setup_ps1, re.S)
        check('docs: setup ps1 redirect domains match dr3_app.REDIRECT_DOMAINS',
              bool(_m_psdom) and re.findall(r'"([^"]+)"', _m_psdom.group(1)) == _app_domains,
              str(re.findall(r'"([^"]+)"', _m_psdom.group(1)) if _m_psdom else 'no $domains block'))
        check('docs: remove ps1 strips current + legacy hosts blocks',
              _app_begin in _remove_ps1 and _app_end in _remove_ps1
              and '# BEGIN DR2 COMMUNITY SERVER' in _remove_ps1, '')
        check('docs: cert ps1 trusts the app cert path into the machine Root store',
              'DR3\\certs\\dr2server-cert.pem' in _cert_ps1
              and 'Cert:\\LocalMachine\\Root' in _cert_ps1, '')

        _setup_sh = (_scripts / 'setup_linux_redirect.sh').read_text(encoding='utf-8')
        _remove_sh = (_scripts / 'remove_linux_redirect.sh').read_text(encoding='utf-8')
        _cert_sh = (_scripts / 'install_dev_cert_linux.sh').read_text(encoding='utf-8')

        check('docs: setup sh uses the app hosts markers',
              _app_begin in _setup_sh and _app_end in _setup_sh, '')
        _m_shdom = re.search(r'^DOMAINS="([^"]+)"', _setup_sh, re.M)
        check('docs: setup sh redirect domains match dr3_app.REDIRECT_DOMAINS',
              bool(_m_shdom) and _m_shdom.group(1).split() == _app_domains,
              str(_m_shdom.group(1).split()) if _m_shdom else 'no DOMAINS line')
        check('docs: remove sh strips current + legacy hosts blocks',
              _app_begin in _remove_sh and _app_end in _remove_sh
              and '# BEGIN DR2 COMMUNITY SERVER' in _remove_sh, '')
        check('docs: cert sh trusts the app cert into the Proton prefix Root store',
              '~/.config/dr3/certs/dr2server-cert.pem' in _cert_sh
              and 'certutil -addstore Root' in _cert_sh, '')


    # The live /install page is the LO-mod flow (no client download): header,
    # Download CTA (a plain button until a release is published) and the
    # bulleted "Legacy Overhaul adds:" list pinned to its source text.
    _install_html = client.get('/install').get_data(as_text=True)
    check('docs: install page renders the LO flow + Download CTA',
          'Getting started' in _install_html
          and 'Download' in _install_html
          and 'DR3 token' in _install_html, '')
    check('docs: install page Legacy Overhaul adds list matches the source text',
          '<h3>Legacy Overhaul adds:</h3>' in _install_html
          and '<ul class="dr3-featlist">' in _install_html
          and 'Improved Pikes Peak from DR1, in both Asphalt, Mixed and Gravel.' in _install_html
          and 'and much more!' in _install_html, '')

    # The README no longer documents a client build (there is no client app);
    # pin the project description instead so it keeps saying what DR3 is.
    _readme = (HERE.parent.parent / 'README.md').read_text(encoding='utf-8')
    check('docs: README describes DR3 as the LegacyOverhaul backend server',
          'backend server for' in _readme and 'LegacyOverhaul' in _readme, '')

    # ---- DR2: vehicles page livery pane ----
    _pv = client.get('/vehicles')
    _pv_html = _pv.get_data(as_text=True)
    check('DR2: /vehicles renders Liveries tab + Stock/LO toggle',
          _pv.status_code == 200
          and 'data-tab="liveries"' in _pv_html
          and ('name="vf-livset"' in _pv_html or 'No vehicles are staged yet.' in _pv_html), '')
    # Livery payload: {} is valid (fresh clone — livery PNGs are gitignored);
    # a non-empty payload must carry both stock + lo lists.
    _m_liv = re.search(r'var curLiveries = (\{.*?\});', _pv_html, re.S)
    _liv_ok = False
    if _m_liv:
        try:
            _lv = json.loads(_m_liv.group(1))
            _liv_ok = isinstance(_lv, dict) and (not _lv or {'stock', 'lo'} <= set(_lv))
        except ValueError:
            _liv_ok = False
    check('DR2: /vehicles livery payload is valid JSON (empty or stock+lo)',
          'No vehicles are staged yet.' in _pv_html or _liv_ok, '')
    # New LO vehicle (Hyundai i20 R5, id 741 — DiRT 4 car pack): catalog name +
    # class from game_data, DR2-staged card as the header image. No cars.json
    # entry yet, so no spec rows beyond Car Class.
    _pv_new = client.get('/vehicles?vehicle=741')
    _pv_new_html = _pv_new.get_data(as_text=True)
    check('DR2: /vehicles renders a new LO vehicle (741) with its staged DR2 card',
          _pv_new.status_code == 200
          and '<option value="741" selected' in _pv_new_html
          and 'Hyundai i20 R5' in _pv_new_html
          and 'R5' in _pv_new_html
          and '/static/dr2/cars/lg_i25_00.png' in _pv_new_html, f'status={_pv_new.status_code}')

    # ---- DR2: authenticated account page ----
    client.post('/logout')
    r = client.post('/login', data={'username': 'smokedriver', 'password': 'password123'},
                    follow_redirects=False)
    check('DR2: login for account check redirects', r.status_code == 302, f'status={r.status_code}')
    r = client.get('/account')
    _acc_html = r.get_data(as_text=True)
    check('DR2: /account renders authenticated controls',
          r.status_code == 200
          and 'Game token' in _acc_html
          and 'Delete my account' in _acc_html, f'status={r.status_code}')
    r = client.get('/account/delete')
    _del_html = r.get_data(as_text=True)
    check('DR2: /account/delete renders confirmation or owned-club guard',
          r.status_code == 200
          and ('Delete my account' in _del_html or 'Cannot delete yet' in _del_html),
          f'status={r.status_code}')

    # ---- DR2: forgot password + link targets ----
    client.post('/logout')
    r = client.get('/login')
    _login_html = r.get_data(as_text=True)
    check('DR2: login page links to the forgot-password page',
          r.status_code == 200 and '/forgot_password' in _login_html,
          f'status={r.status_code}')
    r = client.get('/forgot_password')
    _forgot_html = r.get_data(as_text=True)
    check('DR2: /forgot_password renders the reset form',
          r.status_code == 200
          and 'action="/forgot_password"' in _forgot_html
          and 'name="email"' in _forgot_html, f'status={r.status_code}')
    r = client.post('/forgot_password',
                    data={'email': 'nobody-preview@example.com'},
                    follow_redirects=False)
    check('DR2: forgot-password POST redirects to the login page',
          r.status_code == 302 and '/login' in r.headers.get('Location', ''),
          f'status={r.status_code}')

    # The default view targets the first catalog stage (no smoke data there),
    # so query a stage with board rows to pin the profile links.
    _lb_html = client.get('/leaderboard?stage=620&car=566').get_data(as_text=True)
    check('DR2: leaderboard driver names link to profiles',
          'href="/profile/' in _lb_html, '')
    _drv_html = client.get('/drivers').get_data(as_text=True)
    check('DR2: drivers board includes zero-distance registered users',
          '0.0 km' in _drv_html, '')

    with app.test_request_context():
        from app.preview import _recent_row_links

        _tt_row = {'vehicle_id': 2, 'track_id': 572, 'source_type': 'timetrial'}
        _recent_row_links(_tt_row)
        _other_row = {'vehicle_id': 2, 'track_id': 572, 'source_type': 'other'}
        _recent_row_links(_other_row)
    check('DR2: recent time-trial links carry mode=times + stage + loc',
          'mode=times' in _tt_row['event_url']
          and 'stage=572' in _tt_row['event_url']
          and 'loc=' in _tt_row['event_url']
          and 'car=' not in _tt_row['event_url'],
          f"url={_tt_row.get('event_url')}")
    check('DR2: recent non-time-trial links keep car + stage',
          'car=2' in _other_row['event_url']
          and 'stage=572' in _other_row['event_url']
          and 'mode=' not in _other_row['event_url'],
          f"url={_other_row.get('event_url')}")

    # ---- DR2: championship builder (root twin of the live flow) ----
    client.post('/logout')
    r = client.post('/login', data={'username': 'smokedriver', 'password': 'password123'},
                    follow_redirects=False)
    check('DR2: login for championship builder redirects', r.status_code == 302,
          f'status={r.status_code}')

    # Anonymous visitors bounce to the DR2 login; members without admin
    # rights get a hard 403 (smokedriver owns Smoke Crew, linkjoiner is a
    # plain member of it).
    _anon = app.test_client()
    r = _anon.get(f'/club/{club_id}/championship/new', follow_redirects=False)
    check('DR2: championship builder gates anonymous users to /login',
          r.status_code == 302 and '/login' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    _member = app.test_client()
    _member.post('/login', data={'username': 'linkjoiner', 'password': 'password123'},
                 follow_redirects=False)
    r = _member.get(f'/club/{club_id}/championship/new', follow_redirects=False)
    check('DR2: championship builder 403s non-admin members', r.status_code == 403,
          f'status={r.status_code}')

    # The club page's New Championship tab points at the root endpoints.
    r = client.get(f'/club/{club_id}')
    _club_html = r.get_data(as_text=True)
    check('DR2: club New Championship tab links to the builder',
          r.status_code == 200
          and f'href="/club/{club_id}/championship/new"' in _club_html
          and f'action="/club/{club_id}/championship/load-previous"' in _club_html
          and f'action="/club/{club_id}/championship/load-draft"' in _club_html,
          f'status={r.status_code}')

    r = client.get(f'/club/{club_id}/championship/new')
    _new_html = r.get_data(as_text=True)
    check('DR2: championship new page renders option cards + number tiles',
          r.status_code == 200
          and 'dr3-champ-opt' in _new_html
          and 'name="mode" value="season"' in _new_html
          and 'name="scoring" value="wrc"' in _new_html
          and 'dr3-numtiles' in _new_html
          and f'action="/club/{club_id}/championship/new"' in _new_html,
          f'status={r.status_code}')

    r = client.post(f'/club/{club_id}/championship/new', data={
        'num_events': '1', 'num_stages': '1', 'mode': 'multi',
        'physics': ['orig', 'rev', 'sim', 'epm'],
    }, follow_redirects=False)
    check('DR2: championship generate redirects to the editor',
          r.status_code == 302 and '/championship/' in r.headers.get('Location', ''),
          f"loc={r.headers.get('Location')}")
    draft_id = r.headers.get('Location', '').rstrip('/').split('/')[-1]

    r = client.get(f'/club/{club_id}/championship/{draft_id}')
    _edit_html = r.get_data(as_text=True)
    check('DR2: championship editor renders event panel + stage rows',
          r.status_code == 200
          and 'dr3-champ__event' in _edit_html
          and 'champ-stage-row' in _edit_html
          and 'name="events[0][location]"' in _edit_html
          and f'action="/club/{club_id}/championship/{draft_id}"' in _edit_html,
          f'status={r.status_code}')

    routes = STAGE_ROUTES.get(qloc, []) if qloc else []
    edit_form = {
        'events[0][location]': qloc or '',
        'events[0][car_class]': qclass or '',
        'events[0][duration_days]': '1',
        'events[0][duration_hours]': '0',
        'events[0][duration_mins]': '0',
        'action': 'preview',
    }
    if routes:
        edit_form['events[0][stages][0][route]'] = str(routes[0][0])
        edit_form['events[0][stages][0][conditions]'] = str(stage_conditions_for_location(qloc)[0])
        edit_form['events[0][stages][0][surface_deg]'] = 'Medium'
        edit_form['events[0][stages][0][service_area]'] = 'Medium'
    r = client.post(f'/club/{club_id}/championship/{draft_id}', data=edit_form,
                    follow_redirects=False)
    check('DR2: championship editor action=preview redirects to the preview page',
          r.status_code == 302
          and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}/championship/{draft_id}/preview',
          f"loc={r.headers.get('Location')}")

    r = client.get(f'/club/{club_id}/championship/{draft_id}/preview')
    _prev_html = r.get_data(as_text=True)
    check('DR2: championship preview renders summary + start-time form',
          r.status_code == 200
          and 'dr3-champ__event' in _prev_html
          and 'name="start_at_epoch"' in _prev_html
          and f'action="/club/{club_id}/championship/{draft_id}/submit"' in _prev_html,
          f'status={r.status_code}')

    r = client.post(f'/club/{club_id}/championship/{draft_id}/discard',
                    follow_redirects=False)
    check('DR2: championship discard returns to the club page',
          r.status_code == 302 and r.headers.get('Location', '').rstrip('/') == f'/club/{club_id}',
          f"loc={r.headers.get('Location')}")
    with app.app_context():
        from app.clubs import get_draft
        check('DR2: championship discard removes the draft row',
              get_draft(draft_id) is None, '')

    # ---- DR2: install page (download CTA + no-auth note + feature list) ----
    r = client.get('/install')
    _inst_html = r.get_data(as_text=True)
    check('DR2: install page renders the download CTA',
          r.status_code == 200
          and 'class="dr2-btn"' in _inst_html
          and '>Download<' in _inst_html, f'status={r.status_code}')
    check('DR2: install page explains the no-DR3-auth limitations',
          'clubs will not work' in _inst_html
          and 'will not upload' in _inst_html, '')
    check('DR2: install page lists what LO adds',
          all(item in _inst_html for item in (
              'Legacy Overhaul adds:', '34 cars from previous DiRT games.',
              'Improved Pikes Peak from DR1, in both Asphalt, Mixed and Gravel.',
              'Full online leaderboards and club integration with DR3.',
              'Native Triple Screen support.', 'Photo mode.', 'VR improvements.',
              'reworked TAA', 'Optional Copilot radio effect for cars with only 1 seat.',
              'DR1 soundtrack and camera style.',
              'Staggered starts with AI opponents live on track.',
              'New FFB models (Original, Revised, Simulation)',
              '1 kHz FFB update rate.', 'and much more!')), '')

    # ---- DR2: /upload page (whitelisted) + versioned LO releases + endpoint ----
    import io as _io
    import zipfile as _zipfile

    from app.models import DownloadAsset as _DA

    with app.app_context():
        create_user('Agersi', 'agersi@example.com', 'password123', email_verified=True)

    # The mod's update check before anything is published.
    r = client.get('/api/lo/version')
    check('DR2 lo-version: empty area answers 200 JSON ok:false',
          r.status_code == 200
          and (r.headers.get('Content-Type') or '').startswith('application/json')
          and r.get_json() == {'ok': False},
          f'status={r.status_code} body={r.data[:120]!r}')

    anon_client = app.test_client()   # the shared client is logged in by now
    r = anon_client.get('/upload', follow_redirects=False)
    check('DR2 upload: anonymous GET /upload redirects to login',
          r.status_code == 302 and '/login' in r.headers.get('Location', ''),
          f"status={r.status_code} loc={r.headers.get('Location')}")

    up_client = app.test_client()
    r = up_client.post('/login', data={'username': 'Agersi', 'password': 'password123'},
                       follow_redirects=False)
    check('DR2 upload: whitelisted account logs in', r.status_code == 302, f'status={r.status_code}')
    r = up_client.get('/upload')
    _up_html = r.get_data(as_text=True)
    check('DR2 upload: page renders empty state + upload form (no toggle yet)',
          r.status_code == 200
          and 'Nothing uploaded yet.' in _up_html
          and 'enctype="multipart/form-data"' in _up_html
          and '/upload/toggle' not in _up_html, f'status={r.status_code}')
    check('DR2 upload: page carries the XHR progress bar + submit hook',
          'id="upload-progress"' in _up_html
          and 'dr3-upload-progress__fill' in _up_html
          and 'xhr.upload.onprogress' in _up_html, f'status={r.status_code}')

    other_client = app.test_client()
    other_client.post('/login', data={'username': 'mirpilot', 'password': 'password123'})
    r = other_client.get('/upload')
    check('DR2 upload: logged-in non-whitelisted user gets 403',
          r.status_code == 403, f'status={r.status_code}')

    # Step 1: a zip carrying the package version file (nested folder).
    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('LegacyOverhaul/legacy_overhaul_version.json',
                    '{"mod": "Legacy Overhaul", "version": "0.96", "label": "BETA v0.96"}')
        zf.writestr('LegacyOverhaul/README.txt', 'smoke LO zip')
    zip_bytes = buf.getvalue()
    r = up_client.post('/upload/file', data={'file': (
        _io.BytesIO(zip_bytes), 'DR2 Legacy Overhaul BETA v0.96.zip')},
        content_type='multipart/form-data', follow_redirects=False)
    check('DR2 upload: zip staged (redirect to review)', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        _nrows = _DA.query.filter_by(key='lo').count()
    check('DR2 upload: staging creates no release row yet', _nrows == 0, '')
    check('DR2 upload: staged file on disk in UPLOAD_DIR',
          (Path(os.environ['UPLOAD_DIR']) / 'lo-staging.zip').read_bytes() == zip_bytes, '')
    r = up_client.get('/upload')
    _up_html = r.get_data(as_text=True)
    check('DR2 upload: review form pre-fills version + label from the package json',
          'name="version"' in _up_html and 'value="0.96"' in _up_html
          and 'name="label"' in _up_html and 'BETA v0.96' in _up_html, '')

    # Step 2: a malformed version is refused, staging kept for the retry.
    r = up_client.post('/upload/save', data={'version': '0.96 beta', 'label': 'BETA v0.96'},
                       follow_redirects=False)
    check('DR2 upload: malformed version refused on save', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        _nrows = _DA.query.filter_by(key='lo').count()
    check('DR2 upload: refused save stores nothing', _nrows == 0, '')

    # Step 2 (again): the leading v is stripped before saving.
    r = up_client.post('/upload/save', data={'version': 'v0.96', 'label': 'BETA v0.96'},
                       follow_redirects=False)
    check('DR2 upload: save accepted (leading v stripped)', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        _asset = _DA.query.filter_by(key='lo').first()
        _row_ok = (_asset is not None and _asset.published is True
                   and _asset.version == '0.96' and _asset.label == 'BETA v0.96'
                   and _asset.filename == 'DR2 Legacy Overhaul BETA v0.96.zip'
                   and _asset.size_bytes == len(zip_bytes)
                   and _asset.uploaded_by == 'Agersi'
                   and _asset.published_at is not None)
    check('DR2 upload: release row recorded (published, version, label, uploader)', _row_ok, '')
    check('DR2 upload: zip stored on disk as lo-<version>.zip',
          (Path(os.environ['UPLOAD_DIR']) / 'lo-0.96.zip').read_bytes() == zip_bytes, '')

    # The endpoint now answers the latest published version (spec §3).
    r = client.get('/api/lo/version')
    _vbody = r.get_data(as_text=True)
    _vjson = r.get_json() or {}
    check('DR2 lo-version: 200 JSON with the latest version as a string',
          r.status_code == 200 and _vjson.get('ok') is True
          and isinstance(_vjson.get('version'), str) and _vjson['version'] == '0.96',
          f'body={_vbody[:160]!r}')
    check('DR2 lo-version: "version" key exactly once, body under 4 KB',
          _vbody.count('"version"') == 1 and len(_vbody.encode()) < 4096,
          f'len={len(_vbody)} count={_vbody.count(chr(34) + "version" + chr(34))}')
    check('DR2 lo-version: label + published (ISO Z) + url + cache header',
          _vjson.get('label') == 'BETA v0.96'
          and str(_vjson.get('published', '')).endswith('Z')
          and (_vjson.get('url') or '').endswith('/files/lo-0.96.zip')
          and r.headers.get('Cache-Control') == 'public, max-age=300',
          f'body={_vbody[:200]!r}')

    # Install page + downloads wired to the release.
    r = client.get('/install')
    _inst_html = r.get_data(as_text=True)
    check('DR2 install: Download button links to /download/lo once a release is live',
          '<a href="/download/lo" class="dr2-btn">Download</a>' in _inst_html, '')
    check('DR2 install: latest version line shown', 'Latest release: v0.96' in _inst_html, '')
    # /download/lo does the DB lookup + file check, then 302s to the nginx
    # static location; the Flask fallback route serves the same path.
    r = client.get('/download/lo')
    check('DR2 upload: /download/lo 302s to the static release file',
          r.status_code == 302 and r.headers.get('Location', '').endswith('/files/lo-0.96.zip'),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    r = client.get('/files/lo-0.96.zip')
    _cd = r.headers.get('Content-Disposition') or ''
    check('DR2 upload: static release file serves the latest bytes as an attachment',
          r.status_code == 200 and r.data == zip_bytes
          and 'attachment' in _cd and 'DR2 Legacy Overhaul BETA v0.96.zip' in _cd,
          f'status={r.status_code} cd={_cd}')

    r = client.get('/downloads')
    _dl_html = r.get_data(as_text=True)
    check('DR2 downloads: page lists the published release with a versioned link',
          r.status_code == 200 and 'v0.96' in _dl_html and '/download/lo/0.96' in _dl_html,
          f'status={r.status_code}')

    # A second upload must be strictly HIGHER than the current latest.
    buf2 = _io.BytesIO()
    with _zipfile.ZipFile(buf2, 'w') as zf:
        zf.writestr('legacy_overhaul_version.json', '{"version": "0.95"}')
    zip2_bytes = buf2.getvalue()
    up_client.post('/upload/file', data={'file': (
        _io.BytesIO(zip2_bytes), 'LO v0.95.zip')}, content_type='multipart/form-data')
    r = up_client.post('/upload/save', data={'version': '0.95', 'label': ''},
                       follow_redirects=False)
    check('DR2 upload: version not higher than latest refused', r.status_code == 302, f'status={r.status_code}')
    with app.app_context():
        _nrows = _DA.query.filter_by(key='lo').count()
    check('DR2 upload: refused older version stores nothing', _nrows == 1, '')

    # Filename fallback: no package json -> version from the file-name tail.
    buf3 = _io.BytesIO()
    with _zipfile.ZipFile(buf3, 'w') as zf:
        zf.writestr('README.txt', 'no json in this one')
    zip3_bytes = buf3.getvalue()
    up_client.post('/upload/file', data={'file': (
        _io.BytesIO(zip3_bytes), 'DR2 Legacy Overhaul v0.96.1.zip')},
        content_type='multipart/form-data')
    r = up_client.get('/upload')
    check('DR2 upload: version suggested from the file name when the json is absent',
          'value="0.96.1"' in r.get_data(as_text=True), '')
    up_client.post('/upload/save', data={'version': '0.96.1', 'label': ''})
    with app.app_context():
        _a2 = _DA.query.filter_by(key='lo', version='0.96.1').first()
        _id2 = _a2.id if _a2 else None
    check('DR2 upload: 0.96.1 saved and now the latest', _a2 is not None and _a2.published, '')
    r = client.get('/api/lo/version')
    check('DR2 lo-version: latest follows version order, not upload date',
          (r.get_json() or {}).get('version') == '0.96.1', f'body={r.data[:120]!r}')

    # Unpublish the broken 0.96.1 -> latest rolls back to 0.96.
    r = up_client.post('/upload/toggle', data={'id': _id2}, follow_redirects=False)
    check('DR2 upload: unpublish accepted', r.status_code == 302, f'status={r.status_code}')
    r = client.get('/api/lo/version')
    check('DR2 lo-version: unpublish rolls latest back to the previous number',
          (r.get_json() or {}).get('version') == '0.96', f'body={r.data[:120]!r}')
    r = client.get('/download/lo/0.96.1')
    check('DR2 upload: unpublished version no longer downloadable', r.status_code == 404, f'status={r.status_code}')
    up_client.post('/upload/toggle', data={'id': _id2})
    r = client.get('/api/lo/version')
    check('DR2 lo-version: republish restores the latest',
          (r.get_json() or {}).get('version') == '0.96.1', f'body={r.data[:120]!r}')

    # Version-specific + malformed download URLs.
    r = client.get('/download/lo/0.96')
    check('DR2 upload: versioned download 302s to its static file',
          r.status_code == 302 and r.headers.get('Location', '').endswith('/files/lo-0.96.zip'),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    r = client.get('/download/lo/0.9')
    check('DR2 upload: malformed version in the URL 404s', r.status_code == 404, f'status={r.status_code}')

    # Wrong extension / fake archive are rejected before anything is stored.
    r = up_client.post('/upload/file', data={'file': (
        _io.BytesIO(b'not a zip'), 'notes.txt')},
        content_type='multipart/form-data', follow_redirects=False)
    check('DR2 upload: non-zip filename rejected', r.status_code == 302, f'status={r.status_code}')
    r = up_client.post('/upload/file', data={'file': (
        _io.BytesIO(b'PK fake'), 'fake.zip')},
        content_type='multipart/form-data', follow_redirects=False)
    with app.app_context():
        _nrows = _DA.query.filter_by(key='lo').count()
    check('DR2 upload: rejected files never create releases', _nrows == 2, '')

    # Leave both releases published — render_check pins the install page and
    # /download/lo against a live latest.
    r = client.get('/download/lo')
    check('DR2 upload: /download/lo 302s to the latest published static file',
          r.status_code == 302 and r.headers.get('Location', '').endswith('/files/lo-0.96.1.zip'),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    r = client.get('/files/lo-0.96.1.zip')
    check('DR2 upload: static release file serves the latest published bytes',
          r.status_code == 200 and r.data == zip3_bytes, f'status={r.status_code}')

    print()
    if failures:
        print(f'{len(failures)} FAILURES: {failures}')
        return 1
    print('ALL SMOKE TESTS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
