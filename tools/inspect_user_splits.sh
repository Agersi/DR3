#!/bin/bash
# Per-user split-persistence inspector: where did THIS user's splits land for an
# event (club_results stage entries vs stage_runs rows vs best_times rows, with
# the actual segment values).
#   tools/inspect_user_splits.sh <EVENT_ID> [USERNAME]
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$@" <<'EOF'
import json, re, sys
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

event_id = sys.argv[1] if len(sys.argv) > 1 else ''
username = sys.argv[2] if len(sys.argv) > 2 else None
if not event_id:
    sys.exit('usage: inspect_user_splits.sh <EVENT_ID> [USERNAME]')

def split_info(v):
    if v is None:
        return 'none'
    try:
        arr = json.loads(v)
        if isinstance(arr, list):
            return f'{len(arr)} segs {arr}'
        return str(type(arr))
    except Exception:
        return f'unparsed({len(v)})'

print('== club_results.stages_json ==')
q = "SELECT username, stages_json FROM club_results WHERE event_id=%s"
args = [event_id]
if username:
    q += " AND username=%s"
    args.append(username)
cur.execute(q, args)
for uname, sj in cur.fetchall():
    try:
        stages = json.loads(sj or '[]')
    except Exception:
        print(uname, 'UNPARSEABLE stages_json')
        continue
    for i, s in enumerate(stages):
        sp = s.get('splits')
        tag = (f'{len(sp)} segs' if isinstance(sp, list)
               else ('none' if sp is None else f'BAD({type(sp).__name__})'))
        print(f"{uname} pos={i}: time={s.get('time_ms')}ms pen={s.get('penalties_ms')} "
              f"rs={s.get('race_status')} phys={s.get('physics')} splits={tag}")

print('== stage_runs ==')
q = ("SELECT id, username, source_type, stage_index, flat_stage_index, player_end_status,"
     " time_ms, splits_json, penalties_ms, received_at FROM stage_runs WHERE event_id=%s")
args = [event_id]
if username:
    q += " AND username=%s"
    args.append(username)
q += " ORDER BY id"
cur.execute(q, args)
cols = [d[0] for d in cur.description]
for r in cur.fetchall():
    d = dict(zip(cols, r))
    print(f"run={d['id']} user={d['username']} src={d['source_type']} stage={d['stage_index']} "
          f"flat={d['flat_stage_index']} end={d['player_end_status']} time={d['time_ms']}ms "
          f"pen={d['penalties_ms']} at={d['received_at']}")
    print(f"   splits={split_info(d['splits_json'])}")

print('== best_times (attributed via run_id) ==')
q = ("SELECT bt.id, bt.username, bt.vclass, bt.track, bt.conditions, bt.category, bt.physics,"
     " bt.stage_time_ms, bt.run_id, bt.splits_json, bt.submitted_at"
     " FROM best_times bt JOIN stage_runs sr ON sr.id=bt.run_id WHERE sr.event_id=%s")
args = [event_id]
if username:
    q += " AND bt.username=%s"
    args.append(username)
q += " ORDER BY bt.id"
cur.execute(q, args)
cols = [d[0] for d in cur.description]
for r in cur.fetchall():
    d = dict(zip(cols, r))
    print(f"bt={d['id']} user={d['username']} class={d['vclass']} track={d['track']} "
          f"cond={d['conditions']} cat={d['category']} phys={d['physics']} time={d['stage_time_ms']}ms "
          f"run={d['run_id']} at={d['submitted_at']}")
    print(f"   splits={split_info(d['splits_json'])}")
EOF
