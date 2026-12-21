#!/bin/bash
# READ-ONLY audit: find club_results rows where a driver has a clean completed
# stage run in stage_runs (player_finished=1 AND player_end_status=0 AND
# time_ms>0) that is NOT credited in club_results.stages_json — the signature
# of the pre-2026-12-21 stage-complete 500 (null penalties_ms crash). Prints a
# per-driver gap report + total delta; writes nothing. Reusable across events.
#
# usage: find_lost_stage_entries.sh [EVENT_ID]   (omit = scan all club events)
cd /opt/dr3/web
E="${1:-}"

/opt/dr3/.venv/bin/python - "$E" <<'EOF'
import json, re, sys
from collections import defaultdict
ev_filter = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor(pymysql.cursors.DictCursor)

# event stage counts (for sanity bound) + names
evq = 'SELECT id, name, legs_json FROM events'
params = []
if ev_filter:
    evq += ' WHERE id=%s'; params.append(ev_filter)
evmeta = {}
cur.execute(evq, tuple(params))
for e in cur.fetchall():
    n = 0
    for leg in json.loads(e['legs_json'] or '[]'):
        n += len(leg.get('stages', []))
    evmeta[e['id']] = (e['name'], n)

# latest clean run per (event, user, flat_stage_index)
q = ('SELECT event_id, username, flat_stage_index, MAX(id) AS rid FROM stage_runs '
     'WHERE event_id IS NOT NULL AND flat_stage_index IS NOT NULL AND time_ms > 0 '
     '  AND player_finished=1 AND player_end_status=0')
qp = []
if ev_filter:
    q += ' AND event_id=%s'; qp.append(ev_filter)
q += ' GROUP BY event_id, username, flat_stage_index'
cur.execute(q, tuple(qp))
runs = cur.fetchall()

# fetch the chosen run times
bykey = defaultdict(dict)  # (ev,user) -> {idx: time_ms}
for row in runs:
    cur.execute('SELECT time_ms FROM stage_runs WHERE id=%s', (row['rid'],))
    t = cur.fetchone()['time_ms']
    bykey[(row['event_id'], row['username'])][row['flat_stage_index']] = t

# load matching club_results rows
resq = 'SELECT id, event_id, username, total_time_ms, stages_json FROM club_results'
rp = []
if ev_filter:
    resq += ' WHERE event_id=%s'; rp.append(ev_filter)
cur.execute(resq, tuple(rp))

affected = 0
total_delta = 0
for r in cur.fetchall():
    ev = r['event_id']
    if ev not in evmeta:
        continue
    name, total_stages = evmeta[ev]
    credited = json.loads(r['stages_json'] or '[]')
    def ct(s):
        return (s.get('time_ms') or 0) if isinstance(s, dict) else 0
    have = {i: ct(s) for i, s in enumerate(credited)}
    missing = {}
    for idx, t in bykey.get((ev, r['username']), {}).items():
        if idx >= total_stages:
            continue
        if have.get(idx, 0) > 0:
            continue
        missing[idx] = t
    if not missing:
        continue
    affected += 1
    delta = sum(missing.values())
    total_delta += delta
    idxs = ', '.join(f'idx{i}' for i in sorted(missing))
    print(f'{ev} ({name})  {r["username"]}  row={r["id"]}  '
          f'total {r["total_time_ms"]}-> {r["total_time_ms"]+delta} (+{delta})  missing: {idxs}')

if not affected:
    print('NO GAPS FOUND: every clean completion is already credited.')
else:
    print(f'\n{affected} driver(s) with uncredited clean completions; combined +{total_delta}ms')
EOF
