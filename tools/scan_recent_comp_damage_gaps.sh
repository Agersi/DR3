#!/bin/bash
# Read-only: across ALL club events, find recent (last N days) clean finished
# stage_runs that carry comp_damage_json but whose club_stage_states row is
# NULL/empty — the pre-fix stage-complete 500 rolled back the upsert. Groups by
# event and shows the recoverable source run for each gap.
# usage: scan_recent_comp_damage_gaps.sh [days]   (default 3)
cd /opt/dr3/web
D="${1:-3}"

/opt/dr3/.venv/bin/python - "$D" <<'EOF'
import json, re, sys
from datetime import timedelta
days = int(sys.argv[1])
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

# clean club runs in window with damage present
cur.execute("""SELECT event_id, username, flat_stage_index, id, time_ms, LENGTH(comp_damage_json) AS dmg_len, received_at
               FROM stage_runs
               WHERE player_finished=1 AND player_end_status=0 AND time_ms>0
                 AND flat_stage_index IS NOT NULL AND comp_damage_json IS NOT NULL
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY event_id, username, flat_stage_index, id""", (days,))
runs = {}
for ev, u, flat, rid, t, dlen, at in cur.fetchall():
    runs.setdefault(ev, {}).setdefault(u, {}).setdefault(flat, []).append((rid, t, dlen, at))

# css damage present per (event,user,flat)
cur.execute("""SELECT event_id, username, flat_stage_index, LENGTH(comp_damage_json) AS dmg_len
               FROM club_stage_states WHERE comp_damage_json IS NOT NULL""")
css = set()
for ev, u, flat, dlen in cur.fetchall():
    if dlen:
        css.add((ev, u, flat))

# event names
cur.execute('SELECT id, name, club_id FROM events')
names = {r[0]: (r[1], r[2]) for r in cur.fetchall()}

by_event = {}
for ev, users in runs.items():
    for u, flats in users.items():
        for flat, lst in flats.items():
            if (ev, u, flat) in css:
                continue
            bc = min(lst, key=lambda r: r[1])
            by_event.setdefault(ev, []).append((u, flat, bc))

print(f'window = last {days} days   events with gaps = {len(by_event)}   total gaps = {sum(len(v) for v in by_event.values())}')
for ev in sorted(by_event):
    nm, club = names.get(ev, ('?','?'))
    print(f'\n{ev}  {nm!r}  club={club}   gaps={len(by_event[ev])}')
    for u, flat, bc in sorted(by_event[ev]):
        print(f'   {u:<14} flat={flat:>2}  <- run#{bc[0]} t={bc[1]} dmg={bc[2]} at={bc[3]}')
EOF
