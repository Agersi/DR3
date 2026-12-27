#!/bin/bash
# List a user's DNF close-out rows in stage_runs (player_finished=FALSE) with
# event/club context — the wrecked-stage rows kept by the burst-collapse fix.
# usage: inspect_user_dnf_clubs.sh [USERNAME]   (default: dom29)
cd /opt/dr3/web || exit 1
U="${1:-dom29}"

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
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("""
SELECT r.id, DATE_FORMAT(r.received_at, '%%m-%%d %%H:%%i'), r.source_type,
       r.event_id, IFNULL(e.name, '-'), IFNULL(c.name, '-'),
       r.challenge_id, r.event_index,
       r.stage_index, r.flat_stage_index, r.time_ms, r.player_end_status
FROM stage_runs r
LEFT JOIN events e ON e.id = r.event_id
LEFT JOIN clubs c ON c.id = e.club_id
WHERE r.username=%s AND r.player_finished=0
ORDER BY r.received_at DESC LIMIT 40
""", (u,))
rows = cur.fetchall()
print(f'== DNF close-out rows for {u} ({len(rows)}) ==')
for row in rows:
    print(f'  id={row[0]} {row[1]} {row[2]:<10} ev={row[3] or "-"} event="{row[4]}" club={row[5]} ch={row[6]} eidx={row[7]} stage={row[8]} flat={row[9]} t={row[10]} end_status={row[11]}')
conn.close()
EOF
