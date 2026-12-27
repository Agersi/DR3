#!/bin/bash
# Read-only probe (2026-12-27): find club_results stage entries that carry a
# 'splits' list AND look like DNF close-outs (race_status != 0 or
# percent_of_stage_completed present) — i.e. partial splits of a wrecked stage
# as sent by LO's direct-REST stage-complete fallback. Clean-finish entries
# (race_status=0, no percent) are excluded from the main list but counted.
# Usage:  python tools/vps.py --run-script tools/inspect_club_results_dnf_split_entries.sh [LIMIT]
cd /opt/dr3/web || exit 1

LIMIT="${1:-200}"

/opt/dr3/.venv/bin/python - "$LIMIT" <<'PYEOF'
import json, re, sys

limit = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 200

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
user, pw, host, port, dbname = m.group(1), m.group(2), m.group(3), int(m.group(4) or 3306), m.group(5).split('?')[0]
import pymysql
conn = pymysql.connect(host=host, port=port, user=user, password=pw, database=dbname)
cur = conn.cursor()

dnf_hits = []
clean_with_splits = 0
total_entries_with_splits = 0
rows_scanned = 0

cur.execute("SELECT event_id, username, stages_json FROM club_results")
for eid, uname, sj in cur.fetchall():
    if not sj:
        continue
    rows_scanned += 1
    try:
        stages = json.loads(sj)
    except ValueError:
        continue
    for i, s in enumerate(stages):
        if not isinstance(s, dict):
            continue
        sp = s.get('splits')
        if not (isinstance(sp, list) and sp):
            continue
        total_entries_with_splits += 1
        rs = s.get('race_status', 0) or 0
        pct = s.get('percent_of_stage_completed')
        if rs != 0 or pct is not None:
            dnf_hits.append((eid, uname, i, len(sp), s.get('time_ms'),
                             rs, pct, sp[:8]))
        else:
            clean_with_splits += 1

print(f'== scanned {rows_scanned} club_results rows ==')
print(f'entries carrying splits: {total_entries_with_splits} '
      f'(clean-finish-shaped: {clean_with_splits}, DNF-shaped: {len(dnf_hits)})')

print(f'\n== DNF-shaped entries with splits (limit {limit}) ==')
for eid, uname, pos, segs, t, rs, pct, preview in dnf_hits[:limit]:
    print(f'  evt={eid} {uname} pos={pos} segs={segs} t={t}ms rs={rs} '
          f'percent={pct} first_segs={preview}')
if len(dnf_hits) > limit:
    print(f'  ... and {len(dnf_hits) - limit} more')

conn.close()
PYEOF
