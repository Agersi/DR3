#!/bin/bash
# Show one user's club memberships + where their best_times rows surface:
# which clubs have TT boards that would include them, and what the recent-times
# source (stage_runs) looks like for them.
# Usage: python tools/vps.py --run-script tools/inspect_user_club_surface.sh [USERNAME]
set -euo pipefail
cd /opt/dr3/web
U="${1:-Niko666}"
/opt/dr3/.venv/bin/python - "$U" <<'EOF'
import re, sys
u = sys.argv[1]
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1),
                       password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

print(f"== {u}: memberships ==")
cur.execute("""SELECT cm.club_id, c.name, cm.role FROM club_members cm
               JOIN clubs c ON c.id=cm.club_id
               JOIN users u ON u.id=cm.user_id
               WHERE u.username=%s""", (u,))
for r in cur.fetchall():
    print(f"  club={r[0]} name={r[1]!r} role={r[2]}")

print("\n== their best_times rows vs club TT boards ==")
cur.execute("""SELECT id, vclass, track, conditions, category, physics, stage_time_ms, submitted_at
               FROM best_times WHERE username=%s ORDER BY id""", (u,))
rows = cur.fetchall()
for r in rows:
    print(f"  bt={r[0]} vc={r[1]} trk={r[2]} cond={r[3]} cat={r[4]} phy={r[5]} t={r[6]} sub={r[7]}")

print("\n== active events in their clubs (where recent-times would show) ==")
cur.execute("""SELECT e.id, e.club_id, e.name, e.start_time, e.end_time
               FROM events e JOIN club_members cm ON cm.club_id=e.club_id
               JOIN users u ON u.id=cm.user_id
               WHERE u.username=%s AND e.active=1 AND e.end_time > NOW()""", (u,))
for r in cur.fetchall():
    print(f"  event={r[0]} club={r[1]} name={r[2]!r} {r[3]}..{r[4]}")

print("\n== stage_runs for them ==")
cur.execute("SELECT id, event_id, stage_index FROM stage_runs WHERE username=%s", (u,))
n = cur.fetchall()
print(f"  ({len(n)} rows)")
for r in n:
    print(f"  run={r[0]} event={r[1]} stage={r[2]}")
EOF
