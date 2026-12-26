#!/bin/bash
# Read-only probe (2026-12-26): what do LIVE fallback-shaped rows carry?
# After tools/repair_dnf_fallback_rows.sh wiped the 12 mis-keyed Dec-24/25
# rows, new wrecks keep happening (journal is full of DNF markers Dec 25/26)
# — so LO 0.95/0.96 fallback POSTs may have re-landed since the repair.
#
#   1. Every club_results slot still carrying percent_of_stage_completed:
#      which keys does the slot hold (splits? penalties_ms? race_status?),
#      and what is its global position vs the event's leg layout.
#   2. Full JSON of DonDiEGO66 evt-9bccdd8e pos 41 — the one untouched,
#      correctly-keyed fallback row: does it carry percent / splits?
# Usage:  python tools/vps.py --sudo --run-script tools/inspect_dnf_percent_sends.sh
cd /opt/dr3/web || exit 1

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

print('== live slots carrying percent_of_stage_completed ==')
cur.execute("""SELECT event_id, username, stages_json FROM club_results
               WHERE stages_json LIKE '%percent_of_stage_completed%'""")
rows = cur.fetchall()
if not rows:
    print('  (none)')
for eid, uname, sj in rows:
    stages = json.loads(sj or '[]')
    for i, s in enumerate(stages):
        if isinstance(s, dict) and s.get('percent_of_stage_completed') is not None:
            keys = sorted(k for k in s if s[k] is not None)
            has_splits = 'splits' in s and s['splits'] is not None
            print(f'  {eid} {uname} pos={i} percent={s["percent_of_stage_completed"]} '
                  f'rs={s.get("race_status")} t={s.get("time_ms")}ms '
                  f'pen={s.get("penalties_ms")} splits={"yes(%d)" % len(s["splits"]) if has_splits else "no"} '
                  f'keys={keys}')

print()
print('== DonDiEGO66 evt-9bccdd8e pos 41 (untouched correct row) ==')
cur.execute("SELECT stages_json FROM club_results WHERE event_id=%s AND username=%s",
            ('evt-9bccdd8e', 'DonDiEGO66'))
row = cur.fetchone()
if row:
    stages = json.loads(row[0] or '[]')
    for i in (39, 40, 41):
        if i < len(stages):
            print(f'  pos={i}: {json.dumps(stages[i], sort_keys=True)}')
conn.close()
PYEOF
