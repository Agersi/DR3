#!/bin/bash
# Read-only: find every club_results.stages_json entry carrying
# percent_of_stage_completed (the LO 0.7.43 direct-REST DNF fallback) and dump
# the FULL per-stage context for that event+user, so we can see which slot the
# partial data landed in vs the DNF-flagged / real-finish slots.
# Usage: python tools/vps.py --run-script tools/inspect_dnf_percent.sh [LIMIT]
cd /opt/dr3/web || exit 1
LIMIT="${1:-40}"
/opt/dr3/.venv/bin/python - "$LIMIT" <<'PYEOF'
import json, re, sys
limit = int(sys.argv[1] or 40)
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

print(f'== club_results rows whose stages_json contains percent_of_stage_completed (limit {limit}) ==')
cur.execute("""SELECT event_id, username, stages_json, attempts_used
               FROM club_results WHERE stages_json LIKE %s LIMIT %s""",
            ('%percent_of_stage_completed%', limit))
rows = cur.fetchall()
print(f'  matched {len(rows)} rows\n')
for eid, uname, sj, att in rows:
    stages = json.loads(sj or '[]')
    print(f'--- event={eid} user={uname} attempts_used={att}')
    for i, s in enumerate(stages):
        if not isinstance(s, dict):
            continue
        t = s.get('time_ms')
        rs = s.get('race_status', 0)
        pct = s.get('percent_of_stage_completed')
        sp = s.get('splits')
        sat = (s.get('submitted_at') or '')[:19]
        marker = ''
        if pct is not None:
            marker += ' <== PERCENT'
        if rs:
            marker += f' rs={rs}'
        if sp:
            marker += f' splits[{len(sp)}]'
        print(f'    pos={i} time_ms={t} percent={pct} submitted_at={sat}{marker}')
    print()
PYEOF
