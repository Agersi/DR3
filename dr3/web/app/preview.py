"""Additive DR2-style design preview.

These routes render on the separate ``dr2_base.html`` template so the new DiRT
Rally 2.0 UI kit can be developed without touching the live site. They are
intentionally non-indexable (not in ``INDEXABLE_ENDPOINTS``) and use clearly
sample data. See ``docs/notes/redesign_plan.md``."""
from flask import Blueprint, redirect, render_template, url_for

from . import dr2_assets as A

preview_bp = Blueprint('preview', __name__)

# Fictional sample rows (names/times are made up), mirroring the style guide's
# DR3 leaderboard example so the page reads like the real thing.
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

# Championship results (event display name is the club's name, per convention).
# Rounds use real DR2/LO rally locations (game_data Location ids) so each round
# can show its staged location artwork.
_ROUNDS = [
    {'label': 'R1', 'location_id': 13},   # Finland
    {'label': 'R2', 'location_id': 5},    # Germany
    {'label': 'R3', 'location_id': 2},    # Greece
]


def _round_rows():
    """Round label + real location name + staged location-art URL."""
    return [
        {
            'label': r['label'],
            'name': A.dr2_location_name(r['location_id']),
            'img': A.dr2_location_url(r['location_id']),
        }
        for r in _ROUNDS
    ]
_STANDINGS = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'r1': '25', 'r2': '22', 'r3': '—', 'total': '47'},
    {'pos': '02', 'driver': 'M. Ferreira', 'r1': '22', 'r2': '25', 'r3': '—', 'total': '47'},
    {'pos': '03', 'driver': 'J. Okafor', 'r1': '18', 'r2': '19', 'r3': '—', 'total': '37'},
    {'pos': '04', 'driver': 'Agersi', 'r1': '19', 'r2': '15', 'r3': '—', 'total': '34', 'you': True},
    {'pos': '05', 'driver': 'T. Novak', 'r1': '15', 'r2': '16', 'r3': '—', 'total': '31'},
]
_STAGE = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '0', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:08.114', 'diff': '—'},
    {'pos': '02', 'driver': 'M. Ferreira', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '1', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:09.540', 'diff': '+00:01.426'},
    {'pos': '03', 'driver': 'J. Okafor', 'car': 'Peugeot 405 T16 Pikes Peak', 'tyres': 'Med', 'spares': '0', 'input': 'KB', 'camera': 'Chase', 'penalty': '+02s', 'time': '03:11.002', 'diff': '+00:02.888'},
    {'pos': '04', 'driver': 'Agersi', 'car': 'Peugeot 208 T16 Pikes Peak', 'tyres': 'Soft', 'spares': '2', 'input': 'Wheel', 'camera': 'Hood', 'penalty': '—', 'time': '03:13.090', 'diff': '+00:04.976', 'you': True},
    {'pos': '05', 'driver': 'T. Novak', 'car': 'Audi Sport quattro S1 Pikes Peak', 'tyres': 'Hard', 'spares': '0', 'input': 'KB', 'camera': 'Chase', 'penalty': '—', 'time': '03:14.661', 'diff': '+00:06.547'},
]

# Real LegacyOverhaul vehicles (game_data Vehicle ids) shown on the preview;
# top speed / power are illustrative sample specs, not sourced data.
_CAR_SAMPLES = [
    (480, '210 km/h', '380 hp'),   # Lancia 037 Evo 2 — Group B RWD
    (479, '240 km/h', '490 hp'),   # Peugeot 205 T16 Evo 2 — Group B 4WD
    (394, '220 km/h', '400 hp'),   # Ford Sierra Cosworth RS500 — H3 RWD
    (477, '200 km/h', '300 hp'),   # Lancia Delta HF Integrale — Group A
    (529, '190 km/h', '180 hp'),   # Ford Fiesta R5 — R5
    (502, '200 km/h', '460 hp'),   # Peugeot 208 WRX — RX Supercars
]


