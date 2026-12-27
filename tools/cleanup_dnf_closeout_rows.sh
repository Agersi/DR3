#!/bin/bash
# Collapse stored DNF close-out bursts in stage_runs down to their wrecked-stage
# row. Since 2026-12-27 the ingest side does this live (game_api.py: a terminal
# close-out fires one StageEnded snapshot per remaining stage of the event, all
# carrying the same cumulative time; the LOWEST stage_index is the stage actually
# driven), but rows stored before that fix stay N-per-wreck and keep spamming
# recent-times + inflating stage counts. This script applies the same rule to
# history: per (user, challenge_id) group of DNF rows sharing one cumulative time
# (<=1 s apart) received within 5 min of each other, keep the row with the lowest
# stage_index and delete the siblings.
#
# Guards: only player_finished=0 rows with time_ms>0 and a real challenge_id;
# groups of one are never touched; aborts if any best_times row still points at a
# to-be-deleted run (should be impossible — DNFs never set a best). Idempotent.
#
# Usage:  python tools/vps.py --run-script tools/cleanup_dnf_closeout_rows.sh [USERNAME] [--apply]
#         (no USERNAME = every user; dry run by default)
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python - "${@:-all}" <<'PYEOF'
import re, sys

args = sys.argv[1:]
APPLY = '--apply' in args
args = [a for a in args if a != '--apply']
username = None if (not args or args == ['all']) else args[0]
assert not username or args == [username], f'unexpected argv: {sys.argv[1:]}'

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

TOL_MS = 1000          # same cumulative time (the wreck moment)
WINDOW_S = 300         # one close-out burst arrives within seconds of itself

where = 'WHERE player_finished=0 AND time_ms>0 AND challenge_id IS NOT NULL AND challenge_id<>0'
params = []
if username:
    where += ' AND username=%s'
    params.append(username)
cur.execute(f'SELECT id, username, challenge_id, event_index, stage_index, time_ms, received_at '
            f'FROM stage_runs {where} '
            f'ORDER BY username, challenge_id, time_ms, received_at', params)
rows = cur.fetchall()

# Group consecutive rows: same (user, challenge), time within TOL_MS of the group
# anchor, received within WINDOW_S of the group's first row.
groups = []
for r in rows:
    for g in groups:
        if (g['username'], g['challenge_id']) == (r[1], r[2]) \
                and abs(r[5] - g['time_ms']) <= TOL_MS \
                and (r[6] - g['first_at']).total_seconds() <= WINDOW_S:
            g['rows'].append(r)
            break
    else:
        groups.append({'username': r[1], 'challenge_id': r[2],
                       'time_ms': r[5], 'first_at': r[6], 'rows': [r]})

keep_ids, drop_ids = [], []
print(f'== cleanup_dnf_closeout_rows ({username or "all users"}) ==\n')
for g in groups:
    if len(g['rows']) < 2:
        continue
    keeper = min(g['rows'], key=lambda r: (r[4] or 0))
    for r in g['rows']:
        (keep_ids if r[0] == keeper[0] else drop_ids).append(r[0])
    print(f'>> {g["username"]} challenge={g["challenge_id"]} time={g["time_ms"]}ms '
          f'{len(g["rows"])} rows idx={[r[4] for r in g["rows"]]}')
    print(f'   keep id={keeper[0]} (stage_index={keeper[4]}, event_id slot) — '
          f'drop ids={[r[0] for r in g["rows"] if r[0] != keeper[0]]}')
if not drop_ids:
    print('\nnothing to do')
    sys.exit(0)

# FK guard: no best_times row may point at a to-be-deleted run.
cur.execute('SELECT COUNT(*) FROM best_times WHERE run_id IN (%s)' % ','.join(['%s'] * len(drop_ids)), drop_ids)
refs = cur.fetchone()[0]
if refs:
    print(f'!! {refs} best_times row(s) reference to-be-deleted runs — aborting')
    sys.exit(1)

if APPLY:
    cur.execute('DELETE FROM stage_runs WHERE id IN (%s)' % ','.join(['%s'] * len(drop_ids)), drop_ids)
    conn.commit()
    print(f'\nAPPLIED: deleted {len(drop_ids)} rows, kept {len(keep_ids)} wrecked-stage row(s)')
else:
    print(f'\nDRY RUN (nothing written): {len(drop_ids)} rows would be deleted, '
          f'{len(keep_ids)} kept — re-run with --apply to commit')
conn.close()
PYEOF
