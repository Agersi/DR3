#!/bin/bash
# Probe one driver's stored stage entries for a championship event — used to
# verify what the in-game capped leaderboard will show for a DNF close-out
# (time_ms / penalties_ms / race_status on the wrecked flat ordinal).
#
# Flat ordinal = sum(stages of legs before EVENT_INDEX) + STAGE_INDEX, the
# same 0-indexed layout the game reports in event_index/stage_index.
# Usage (via vps.py --run-script): tools/inspect_dnf_entry.sh EVENT_ID USERNAME [EVENT_INDEX STAGE_INDEX]
cd /opt/dr3/web
EID=${1:-evt-2fde3eb4}
USER=${2:-melodyu}
EV_IDX=${3:-7}
ST_IDX=${4:-0}
/opt/dr3/.venv/bin/python - "$EID" "$USER" "$EV_IDX" "$ST_IDX" <<'EOF'
import json, re, sys
import pymysql

eid, uname, ev_idx, st_idx = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

cur.execute("SELECT legs_json FROM events WHERE id=%s", (eid,))
row = cur.fetchone()
if not row:
    print("event not found:", eid)
    sys.exit(1)
legs = json.loads(row[0] or "[]")
layout = [len(l.get("stages", []) or []) for l in legs]
flat = sum(layout[:ev_idx]) + st_idx
print("event {} layout={} event_index={} stage_index={} -> flat ordinal {}".format(
    eid, layout, ev_idx, st_idx, flat))

cur.execute("SELECT username, total_time_ms, stages_json FROM club_results "
            "WHERE event_id=%s AND username=%s", (eid, uname))
row = cur.fetchone()
if not row:
    print("no club_results row for", uname)
    sys.exit(1)
u, tot, sj = row
stages = json.loads(sj or "[]")
print("== {} total={} stages={} ==" .format(u, tot, len(stages)))
for i, s in enumerate(stages):
    s = s or {}
    mark = " <== wreck slot" if i == flat else ""
    print("  [{}] t={} pen={} rs={} phys={} sub={}".format(
        i, s.get("time_ms"), s.get("penalties_ms"), s.get("race_status"),
        s.get("physics") or "-", (s.get("submitted_at") or "")[:19], ) + mark)

print("== REST leaderboard top 8 (post-fba0bd8 live state) ==")
cur.execute("SELECT token FROM game_tokens WHERE revoked_at IS NULL ORDER BY id DESC LIMIT 1")
token = cur.fetchone()[0]
import urllib.request
req = urllib.request.Request("http://127.0.0.1:8001/api/game/leaderboard/" + eid,
                             headers={"Authorization": "Bearer " + token})
with urllib.request.urlopen(req) as r:
    j = json.load(r)
for e in (j.get("entries") or [])[:8]:
    st = ",".join(str((s or {}).get("time_ms")) for s in (e.get("stages") or []))
    print("  #{} {} total={} pts={} stages=[{}]".format(
        e["rank"], e["username"], e["total_time_ms"], e.get("points"), st))
EOF
