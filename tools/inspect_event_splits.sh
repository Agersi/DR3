#!/bin/bash
# Per-event split-persistence inspector: shows where splits landed.
#   tools/inspect_event_splits.sh [EVENT_ID | CLUB_NAME_SUBSTR]
# With no argument, lists recent events so you can pick an id.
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

arg = sys.argv[1] if len(sys.argv) > 1 else ''
event_id = None
if arg.startswith('evt-'):
    event_id = arg
elif arg:
    cur.execute("SELECT id FROM clubs WHERE name LIKE %s", (f'%{arg}%',))
    rows = cur.fetchall()
    if not rows:
        print(f'no club matching {arg!r}')
        sys.exit(1)
    club_ids = [r[0] for r in rows]
    fmt = ','.join(['%s'] * len(club_ids))
    cur.execute(f"SELECT id, name, start_time, end_time FROM events WHERE club_id IN ({fmt}) ORDER BY start_time DESC LIMIT 10", club_ids)
    evts = cur.fetchall()
    print('== candidate events ==')
    for r in evts:
        print(r)
    if not evts:
        sys.exit(1)
    event_id = evts[0][0]
    print(f'>> using most recent: {event_id} ({evts[0][1]})')
else:
    cur.execute("SELECT id, name, club_id, start_time, end_time FROM events ORDER BY start_time DESC LIMIT 15")
    for r in cur.fetchall():
        print(r)
    sys.exit(0)

cur.execute("SELECT id, name, type, schema_version, start_time, end_time FROM events WHERE id=%s", (event_id,))
print('== event ==', cur.fetchone())

def split_info(v):
    if v is None:
        return 'none'
    try:
        arr = json.loads(v)
        return f'{len(arr)} segs' if isinstance(arr, list) else str(type(arr))
    except Exception:
        return f'unparsed({len(v)})'

print('== club_results.stages_json ==')
cur.execute("SELECT username, stages_json FROM club_results WHERE event_id=%s", (event_id,))
for uname, sj in cur.fetchall():
    try:
        stages = json.loads(sj)
    except Exception:
        print(uname, 'UNPARSEABLE stages_json'); continue
    parts = []
    for i, s in enumerate(stages):
        sp = s.get('splits')
        if isinstance(sp, list):
            parts.append(f"s{i+1}:{len(sp)}segs")
        elif sp is not None:
            parts.append(f"s{i+1}:BAD({type(sp).__name__})")
        else:
            parts.append(f"s{i+1}:-")
    print(uname, '|', ', '.join(parts),
          '| penalties:', [s.get('penalties_ms') for s in stages])

print('== stage_runs ==')
cur.execute("""SELECT id, username, source_type, stage_index, flat_stage_index,
                      player_end_status, time_ms, splits_json, penalties_ms, received_at
               FROM stage_runs WHERE event_id=%s ORDER BY stage_index, id""", (event_id,))
cols = [d[0] for d in cur.description]
for r in cur.fetchall():
    d = dict(zip(cols, r))
    print(f"run={d['id']} user={d['username']} src={d['source_type']} stage={d['stage_index']} "
          f"flat={d['flat_stage_index']} end={d['player_end_status']} time={d['time_ms']}ms "
          f"splits={split_info(d['splits_json'])} pen={d['penalties_ms']} at={d['received_at']}")

# Track model ids from the event layout, to catch best_times rows by track.
tracks = set()
cur.execute("SELECT legs_json FROM events WHERE id=%s", (event_id,))
row = cur.fetchone()
if row and row[0]:
    for leg in json.loads(row[0]):
        for st in leg.get('stages', []):
            if st.get('track_model_id') is not None:
                tracks.add(str(st['track_model_id']))

print('== best_times (run-attributed to this event) ==')
cur.execute("""SELECT bt.id, bt.username, bt.vclass, bt.track, bt.conditions, bt.category,
                      bt.physics, bt.stage_time_ms, bt.run_id, bt.splits_json, bt.submitted_at
               FROM best_times bt
               JOIN stage_runs sr ON sr.id = bt.run_id
               WHERE sr.event_id=%s
               ORDER BY bt.id""", (event_id,))
cols = [d[0] for d in cur.description]
for r in cur.fetchall():
    d = dict(zip(cols, r))
    print(f"bt={d['id']} user={d['username']} class={d['vclass']} track={d['track']} "
          f"cond={d['conditions']} cat={d['category']} phys={d['physics']} time={d['stage_time_ms']}ms "
          f"run={d['run_id']} splits={split_info(d['splits_json'])} at={d['submitted_at']}")

if tracks:
    print(f'== best_times (tracks {sorted(tracks)} updated today) ==')
    fmt = ','.join(['%s'] * len(tracks))
    cur.execute(f"""SELECT id, username, vclass, track, conditions, category, physics,
                           stage_time_ms, run_id, splits_json, submitted_at
                    FROM best_times WHERE track IN ({fmt}) AND submitted_at >= CURDATE()
                    ORDER BY submitted_at DESC LIMIT 40""", sorted(tracks))
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        print(f"bt={d['id']} user={d['username']} class={d['vclass']} track={d['track']} "
              f"cond={d['conditions']} cat={d['category']} phys={d['physics']} time={d['stage_time_ms']}ms "
              f"run={d['run_id']} splits={split_info(d['splits_json'])} at={d['submitted_at']}")
EOF
