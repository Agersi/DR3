#!/bin/bash
# Read-only probe (2026-12-26): do DNF/terminal stage rows carry partial
# splits up to the wreck? Checks three layers:
#   1. gunicorn journal — the dispatcher's "wrecked-stage detail fed" lines
#      (splits=yes/no per wreck) + "DNF marker sent" lines for correlation.
#   2. stage_runs — every club DNF row (player_finished=0): does it carry
#      splits_json, and how many segments?
#   3. club_results — the Dec-24/26 wreck-case rows: do any stage entries
#      carry a 'splits' key at all (only LO's direct-REST fallback can put
#      splits into stages_json; DR3's own marker carries none)?
# Usage:  python tools/vps.py --sudo --run-script tools/inspect_dnf_splits.sh
cd /opt/dr3/web || exit 1

echo '== journal: wrecked-stage detail feeds + DNF markers (last 21 days) =='
journalctl -u dr3-web.service --since "21 days ago" --no-pager 2>/dev/null \
  | grep -E 'wrecked-stage detail fed|DNF marker sent' | tail -80 \
  || echo '(journal not accessible)'

/opt/dr3/.venv/bin/python <<'PYEOF'
import json, re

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

print('\n== stage_runs: club DNF rows (player_finished=0), newest first ==')
cur.execute("""SELECT event_id, username, flat_stage_index, player_end_status,
                       time_ms, distance_m, splits_json, received_at
                FROM stage_runs
                WHERE source_type='club' AND player_finished=0
                ORDER BY received_at DESC LIMIT 80""")
rows = cur.fetchall()
for eid, uname, flat, endst, t, dist, sj, ts in rows:
    segs = None
    if sj:
        try:
            loaded = json.loads(sj)
            segs = len(loaded) if isinstance(loaded, list) else 'bad'
        except ValueError:
            segs = 'bad'
    print(f'  {ts} evt={eid} {uname} flat={flat} endst={endst} t={t}ms dist={dist} '
          f'segs={segs} splits={sj if sj else None}')
print(f'  ({len(rows)} rows shown, limit 80)')

print('\n== stage_runs: DNF rows with/without splits, by source ==')
cur.execute("""SELECT source_type, SUM(splits_json IS NOT NULL), COUNT(*)
                FROM stage_runs WHERE player_finished=0 GROUP BY source_type""")
for src, with_s, tot in cur.fetchall():
    print(f'  {src}: {with_s}/{tot} carry splits')

print('\n== club_results: wreck-case rows — entries carrying a splits key ==')
CASES = [
    ('evt-9bccdd8e', 'DonDiEGO66'),   # wreck on leg-final stage — correct record, kept
    ('evt-9bccdd8e', 'Agersi'),
    ('evt-9bccdd8e', 'GS540'),
    ('evt-9bccdd8e', 'DomingoTis'),
    ('evt-a4b40dda', 'Agersi'),
    ('evt-a4b40dda', 'DomingoTis'),
    ('evt-a4b40dda', 'PhilTact'),
    ('evt-a564cae5', 'Dobri'),
    ('evt-a564cae5', 'bears40'),
    ('evt-02f8519f', 'DomingoTis'),
    ('evt-2078c0c9', 'Filipe411'),
    ('evt-de666875', 'DomingoTis'),
    ('evt-13bf5f83', 'DomingoTis'),
]
for eid, uname in CASES:
    cur.execute("SELECT stages_json FROM club_results WHERE event_id=%s AND username=%s",
                (eid, uname))
    row = cur.fetchone()
    if not row:
        print(f'  {eid} {uname}: NO ROW')
        continue
    stages = json.loads(row[0] or '[]')
    hits = []
    for i, s in enumerate(stages):
        if isinstance(s, dict) and s.get('splits') is not None:
            hits.append(f'pos={i} segs={len(s["splits"])} percent={s.get("percent_of_stage_completed")}')
    print(f'  {eid} {uname}: ' + ('; '.join(hits) if hits else 'no entry carries splits'))

conn.close()
PYEOF
