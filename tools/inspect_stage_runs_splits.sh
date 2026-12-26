#!/bin/bash
# Read-only probe (2026-12-26): which stage_runs rows carry splits, split by
# finished vs DNF and by source_type — establishes whether LO's direct-REST
# stage-detail POSTs deliver splits on clean runs but not on wrecked stages.
# Usage:  python tools/vps.py --sudo --run-script tools/inspect_stage_runs_splits.sh
cd /opt/dr3/web || exit 1

/opt/dr3/.venv/bin/python <<'PYEOF'
import re
from collections import Counter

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

print('== splits_json presence by finished flag x source_type ==')
cur.execute("""SELECT player_finished, source_type, COUNT(*),
                      SUM(splits_json IS NOT NULL AND splits_json != 'null' AND splits_json != '[]')
               FROM stage_runs GROUP BY player_finished, source_type ORDER BY 1, 2""")
for fin, st, n, with_s in cur.fetchall():
    print(f'  finished={fin} {st}: {with_s}/{n} carry splits')

print()
print('== the DNF rows that DO carry splits (all of them) ==')
cur.execute("""SELECT id, username, event_id, source_type, flat_stage_index,
                      time_ms, player_end_status, received_at,
                      LEFT(splits_json, 120)
               FROM stage_runs
               WHERE player_finished = 0 AND splits_json IS NOT NULL
                 AND splits_json != 'null' AND splits_json != '[]'
               ORDER BY received_at DESC LIMIT 30""")
for row in cur.fetchall():
    print(' ', row)

print()
print('== sample: clean club runs, do they carry splits? (last 15 by received_at) ==')
cur.execute("""SELECT id, username, event_id, flat_stage_index, time_ms,
                      LEFT(splits_json, 120), received_at
               FROM stage_runs
               WHERE player_finished = 1 AND source_type = 'club'
               ORDER BY received_at DESC LIMIT 15""")
for row in cur.fetchall():
    print(' ', row)
conn.close()
PYEOF
