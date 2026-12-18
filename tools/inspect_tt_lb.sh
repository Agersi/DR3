#!/bin/bash
# Probe the LO Tier 2 item A time-trial board endpoints on the live web app:
#   GET /api/game/time-trial-leaderboard-id?vclass&track&conditions&category
#   GET /api/game/time-trial-leaderboard?vclass&track&conditions[&category][&physics]
# Usage (via vps.py --run-script): tools/inspect_tt_lb.sh [VCLASS TRACK CONDITIONS CATEGORY]
# Defaults: 101 580 5 1 (Test Club smoke-era cell). Token never printed.
cd /opt/dr3/web
VCLASS=${1:-101}
TRACK=${2:-580}
COND=${3:-5}
CAT=${4:-1}
TOKEN=$(/opt/dr3/.venv/bin/python - <<'EOF'
import re, pymysql
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("SELECT token FROM game_tokens WHERE revoked_at IS NULL ORDER BY id DESC LIMIT 1")
print(cur.fetchone()[0])
EOF
)
echo "== GET /api/game/time-trial-leaderboard-id (vclass=$VCLASS track=$TRACK conditions=$COND category=$CAT) =="
curl -s "http://127.0.0.1:8001/api/game/time-trial-leaderboard-id?vclass=$VCLASS&track=$TRACK&conditions=$COND&category=$CAT" -H "Authorization: Bearer $TOKEN" | /opt/dr3/.venv/bin/python -m json.tool
echo "== GET /api/game/time-trial-leaderboard (same cell) =="
curl -s "http://127.0.0.1:8001/api/game/time-trial-leaderboard?vclass=$VCLASS&track=$TRACK&conditions=$COND&category=$CAT" -H "Authorization: Bearer $TOKEN" | /opt/dr3/.venv/bin/python -m json.tool
echo "== tt_leaderboard_ids mapping table =="
/opt/dr3/.venv/bin/python - <<'EOF'
import re, pymysql
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("SELECT leaderboard_id, vclass, track, conditions, category FROM tt_leaderboard_ids ORDER BY leaderboard_id")
for row in cur.fetchall():
    print(row)
EOF
echo "== best_times rows for this cell (DB cross-check) =="
/opt/dr3/.venv/bin/python - "$VCLASS" "$TRACK" "$COND" <<'EOF'
import re, sys, pymysql
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("SELECT username, vehicle_id, stage_time_ms, tyre_compound, physics FROM best_times WHERE vclass=%s AND track=%s AND conditions=%s ORDER BY stage_time_ms", (sys.argv[1], sys.argv[2], sys.argv[3]))
for row in cur.fetchall():
    print(row)
EOF
