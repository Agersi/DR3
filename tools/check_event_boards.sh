#!/bin/bash
# Live-check the event-board JSON endpoints for specific events: resolves each
# event's club, then curls /club/<club_id>/event-board?event=<id> and reports
# HTTP code + round count. Read-only. Use after a repair / deploy.
# Usage: check_event_boards.sh evt-xxxx,evt-yyyy
cd /opt/dr3/web
EIDS="${1:?usage: check_event_boards.sh evt-xxxx,evt-yyyy}"
/opt/dr3/.venv/bin/python - "$EIDS" <<'EOF'
import re, sys, json, urllib.request
eids = [x for x in sys.argv[1].split(',') if x.strip()]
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
ph = ','.join(['%s'] * len(eids))
cur.execute(f"SELECT id, club_id FROM events WHERE id IN ({ph})", eids)
club = dict(cur.fetchall())
for eid in eids:
    c = club.get(eid)
    if not c:
        print(f"{eid} -> NO EVENT ROW")
        continue
    club_id = c
    # local probe: nginx proxies /rally/ -> 127.0.0.1:8001 with the prefix
    # stripped, so the gunicorn root route has the same path shape
    url = f"http://127.0.0.1:8001/club/{club_id}/event-board?event={eid}"
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'dr3-check'})
        with urllib.request.urlopen(req, timeout=20) as r:
            code = r.getcode()
            try:
                body = json.load(r)
            except Exception:
                body = None
            n = len(body.get('rounds', [])) if isinstance(body, dict) else '?'
            print(f"{eid} (club {club_id}) -> HTTP {code} rounds={n}")
    except urllib.error.HTTPError as e:
        print(f"{eid} (club {club_id}) -> HTTP {e.code}")
    except Exception as e:
        print(f"{eid} (club {club_id}) -> ERROR {e}")
EOF
