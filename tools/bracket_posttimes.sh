#!/bin/bash
# Bracket the PostTime flow around a moment in time: print the N most recent
# best_times rows WITH a ghost (PostTime marker) before AT, and the N earliest
# after it. Answers "was the PostTime flow continuous around deploy X?"
# Companion to tools/inspect_posttime_loss.sh.
# Usage (via vps.py --run-script): tools/bracket_posttimes.sh AT_DATETIME [N]
AT=${1:?datetime YYYY-MM-DDTHH:MM:SS (the moment to bracket, e.g. a deploy)}
N=${2:-3}
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$AT" "$N" <<'EOF'
import re, sys
import pymysql

def norm(s):
    return s.replace("T", " ", 1)

at, n = norm(sys.argv[1]), int(sys.argv[2])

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

print(f"== last {n} PostTime rows BEFORE {at} ==")
cur.execute(
    "SELECT submitted_at, username, vclass, track, category, stage_time_ms,"
    " livery_id, physics FROM best_times WHERE ghost_data_b64 IS NOT NULL"
    " AND submitted_at < %s ORDER BY submitted_at DESC LIMIT %s", (at, n))
for row in cur.fetchall():
    print(f"  {row[0]} {row[1]} vclass={row[2]} track={row[3]} cat={row[4]}"
          f" t={row[5]} liv={row[6]} phys={row[7]}")

print(f"== first {n} PostTime rows AFTER {at} ==")
cur.execute(
    "SELECT submitted_at, username, vclass, track, category, stage_time_ms,"
    " livery_id, physics FROM best_times WHERE ghost_data_b64 IS NOT NULL"
    " AND submitted_at > %s ORDER BY submitted_at ASC LIMIT %s", (at, n))
for row in cur.fetchall():
    print(f"  {row[0]} {row[1]} vclass={row[2]} track={row[3]} cat={row[4]}"
          f" t={row[5]} liv={row[6]} phys={row[7]}")
EOF
