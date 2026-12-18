#!/bin/bash
# Session-wide dump of everything the web side recorded for a recent LO (or any)
# driving session: club_results stage entries, best_times rows, stage_runs rows,
# club_stage_states payloads, plus event/club/user identity. Time-window based,
# no sudo needed (reads DB creds from /opt/dr3/web/.env like the other inspectors).
# Usage: inspect_lo_session.sh [SINCE]   (default: now - 6h; SINCE is one shell-safe word,
# 'YYYY-MM-DDTHH:MM:SS' or 'YYYYMMDD-HHMMSS', UTC)
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "${1:-}" <<'PYEOF'
import json, re, sys
from datetime import datetime, timedelta, timezone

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
cur = conn.cursor(pymysql.cursors.DictCursor)

since_arg = sys.argv[1] if len(sys.argv) > 1 else ''
now = datetime.now(timezone.utc).replace(tzinfo=None)
if since_arg:
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y%m%d-%H%M%S'):
        try:
            since = datetime.strptime(since_arg, fmt)
            break
        except ValueError:
            continue
    else:
        raise SystemExit(f'bad SINCE {since_arg!r} (want YYYY-MM-DDTHH:MM:SS or YYYYMMDD-HHMMSS)')
else:
    since = now - timedelta(hours=6)
print(f'## window: {since} .. {now} (server UTC) ##')

def q(label, sql, args=()):
    print(f'\n== {label} ==')
    cur.execute(sql, args)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    if not rows:
        print('(none)')
        return []
    for r in rows:
        print(json.dumps(dict(zip(cols, r)), default=str))
    return rows

# 1. stage_runs (DataMining / stage-detail parity — item F)
runs = q('stage_runs in window', 'SELECT * FROM stage_runs WHERE received_at >= %s ORDER BY received_at', (since,))

# 2. best_times (PostTime PBs — item E): fresh rows + rows linked to the new runs
run_ids = [r['id'] for r in runs]
q('best_times submitted in window', 'SELECT id, username, vehicle_id, livery_id, track, conditions, vclass, category, tyre_compound, physics, stage_time_ms, run_id, submitted_at FROM best_times WHERE submitted_at >= %s ORDER BY submitted_at', (since,))
if run_ids:
    ph = ','.join(['%s'] * len(run_ids))
    q(f'best_times linked to new runs ({len(run_ids)})', f'SELECT id, username, vehicle_id, livery_id, track, conditions, vclass, category, tyre_compound, physics, stage_time_ms, run_id, submitted_at FROM best_times WHERE run_id IN ({ph})', tuple(run_ids))

# 3. club_results: scan results of events active around the window, print stage entries in-window
evs = q('events overlapping window', 'SELECT id, name, type, club_id, start_time, end_time, active FROM events WHERE start_time <= %s AND end_time >= %s', (now, since))
for e in evs:
    eid = e['id']
    for r in q(f'club_results for {eid}', 'SELECT id, username, car, vehicle_id, total_time_ms, attempts_used, stages_json FROM club_results WHERE event_id = %s', (eid,)):
        try:
            stages = json.loads(r.get('stages_json') or '[]')
        except Exception:
            stages = []
        def _ts(s):
            try:
                return datetime.fromisoformat(str(s.get('submitted_at')))
            except Exception:
                return None
        inwin = [s for s in stages if isinstance(s, dict) and (_ts(s) or None) and _ts(s) >= since]
        print(f'  user={r["username"]} car={r["car"]} vid={r["vehicle_id"]} total={r["total_time_ms"]} attempts={r["attempts_used"]} stages_in_window={len(inwin)} of {len(stages)}')
        for s in inwin:
            slim = {k: s.get(k) for k in ('flat_index', 'track_id', 'name', 'time_ms', 'physics', 'submitted_at', 'vehicle_id', 'livery_id', 'compound', 'using_wheel', 'using_assists') if k in s}
            print('   ', json.dumps(slim))

# 4. heavy payloads for the affected event/user pairs
pairs = {(r['event_id'], r['username']) for r in runs if r['event_id']}
for (eid, un) in sorted(pairs):
    q(f'club_stage_states {un} @ {eid}', 'SELECT flat_stage_index, LENGTH(tuning_setup_b64) AS tuning_len, comp_damage_json IS NOT NULL AS has_comp, vehicle_mud_json IS NOT NULL AS has_mud FROM club_stage_states WHERE event_id=%s AND username=%s', (eid, un))

# 5. identity
q('users', 'SELECT id, username, email_verified FROM users')
q('club_members', 'SELECT cm.club_id, cm.username, cm.role, c.name AS club_name FROM club_members cm JOIN clubs c ON c.id=cm.club_id')
PYEOF
