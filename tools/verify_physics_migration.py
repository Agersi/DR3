"""Verify the best_times physics migration against a STALE 5-column schema.

Builds a throwaway SQLite DB shaped like production BEFORE item B (best_times
without the physics column, uq_best_times_key on the old 5 columns), seeds two
legacy rows, then boots create_app and checks:
  1. the physics column was added with default 'orig';
  2. legacy rows kept their data and now carry physics='orig';
  3. uq_best_times_key re-keyed to the 6-column set;
  4. a same-car/track/conditions/compound row under another physics model
     inserts fine (per-model bests);
  5. a true duplicate (same 6-tuple) is still rejected.

Run:  python tools\\verify_physics_migration.py [db-path]
(db-path defaults to build\\physics_migration_test.db, wiped first)
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / 'dr3' / 'web'
DB_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build' / 'physics_migration_test.db'
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    DB_PATH.unlink()

# --- stale production-shaped schema (pre-physics best_times) ---------------
conn = sqlite3.connect(DB_PATH)
conn.executescript('''
CREATE TABLE best_times (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vclass VARCHAR(8) NOT NULL,
    track VARCHAR(8) NOT NULL,
    conditions VARCHAR(8) NOT NULL,
    category INTEGER NOT NULL,
    username VARCHAR(64) NOT NULL,
    stage_time_ms BIGINT NOT NULL,
    vehicle_id INTEGER NOT NULL,
    livery_id INTEGER,
    tyre_compound INTEGER NOT NULL DEFAULT 0,
    using_wheel BOOLEAN,
    using_assists BOOLEAN,
    ghost_data_b64 TEXT,
    splits_json TEXT,
    run_id INTEGER,
    submitted_at DATETIME
);
CREATE UNIQUE INDEX uq_best_times_key ON best_times
    (vehicle_id, track, conditions, username, tyre_compound);
CREATE INDEX ix_best_times_username ON best_times (username);
CREATE INDEX ix_best_times_run_id ON best_times (run_id);
INSERT INTO best_times (vclass, track, conditions, category, username,
                        stage_time_ms, vehicle_id, livery_id, tyre_compound,
                        using_wheel, using_assists, ghost_data_b64)
VALUES ('101', '580', '5', 2, 'legacydriver', 160000, 532, 7777, 3,
        0, 1, 'bGVnYWN5'),
       ('101', '437', '5', 1, 'legacydriver', 95000, 513, NULL, 0,
        NULL, NULL, NULL);
''')
conn.commit()
conn.close()

# --- boot the app against it -------------------------------------------------
os.environ['SECRET_KEY'] = 'migration-verify-key'
os.environ['DATABASE_URL'] = f'sqlite:///{DB_PATH}'
os.environ['CRON_API_KEY'] = 'migration-verify-cron'
os.environ['DR3_DISABLE_CSRF'] = '1'
os.environ.pop('SESSION_COOKIE_SECURE', None)
sys.path.insert(0, str(WEB))

from sqlalchemy import inspect as sa_inspect  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import create_app  # noqa: E402
from app.db import db  # noqa: E402
from app.models import TimeTrialEntry  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, extra: str = '') -> None:
    print(f'[{"ok" if cond else "FAIL"}] {name}' + (f' — {extra}' if extra and not cond else ''))
    if not cond:
        failures.append(name)


app = create_app()
with app.app_context():
    insp = sa_inspect(db.engine)
    cols = {c['name'] for c in insp.get_columns('best_times')}
    check('physics column added', 'physics' in cols, f'cols={sorted(cols)}')

    legacy = db.session.query(TimeTrialEntry).filter_by(
        username='legacydriver').order_by(TimeTrialEntry.id).all()
    check('legacy rows kept (2)', len(legacy) == 2, f'n={len(legacy)}')
    check('legacy rows default to orig',
          all(r.physics == 'orig' for r in legacy),
          f'physics={[r.physics for r in legacy]}')
    first = legacy[0] if legacy else None
    check('legacy row data intact (time/ghost/livery)',
          first is not None and first.stage_time_ms == 160000
          and first.ghost_data_b64 == 'bGVnYWN5' and first.livery_id == 7777,
          f'{first.stage_time_ms if first else None} {first.ghost_data_b64 if first else None} '
          f'{first.livery_id if first else None}')

    ix = next((i for i in insp.get_indexes('best_times')
               if i['name'] == 'uq_best_times_key'), None)
    check('uq_best_times_key re-keyed to 6 columns',
          ix is not None and set(ix['column_names']) == {
              'vehicle_id', 'track', 'conditions', 'username',
              'tyre_compound', 'physics'},
          f'ix={ix["column_names"] if ix else None}')

    # per-model best: same 5-tuple, another physics model -> new row allowed
    db.session.add(TimeTrialEntry(
        vclass='101', track='580', conditions='5', category=2,
        username='legacydriver', stage_time_ms=150000, vehicle_id=532,
        livery_id=6001, tyre_compound=3, physics='epm'))
    db.session.commit()
    epm = db.session.query(TimeTrialEntry).filter_by(
        username='legacydriver', vehicle_id=532, track='580',
        conditions='5', tyre_compound=3, physics='epm').all()
    check('same key under another physics model inserts (per-model best)',
          len(epm) == 1 and epm[0].stage_time_ms == 150000, f'n={len(epm)}')

    # true duplicate still rejected
    try:
        db.session.add(TimeTrialEntry(
            vclass='101', track='580', conditions='5', category=2,
            username='legacydriver', stage_time_ms=149000, vehicle_id=532,
            livery_id=6002, tyre_compound=3, physics='epm'))
        db.session.commit()
        dup = False
    except IntegrityError:
        db.session.rollback()
        dup = True
    check('duplicate 6-tuple still rejected', dup)

print()
if failures:
    print(f'MIGRATION VERIFY FAILED ({len(failures)}): {failures}')
    sys.exit(1)
print('MIGRATION VERIFY PASSED')
