#!/bin/bash
# Read-only: dump the live event-board JSON rows for one event's stage.
# Resolves the event's club from the DB, then curls the gunicorn root route
# /club/<club>/event-board (the nginx /rally/ prefix is stripped before gunicorn).
# Prints every row: pos, username, time, penalty, dnf, car. Optionally filters
# to one username (case-insensitive substring).
# Usage: probe_board_rows.sh <EVENT_ID> [STAGE_LOCAL_INDEX] [ROUND_INDEX] [USERNAME]
cd /opt/dr3/web
E="${1:?usage: probe_board_rows.sh EVENT_ID [STAGE] [ROUND] [USERNAME]}"
S="${2:-0}"
R="${3:-0}"
U="${4:-}"
/opt/dr3/.venv/bin/python - "$E" "$S" "$R" "$U" <<'EOF'
import json, re, sys, urllib.request
eid, stage, rnd, uname = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("SELECT club_id FROM events WHERE id=%s", (eid,))
row = cur.fetchone()
if not row:
    sys.exit(f"no such event: {eid}")
club_id = row[0]
url = (f"http://127.0.0.1:8001/club/{club_id}/event-board"
       f"?event={eid}&round={rnd}&mode=stage&stage={stage}")
req = urllib.request.Request(url, headers={'User-Agent': 'dr3-check'})
with urllib.request.urlopen(req, timeout=30) as r:
    body = json.load(r)
info = body.get('info') or {}
print(f"{eid} club={club_id} stage S{int(stage) + 1} (local {stage}, round {rnd}) "
      f"track={info.get('track_id')} name={info.get('name')}")
for x in body.get('rows', []):
    u = x.get('username') or ''
    if uname and uname.lower() not in u.lower():
        continue
    keep = {k: v for k, v in x.items()
            if not isinstance(v, (list, dict)) or k in ('splits', 'tyre_damage')}
    print(f"  {json.dumps(keep, separators=(',', ':'))}")
EOF