def _car_rows():
    """Vehicle rows for the preview: real name/class + staged card art."""
    rows = []
    for vid, top, power in _CAR_SAMPLES:
        cid = A.dr2_car_class_id(vid)
        rows.append({
            'id': vid,
            'name': A.dr2_car_name(vid),
            'class': A.dr2_class_label(cid),
            'class_icon': A.dr2_class_icon(cid, 'small'),
            'img': A.dr2_car_url(vid),
            'top': top,
            'power': power,
        })
    return rows

_DRIVERS = [
    {'driver': 'R. Lindqvist', 'stages': 312, 'completed': 289, 'distance': '4120 km'},
    {'driver': 'M. Ferreira', 'stages': 298, 'completed': 274, 'distance': '3890 km'},
    {'driver': 'J. Okafor', 'stages': 265, 'completed': 241, 'distance': '3410 km'},
    {'driver': 'Agersi', 'stages': 214, 'completed': 198, 'distance': '2860 km', 'you': True},
    {'driver': 'T. Novak', 'stages': 187, 'completed': 165, 'distance': '2390 km'},
    {'driver': 'K. Haraldsen', 'stages': 142, 'completed': 121, 'distance': '1780 km'},
]

# Clearly-sample token (not a live credential).
_TOKEN = 'dr3_1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d'


@preview_bp.get('/preview')
def index():
    return redirect(url_for('preview.home'))


@preview_bp.get('/preview/home')
def home():
    return render_template(
        'dr2_home.html',
        clubs=_CLUBS,
        recent=_ROWS[:5],
        stats=[
            {'value': '1,284', 'label': 'Drivers'},
            {'value': '36', 'label': 'Clubs'},
            {'value': '512,904', 'label': 'Kilometres driven'},
            {'value': '978,730', 'label': 'Miles driven'},
            {'value': '18,442', 'label': 'Stages driven'},
            {'value': '94.2%', 'label': 'Survival rate'},
        ],
    )


@preview_bp.get('/preview/clubs')
def clubs():
    return render_template('dr2_clubs.html', clubs=_CLUBS, total=len(_CLUBS))


@preview_bp.get('/preview/club')
def club():
    return render_template(
        'dr2_club.html',
        club=_CLUBS[0],
        members=_MEMBERS,
        event_name=_CLUBS[0]['name'],
        rounds=_round_rows(),
        standings=_STANDINGS,
    )


@preview_bp.get('/preview/event')
def event():
    return render_template(
        'dr2_event.html',
        event_name='Test Club',
        mode='Multi-Location Rally',
        window='Fri 18:00 → Sun 22:00 UTC',
        rounds=_round_rows(),
        standings=_STANDINGS,
        stage=_STAGE,
        entries=len(_STAGE),
    )


@preview_bp.get('/preview/leaderboard')
def leaderboard():
    return render_template('dr2_leaderboard.html', rows=_ROWS, entries=len(_ROWS))


@preview_bp.get('/preview/vehicles')
def vehicles():
    cars = _car_rows()
    return render_template('dr2_vehicles.html', cars=cars, total=len(cars))


@preview_bp.get('/preview/drivers')
def drivers():
    return render_template('dr2_drivers.html', drivers=_DRIVERS, total=len(_DRIVERS))


@preview_bp.get('/preview/account')
def account():
    return render_template(
        'dr2_account.html',
        username='Agersi',
        display_name='Agersi',
        token=_TOKEN,
        stats=[
            {'value': '214', 'label': 'Stages driven'},
            {'value': '2,860 km', 'label': 'Distance via DR3'},
            {'value': '2', 'label': 'Clubs'},
            {'value': '96', 'label': 'Sessions'},
        ],
    )


@preview_bp.get('/preview/install')
def install():
    # Blank DR2 shell only — real LO-mod + DR3_token instructions pending.
    return render_template('dr2_install.html')


@preview_bp.get('/preview/about')
def about():
    return render_template('dr2_about.html')
