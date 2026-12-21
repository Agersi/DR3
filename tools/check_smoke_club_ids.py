"""Print club ids for the smoke-test ordering fixtures from web/smoke.db.

Usage: python tools\\check_smoke_club_ids.py [db_path]

Diagnoses the flaky 'season card counts down to current leg end' check, which
scans a 600-char window that includes href="/clubs/<id>". If the random hex
club id contains the substring '6d', the assertion trips even though the
countdown chip is correct.
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
default_db = os.path.join(HERE, '..', 'dr3', 'web', 'smoke.db')
db_path = sys.argv[1] if len(sys.argv) > 1 else default_db

if not os.path.exists(db_path):
    print('no db at', db_path)
    raise SystemExit(0)

con = sqlite3.connect(db_path)
rows = con.execute(
    "select id, name from clubs where name like 'Order %' order by name"
).fetchall()
for cid, name in rows:
    hit = '6d' in cid.lower()
    print(f'{name:15} {cid}  {"<-- contains 6d" if hit else ""}')
