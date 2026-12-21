#!/bin/bash
# Read-only: for one event + a set of flat stage indices, dump per-user
# stage_runs (telemetry + comp_damage) and club_stage_states.comp_damage_json.
# usage: inspect_flat_stage_rows.sh <event_id> <flat,comma,list>
cd /opt/dr3/web
E="${1:?event id required}"
F="${2:?comma list of flat indices, e.g. 4,5}"

/opt/dr3/.venv/bin/python - "$E" "$F" <<'EOF'
import json, re, sys
ev, flats = sys.argv[1], [int(x) for x in sys.argv[2].split(',')]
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

ph = ','.join(['%s']*len(flats))
# all runs for these flats, any user
cur.execute(f"""SELECT username, flat_stage_index, id, time_ms, input_method, camera_position,
                        tyre_compound, LENGTH(splits_json) AS splits_len, LENGTH(comp_damage_json) AS dmg_len,
                        player_end_status, received_at
                FROM stage_runs WHERE event_id=%s AND flat_stage_index IN ({ph}) ORDER BY username, flat_stage_index, id""", [ev]+flats)
runs = {}
for u, flat, rid, t, im, cam, tyre, splen, dlen, end, at in cur.fetchall():
    runs.setdefault(u, {}).setdefault(flat, []).append((rid, t, im, cam, tyre, splen, dlen, end, at))

# club_stage_states for these flats
cur.execute(f"""SELECT username, flat_stage_index, LENGTH(comp_damage_json) AS dmg_len, LENGTH(tuning_setup_b64) AS tuning_len
                FROM club_stage_states WHERE event_id=%s AND flat_stage_index IN ({ph})""", [ev]+flats)
css = {}
for u, flat, dlen, tlen in cur.fetchall():
    css.setdefault(u, {})[flat] = (dlen, tlen)

users = sorted(set(runs) | set(css))
for u in users:
    print(f'\n===== {u} =====')
    for flat in flats:
        rdmg = css.get(u, {}).get(flat, (None, None))[0]
        rtuning = css.get(u, {}).get(flat, (None, None))[1]
        rlist = runs.get(u, {}).get(flat, [])
        if not rlist and rdmg is None:
            continue
        print(f'  flat={flat}  club_stage_states.dmg_len={rdmg} tuning_len={rtuning}')
        for (rid, t, im, cam, tyre, splen, dlen, end, at) in rlist:
            print(f'      run#{rid} time={t} input={im!r} cam={cam!r} tyre={tyre} splits_len={splen} dmg_len={dlen} end={end} at={at}')
EOF
