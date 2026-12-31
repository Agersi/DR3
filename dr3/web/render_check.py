"""Render check: GET every page and assert expected status codes + markup pins.

The DR2 kit owns the root; the old dark-rally design (/old) and the legacy
/preview/* URLs are gone, so every pin below targets a root-level route.

Run AFTER smoke_test.py (it reuses smoke.db and the smokedriver account it creates).
    .venv\\Scripts\\python.exe smoke_test.py
    .venv\\Scripts\\python.exe render_check.py
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if not (HERE / 'smoke.db').exists():
    print('smoke.db not found — run smoke_test.py first.')
    raise SystemExit(1)
os.environ['SECRET_KEY'] = 'smoke-test-key'
os.environ['DATABASE_URL'] = f'sqlite:///{HERE / "smoke.db"}'
os.environ['CRON_API_KEY'] = 'smoke-cron-key'
os.environ['DR3_DISABLE_CSRF'] = '1'
# Same scratch dir smoke_test.py uploaded the LO zip into (it leaves it live).
os.environ['UPLOAD_DIR'] = str(HERE / 'smoke_uploads')
os.environ.pop('SESSION_COOKIE_SECURE', None)

sys.path.insert(0, str(HERE))

from app import create_app  # noqa: E402
from app.db import db  # noqa: E402
from app.models import Club, Event  # noqa: E402


def main() -> int:
    app = create_app()
    client = app.test_client()
    failures = []

    def check(name, cond, extra=''):
        print(f'[{"ok" if cond else "FAIL"}] {name}' + (f' — {extra}' if extra and not cond else ''))
        if not cond:
            failures.append(name)

    with app.app_context():
        club = Club.query.filter_by(name='Smoke Crew').first()
        club_id = club.id if club else None
        event_ids = [e.id for e in Event.query.all()]

    # ── anonymous root pages ───────────────────────────────────────────────
    anon_pages = [('/', 200), ('/clubs', 200), ('/install', 200), ('/about', 200),
                  ('/login', 200), ('/register', 200), ('/forgot_password', 200),
                  ('/vehicles', 200), ('/leaderboard', 200), ('/ghost', 200),
                  ('/drivers', 200), ('/downloads', 200), ('/event', 200),
                  ('/static/logo.png', 200), ('/static/dr2/splash.png', 200),
                  ('/static/dr2/dr2-ui.css', 200), ('/static/dr2/dr2-site.css', 200),
                  ('/robots.txt', 200), ('/sitemap.xml', 200)]
    for path, want in anon_pages:
        r = client.get(path)
        check(f'anon GET {path}', r.status_code == want, f'status={r.status_code}')

    # /club index bounces to the first visible club page (token-generated id).
    r = client.get('/club', follow_redirects=False)
    check('anon GET /club -> 302 to the first visible club',
          r.status_code == 302 and re.match(r'^/club/[a-z0-9-]+$', r.headers.get('Location') or '') is not None,
          f"status={r.status_code} loc={r.headers.get('Location')}")

    # The old design (/old) and the legacy /preview/* URLs are gone: 404.
    for path in ('/old/', '/old/clubs', '/old/install', '/old/login', '/old/event/1',
                 '/preview/forgot_password', '/preview/leaderboard'):
        r = client.get(path)
        check(f'GET {path} -> 404 (removed)', r.status_code == 404, f'status={r.status_code}')

    # Per-event pages are gone too — /event is a single fixed results page.
    for eid in event_ids[:3]:
        r = client.get(f'/event/{eid}')
        check(f'GET /event/{eid} -> 404 (removed)', r.status_code == 404, f'status={r.status_code}')

    # ── 404 page + base chrome ─────────────────────────────────────────────
    nf = client.get('/nope').get_data(as_text=True)
    check('404 renders the DR2 off-course page',
          'Off course. That page does not exist.' in nf, '')

    home = client.get('/').get_data(as_text=True)
    check('base chrome: DR2 body + kit statics',
          '<body class="dr2 dr2-backdrop">' in home
          and '/static/logo.png' in home
          and 'dr2/dr2-ui.css' in home
          and 'dr2/dr2-site.css' in home
          and 'dr2/dr2.js' in home, '')
    check('base chrome: topbar brand + nav (anon)',
          '<a class="dr2-brand" href="/">DR<b>3</b></a>' in home
          and '>Home</a>' in home and '>Clubs</a>' in home
          and '>Vehicles</a>' in home and '>Leaderboard</a>' in home
          and '>Log in</a>' in home and '>Register</a>' in home, '')
    check('base chrome: footer links + legal line',
          'DR3 - The backend server for LegacyOverhaul' in home
          and 'github.com/Agersi/DR3' in home
          and 'ko-fi.com/agersi' in home
          and 'twitch.tv/agersi' in home
          and 'discord.com/invite/U3h9dWGgGY' in home
          and '>Join the community</a>' in home
          and 'DiRT Rally 2.0 is a trademark of Codemasters; DR3 is not affiliated with Codemasters or EA.' in home, '')
    check('home: indexable (no noindex meta)',
          'content="noindex, nofollow"' not in home, '')

    # ── home page pins ─────────────────────────────────────────────────────
    check('home: header + subtitle + anon CTA row',
          '<div class="dr2-header">DR3</div>' in home
          and 'DiRT Rally 2.0 · Community club server' in home
          and '<a class="dr2-btn" href="/clubs">Browse clubs</a>' in home
          and '<a class="dr2-btn" href="/install">Install the mod</a>' in home
          and '<a class="dr2-btn" href="/register">Register</a>' in home, '')
    check('home: stat cards (labels + link targets; values are time-dependent)',
          '<a class="dr3-stat" href="/drivers">' in home
          and '<a class="dr3-stat" href="/clubs">' in home
          and '<a class="dr3-stat" href="/clubs?active=1">' in home
          and 'Kilometres driven' in home and 'Stages driven' in home
          and 'Survival rate' in home and 'Days without a Terminal Damage' in home
          and '<span class="dr3-stat__sub">' in home, '')
    check('home: recent-times table head + live hydration tbody',
          '<tr><th>Driver</th><th>Event</th><th>Vehicle</th><th class="dr3-al-center">Tyres</th>'
          '<th class="dr3-al-center">Spares</th><th class="dr3-al-center">Input</th>'
          '<th class="dr3-al-center">Camera</th><th class="dr3-al-right">Time</th>'
          '<th class="dr3-al-right">Posted</th></tr>' in home
          and '<tbody id="recent-times-body" data-url="/api/home/recent-times" '
              'data-offset="10" data-limit="25">' in home
          and 'data-done' not in home, '')
    check('home: community cards',
          '<div class="dr3-card__title">Donate</div>' in home
          and '<div class="dr3-card__title">Twitch</div>' in home
          and '<div class="dr3-card__title">Discord</div>' in home, '')

    # ── clubs list (anon) ──────────────────────────────────────────────────
    clubs_html = client.get('/clubs').get_data(as_text=True)
    check('clubs: results heading + Smoke Crew card',
          'All clubs' in clubs_html
          and f'<a class="dr3-title-link" href="/club/{club_id}">Smoke Crew</a>' in clubs_html, '')

    # ── leaderboard (default view) ─────────────────────────────────────────
    lb = client.get('/leaderboard').get_data(as_text=True)
    check('leaderboard: filter form + mode radios + collapsible extras',
          '<form id="lb-form" class="dr3-panel" method="get"' in lb
          and '<input type="radio" name="mode" value="times" checked><span>Best times</span>' in lb
          and '<input type="radio" name="mode" value="distance"><span>Distance driven</span>' in lb
          and 'id="lb-more-btn"' in lb
          and 'id="lb-extra-row"' in lb, '')
    check('leaderboard: times board box + stable thead segments',
          '<div class="lb-table dr3-times" id="lb-board-box">' in lb
          and '<table class="dr2-table" id="lb-board-table">' in lb
          and '<tr><th class="is-pos">#</th><th>Driver</th><th>Vehicle</th>'
              '<th class="is-num dr3-al-right">Deg.</th><th class="dr3-al-center">Tyres</th>'
              '<th class="is-num dr3-al-center">Spares</th><th class="dr3-al-center">Input</th>'
              '<th class="dr3-al-center">Camera</th><th class="dr3-al-center">Source</th>' in lb
          and '<th class="is-num">Time</th><th class="is-num">Diff 1st</th><th class="dr3-al-center">Ghost</th>' in lb, '')
    check('leaderboard: board JS hydrates from the script root',
          "var STATIC = '/static/';" in lb, '')

    ldb = client.get('/leaderboard?mode=distance').get_data(as_text=True)
    check('leaderboard: distance board thead + driver rows',
          '<tr><th class="is-pos">#</th><th>Driver</th><th class="is-num">Stages</th><th class="is-num">Distance</th></tr>' in ldb
          and '/profile/smokedriver' in ldb, '')

    # stage-11 deep link — byte-exact row pins (build/lb11_rows.txt), including
    # the ink-dash splits for the splitless car. data-at is time-dependent: skip.
    # The smoke fixture stores its TT rows under the short track id '11', which
    # is not a catalog Track — the board renders but stage_info() is empty, so
    # no info chips do. A real catalog stage (580) shows the full chip row.
    lb580 = client.get('/leaderboard?stage=580&conditions=5').get_data(as_text=True)
    check('leaderboard: real-stage deep link renders the info chips',
          '<span class="dr3-chip dr3-chip--accent">Stage: Descenso por carretera</span>' in lb580
          and '<span class="dr3-chip">Spain</span>' in lb580
          and '<span class="dr3-chip">Length: 4.58 km</span>' in lb580, '')
    lb11 = client.get('/leaderboard?stage=11&conditions=5').get_data(as_text=True)
    row_pins = [
        # row 1 — smokedriver, car 2, with splits
        '<td class="is-pos">1</td>',
        '<td><img class="flag" src="/static/flags/sweden-flag.png" alt="" loading="lazy"><a href="/profile/smokedriver">Smoke Driver</a></td>',
        '<td>Vehicle 2</td>',
        '<td class="is-num">6:40.000</td>',
        '<td class="is-num">—</td>',
        '<a class="dr3-chip" href="/ghost?stage=11&amp;car=&amp;conditions=&amp;u=smokedriver&amp;vid=2&amp;phy=orig">Ghost</a>',
        '<td class="is-num split-col dr3-al-right">101.000</td><td class="is-num split-col dr3-al-right">100.500</td>',
        # row 2 — smokedriver, car 9, without splits (ink dashes)
        '<td class="is-pos">2</td>',
        '<td>Vehicle 9</td>',
        '<td class="is-num">15:00.000</td>',
        '<td class="is-num">+8:20.000</td>',
        '<td class="is-num split-col dr3-al-right"><span class="ink">—</span></td><td class="is-num split-col dr3-al-right"><span class="ink">—</span></td>',
    ]
    check('leaderboard: stage-11 board rows (byte-exact pins)',
          all(s in lb11 for s in row_pins),
          str([s for s in row_pins if s not in lb11]))

    # ── drivers page ───────────────────────────────────────────────────────
    drv = client.get('/drivers').get_data(as_text=True)
    check('drivers: header + registered count item',
          '<div class="dr2-header">Drivers</div>' in drv
          and '<span class="dr2-info__label">Registered</span>' in drv, '')
    check('drivers: 5-column board head (pct + account age, no Clubs col)',
          '<tr><th>Driver</th><th>Stages driven</th><th>Stages completed</th><th>Distance</th><th>Account age</th></tr>' in drv
          and '<th>Clubs</th>' not in drv, '')
    check('drivers: profile-linked rows + completion pct cell',
          '<tr class="board-row" data-url="/profile/smokedriver">' in drv
          and '<tr class="board-row" data-url="/profile/secondpilot">' in drv
          and re.search(r'<td class="is-num">\d+ \(\d+%\)</td>', drv) is not None, '')

    # ── profiles ───────────────────────────────────────────────────────────
    # secondpilot carries the smoke profile fixture (5 runs, 80% completed,
    # top-3 cars/locations) — pin the rendered values.
    prof2 = client.get('/profile/secondpilot').get_data(as_text=True)
    check('profile: secondpilot info bar + driving card (smoke fixture)',
          '<div class="dr2-header">Second Pilot</div>' in prof2
          and '<span class="dr2-info__value">@secondpilot</span>' in prof2
          and 'finland-flag.png' in prof2
          and '<span class="dr2-info__label">Member since</span>' in prof2
          and '<h2 class="dr3-card__title">Driving</h2>' in prof2
          and '<td>5<span class="dr3-dim"> (80% completed)</span></td>' in prof2, '')
    check('profile: secondpilot top-3 cars/locations topline rows',
          '<div class="dr3-topline"><a href="/vehicles?vehicle=566">Audi S1 EKS RX Quattro (RX Supercars)</a><span>30.0 km</span></div>' in prof2
          and '<div class="dr3-topline"><a href="/vehicles?vehicle=580">Peugeot 208 WRX (RX Supercars 2019)</a><span>20.0 km</span></div>' in prof2
          and '<div class="dr3-topline">Monte Carlo<span>30.0 km</span></div>' in prof2, '')
    check('profile: secondpilot Records card (empty state)',
          '<h2 class="dr3-card__title">Records</h2>' in prof2
          and 'Fastest in class' in prof2 and 'Fastest overall' in prof2
          and 'No stages yet.' in prof2, '')

    prof = client.get('/profile/smokedriver').get_data(as_text=True)
    check('profile: smokedriver driving card (topline + play chips)',
          '<h2 class="dr3-card__title">Driving</h2>' in prof
          and 'class="dr3-topline"' in prof and 'class="dr3-chips"' in prof, '')
    check('profile: smokedriver Records card (rows or empty state)',
          '<h2 class="dr3-card__title">Records</h2>' in prof
          and 'Fastest in class' in prof and 'Fastest overall' in prof
          and ('vf-loc' in prof or 'No stages yet.' in prof), '')
    check('profile: Records stage links use the leaderboard deep-link format',
          re.search(r'<a href="/leaderboard\?stage=\d+(?:&car=class-\d+)?"', prof) is not None
          or 'No stages yet.' in prof, '')

    # ── vehicles / about / event ───────────────────────────────────────────
    veh = client.get('/vehicles').get_data(as_text=True)
    check('vehicles: car picker + tabs',
          '<div class="dr2-header">Vehicles</div>' in veh
          and 'id="vf-select"' in veh
          and 'data-tab="leaderboards"' in veh and 'data-tab="tunes"' in veh
          and 'data-tab="liveries"' in veh, '')

    about = client.get('/about').get_data(as_text=True)
    check('about: header + sections',
          '<div class="dr2-header">About DR3</div>' in about
          and '<h3>How it works</h3>' in about
          and '<h3>Your token</h3>' in about, '')

    ev = client.get('/event').get_data(as_text=True)
    check('event: single results page (tabs + panes)',
          'id="evTabs"' in ev
          and 'data-pane="standings"' in ev and 'data-pane="stage"' in ev
          and 'id="pane-standings"' in ev and 'id="pane-stage" hidden' in ev
          and '<span class="dr2-key">Q</span><span class="dr2-key">E</span> Cycle Tabs' in ev, '')

    # ── install page (LO-mod flow) ─────────────────────────────────────────
    inst = client.get('/install').get_data(as_text=True)
    check('install: LO-flow header + intro',
          '<div class="dr2-header">Getting started</div>' in inst
          and 'LegacyOverhaul (LO) is a mod for DiRT Rally 2.0' in inst, '')
    check('install: Download CTA links to the published release',
          '<a href="/download/lo" class="dr2-btn">Download</a>' in inst
          and 'Latest release: v0.96.1' in inst, '')
    check('install: no-DR3 note + exact featlist bullets',
          '<h3>Using LO without DR3</h3>' in inst
          and '<h3>Legacy Overhaul adds:</h3>' in inst
          and '<ul class="dr3-featlist">' in inst
          and '<li>34 cars from previous DiRT games.</li>' in inst
          and '<li>Improved Pikes Peak from DR1, in both Asphalt, Mixed and Gravel.</li>' in inst
          and '<li>New FFB models (Original, Revised, Simulation)</li>' in inst
          and '<li>and much more!</li>' in inst, '')

    # DR2 root /upload page: anonymous bounces to login; the smoke suite's
    # upload section leaves a live LO zip behind for these two pins.
    r = client.get('/upload', follow_redirects=False)
    check('anon GET /upload -> 302 to login',
          r.status_code == 302 and '/login' in r.headers.get('Location', ''),
          f"status={r.status_code} loc={r.headers.get('Location')}")
    html = client.get('/install').get_data(as_text=True)
    check('DR2 install: Download button links to the uploaded LO zip',
          '<a href="/download/lo" class="dr2-btn">Download</a>' in html, '')
    # /download/lo now only does the DB lookup + file check, then 302s to the
    # nginx static location (Flask fallback route serves the same path).
    r = client.get('/download/lo')
    check('anon GET /download/lo 302s to the static release file',
          r.status_code == 302 and '/files/lo-0.96.1.zip' in r.headers.get('Location', ''),
          f'status={r.status_code} loc={r.headers.get("Location")}')
    r = client.get('/files/lo-0.96.1.zip')
    check('anon GET static release file serves the zip as an attachment',
          r.status_code == 200
          and 'attachment' in (r.headers.get('Content-Disposition') or ''),
          f'status={r.status_code}')

    # DR2 root /downloads page + public LO version endpoint (the smoke suite
    # leaves two published releases behind: 0.96 and the latest 0.96.1).
    r = client.get('/downloads')
    html = r.get_data(as_text=True)
    # v0.96 is a prefix of v0.96.1 — match the standalone 0.96 row with a regex.
    _m_old = re.search(r'v0\.96(?![.\d])', html)
    check('DR2 downloads: lists both published releases, latest first',
          r.status_code == 200
          and 'v0.96.1' in html and _m_old is not None
          and html.find('v0.96.1') < _m_old.start()   # latest row first
          and '/download/lo/0.96.1' in html and '/download/lo/0.96' in html,
          f'status={r.status_code}')
    r = client.get('/api/lo/version')
    _vjson = r.get_json() or {}
    check('DR2 lo-version: public endpoint answers the latest version as a string',
          r.status_code == 200 and _vjson.get('ok') is True
          and isinstance(_vjson.get('version'), str) and _vjson['version'] == '0.96.1'
          and r.get_data(as_text=True).count('"version"') == 1,
          f'status={r.status_code} body={r.data[:160]!r}')

    # DR2 root /ghost viewer: picker form + board table + canvas viewer all
    # server-rendered; the board rows are fetched client-side from
    # /api/ghosts/board, so the tbody starts as a Loading row.
    r = client.get('/ghost?stage=580&conditions=5')
    gh_html = r.get_data(as_text=True)
    check('DR2 ghost: picker + board + viewer containers render',
          r.status_code == 200
          and 'id="gh-form"' in gh_html
          and 'id="gh-board-body"' in gh_html
          and 'id="gh-map"' in gh_html
          and 'id="gh-delta"' in gh_html
          and '<option value="580" selected' in gh_html,
          f'status={r.status_code}')

    # ── robots / sitemap ───────────────────────────────────────────────────
    rob = client.get('/robots.txt').get_data(as_text=True)
    check('robots: allows all crawlers',
          'User-agent: *' in rob and 'Allow: /' in rob, '')
    sm = client.get('/sitemap.xml').get_data(as_text=True)
    check('sitemap: urlset of root pages',
          '<urlset' in sm and '</urlset>' in sm, '')

    # ── auth: login + logged-in chrome ─────────────────────────────────────
    r = client.post('/login', data={'username': 'smokedriver', 'password': 'password123'}, follow_redirects=False)
    check('login -> redirect to home',
          r.status_code == 302 and r.headers.get('Location') == '/',
          f"status={r.status_code} loc={r.headers.get('Location')}")

    auth_home = client.get('/').get_data(as_text=True)
    check('home auth: CTA row swaps Register for Account',
          '<a class="dr2-btn" href="/account">Account</a>' in auth_home
          and '<a class="dr2-btn" href="/register">Register</a>' not in auth_home, '')
    check('auth chrome: nav Account + Log out form',
          '>Account</a>' in auth_home and '<button type="submit">Log out</button>' in auth_home, '')

    # ── account page ───────────────────────────────────────────────────────
    acc = client.get('/account').get_data(as_text=True)
    check('account: header + verified email info bar',
          '<div class="dr2-header">Smoke Driver</div>' in acc
          and 'Verified' in acc, '')
    check('account: notifications card (list or empty state)',
          '>Notifications' in acc
          and ('dr3-notif__row' in acc or 'No notifications.' in acc), '')
    check('account: game token card (masked value + revoke/replace)',
          'class="dr3-token" data-token="dr3_' in acc
          and '<code id="dr3TokenValue">' in acc
          and 'token_revoke' in acc and 'token_replace' in acc, '')
    check('account: my clubs link back to the club page',
          f'/club/{club_id}' in acc and 'Smoke Crew' in acc, '')
    check('account: noindex (private page)',
          'content="noindex, nofollow"' in acc, '')

    # ── club detail (owner view) ───────────────────────────────────────────
    det = client.get(f'/club/{club_id}').get_data(as_text=True)
    check('club: menu bar with owner tabs',
          '<nav class="club-menu">' in det
          and '<span class="club-title">Smoke Crew</span>' in det
          and 'data-tab="events">Events</a>' in det
          and 'data-tab="new-championship">New Championship</a>' in det
          and 'data-tab="invites">Invites</a>' in det
          and 'data-tab="management">Management</a>' in det, '')
    check('club: events board shell (selector + strip + toggles + state)',
          'id="champ-selector"' in det
          and 'id="champ-prev"' in det and 'id="champ-next"' in det
          and '<div class="round-strip" id="round-strip"></div>' in det
          and 'data-mode="stage">Stage</button>' in det
          and 'data-mode="overall">Overall</button>' in det
          and '<div class="stage-bar" id="stage-bar" hidden></div>' in det
          and '<script type="application/json" id="board-state">' in det
          and '"mode": "stage"' in det, '')
    check('club: board + standings loading state',
          '<tr class="board-empty"><td colspan="11">Loading…</td></tr>' in det
          and '<h2 class="standings-title">Championship Standings</h2>' in det
          and '<tr class="board-empty"><td colspan="3">Loading…</td></tr>' in det
          and "Power-stage bonus: the top five finishers of each round's final stage earn +5 / +4 / +3 / +2 / +1, shown in brackets." in det, '')
    check('club: members head + owner chip',
          '<h2>Members (' in det
          and '<span class="chip chip-accent">Owner</span>' in det, '')
    check('club: invites tab offers create (link revoked at end of smoke)',
          '<h2>Invite Link</h2>' in det
          and '<button type="submit">Create invite link</button>' in det, '')
    check('club: management tab settings + delete',
          '<h2>Club settings</h2>' in det and 'Delete club' in det, '')

    # ── round-strip site-layer CSS (raised above the opaque window) ────────
    css = client.get('/static/dr2/dr2-site.css').get_data(as_text=True)
    check('css: round location label raised above the two-line window',
          '.dr3-clubpage .round-loc' in css and 'bottom: calc(60 * var(--px));' in css, '')
    check('css: round window keeps an opaque backdrop',
          'rgb(0 0 0 / .68)' in css, '')

    # ── championship builder (owner) ───────────────────────────────────────
    r = client.post(f'/club/{club_id}/championship/new', data={'num_events': '2', 'num_stages': '3', 'physics': ['orig', 'rev', 'sim', 'epm']}, follow_redirects=False)
    check('champ new -> redirect to the draft edit page',
          r.status_code == 302 and re.match(rf'^/club/{club_id}/championship/champ-draft-[0-9a-f]{{8}}$', r.headers.get('Location') or ''),
          f"status={r.status_code} loc={r.headers.get('Location')}")
    if r.status_code == 302:
        edit_path = r.headers['Location'].split('?')[0]
        r = client.get(edit_path)
        check(f'auth GET {edit_path}', r.status_code == 200, f'status={r.status_code}')
        _edit = r.get_data(as_text=True) if r.status_code == 200 else ''
        check('championship edit: per-event Tyres section (13 compounds per rally)',
              _edit.count('<h2>Tyres</h2>') == 2
              and _edit.count('name="events[0][tyre_compounds]"') == 13
              and _edit.count('name="events[1][tyre_compounds]"') == 13
              and 'Allowed Tyre Compounds \u2014 None Selected = Default Tyres for each location' in _edit,
              f'status={r.status_code}')
        draft_id = edit_path.rstrip('/').split('/')[-1]
        r = client.get(f'/club/{club_id}/championship/{draft_id}/preview')
        check('auth GET championship preview', r.status_code == 200, f'status={r.status_code}')
        _prev = r.get_data(as_text=True) if r.status_code == 200 else ''
        check('championship edit: per-rally default dry/wet tyre selects (13 options each, blank = game default)',
              _edit.count('name="events[0][tyre_default_dry]"') == 1
              and _edit.count('name="events[0][tyre_default_wet]"') == 1
              and _edit.count('name="events[1][tyre_default_dry]"') == 1
              and _edit.count('name="events[1][tyre_default_wet]"') == 1,
              f'status={r.status_code}')
        check('championship preview: no advanced tyre selects (defaults moved per-rally), per-rally Tyres column',
              '<h2>Tyre rules (Legacy Overhaul)</h2>' not in _prev
              and 'Default dry tyre' not in _prev
              and 'Default wet tyre' not in _prev
              and '<th>Tyres</th>' in _prev
              and _prev.count('tyre_compounds"') == 0,
              f'status={r.status_code}')
        r = client.post(f'/club/{club_id}/championship/{draft_id}/discard')
        check('champ draft discarded -> back to the club page',
              r.status_code == 302 and (r.headers.get('Location') or '').rstrip('/') == f'/club/{club_id}',
              f"status={r.status_code} loc={r.headers.get('Location')}")

    # ── logged-in clubs list: create-club panel visible ────────────────────
    clubs_auth = client.get('/clubs').get_data(as_text=True)
    check('clubs (auth): create-club panel visible',
          '<details class="dr3-panel dr3-createclub">' in clubs_auth, '')

    print()
    if failures:
        print(f'RENDER CHECK FAILED: {len(failures)} failure(s)')
        return 1
    print('ALL RENDER CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
