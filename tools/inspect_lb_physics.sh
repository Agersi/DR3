#!/bin/bash
# Probe the LO Tier 2 item C physics filter on the live event leaderboard:
#   GET /api/game/leaderboard/<event_id>[?physics=orig|rev|epm]
# Prints each board compactly (rank, username, total_ms, points, per-stage
# physics/time) plus a DB cross-check of the stored per-stage physics tags.
# Usage (via vps.py --run-script): tools/inspect_lb_physics.sh [EVENT_ID]
# Default: evt-0b478a20 (Test Club physics test event). Token never printed.
cd /opt/dr3/web
EID=${1:-evt-0b478a20}
/opt/dr3/.venv/bin/python - "$EID" <<'EOF'
import json, re, sys, urllib.request
import pymysql

eid = sys.argv[1]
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
cur.execute("SELECT token FROM game_tokens WHERE revoked_at IS NULL ORDER BY id DESC LIMIT 1")
token = cur.fetchone()[0]

def board(physics):
    url = "http://127.0.0.1:8001/api/game/leaderboard/" + eid
    if physics:
        url += "?physics=" + physics
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req) as r:
        return json.load(r)

def show(label, j):
    print("== GET /api/game/leaderboard/" + eid + ("?physics=" + label if label else "") + " ==")
    print("ok:", j.get("ok"), "total:", j.get("total"))
    for e in j.get("entries", []):
        st = ",".join(str(s.get("physics") or "-") + ":" + str(s.get("time_ms"))
                      for s in (e.get("stages") or []))
        print("  #{} {} total={} pts={} stages=[{}]".format(
            e["rank"], e["username"], e["total_time_ms"], e.get("points"), st))

for p in ("", "orig", "rev", "epm"):
    try:
        show(p, board(p))
    except Exception as exc:
        print("== physics=" + (p or "unfiltered") + " -> ERROR:", exc)

print("== club_results per-stage physics tags for " + eid + " (DB cross-check) ==")
cur.execute("SELECT username, total_time_ms, stages_json FROM club_results WHERE event_id=%s ORDER BY id", (eid,))
rows = cur.fetchall()
if not rows:
    print("(no results)")
for u, tot, sj in rows:
    st = ",".join(str((s or {}).get("physics") or "-") + ":" + str((s or {}).get("time_ms"))
                  for s in json.loads(sj or "[]"))
    print("  {} total={} stages=[{}]".format(u, tot, st))
EOF
