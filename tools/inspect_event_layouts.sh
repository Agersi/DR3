#!/bin/bash
# Read-only: dump the leg/stage layout (track_id, service_area label) for a list
# of club events so DNF slots can be mapped global-pos -> leg/local-stage and
# the wrecked / close-out / resume stages identified.
# Usage: python tools/vps.py --run-script tools/inspect_event_layouts.sh EVT1 [EVT2 ...]
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python - "$@" <<'PYEOF'
import json, re, sys
ids = sys.argv[1:]
if not ids:
    sys.exit('usage: inspect_event_layouts.sh EVT1 [EVT2 ...]')
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
user, pw, host, port, dbname = m.group(1), m.group(2), m.group(3), int(m.group(4) or 3306), m.group(5).split('?')[0]
import pymysql
conn = pymysql.connect(host=host, port=port, user=user, password=pw, database=dbname)
cur = conn.cursor()

for eid in ids:
    cur.execute("SELECT id, name, settings_json, legs_json FROM events WHERE id=%s", (eid,))
    row = cur.fetchone()
    if not row:
        print(f'== {eid}: NOT FOUND ==\n')
        continue
    _id, name, sj, lj = row
    settings = json.loads(sj or '{}')
    legs = json.loads(lj or '[]')
    m2 = settings.get('mode', 'multi')
    print(f'== {eid}  name={name!r}  mode={m2}  legs={len(legs)} ==')
    # Any id-like fields at the event or leg level (challenge mapping).
    ev_ids = {k: v for k, v in settings.items()
              if 'id' in str(k).lower() and not isinstance(v, (dict, list))}
    if ev_ids:
        print(f'   settings ids: {ev_ids}')
    gpos = 0
    for li, leg in enumerate(legs):
        stages = leg.get('stages') or []
        loc = leg.get('location', '?')
        leg_ids = {k: v for k, v in leg.items()
                   if 'id' in str(k).lower() and not isinstance(v, (dict, list))}
        parts = []
        for j, st in enumerate(stages):
            svc = st.get('service_area')
            tag = 'S' if (svc not in (None, 'None')) else '.'
            parts.append(f'{gpos}(L{j}:{tag})')
            gpos += 1
        extra = f'  ids={leg_ids}' if leg_ids else ''
        print(f'   leg {li} [{loc}] n={len(stages)}: ' + ' '.join(parts) + extra)
    print()
PYEOF
