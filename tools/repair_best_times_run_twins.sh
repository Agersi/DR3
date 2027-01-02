#!/bin/bash
# Repair the twin best_times rows filed for ONE run: two (or more) rows
# sharing a run_id under different track/conditions key positions. The client
# buffer can flush a run twice — the full merged half and a degraded RPC-only
# half whose missing snapshot track the layout backfill keyed under the event
# leg's track id — so the key-lookup never sees the other row and files a
# twin (2027-01-01: 20 twin run_ids in 24 h; the twins are what surfaced on
# the front page without input/tyres/camera). The live fix
# (app.game_api._upsert_best, run_id identity) stops new ones; this repairs
# the existing ones with the same semantics:
#   - a group = best_times rows sharing (username, run_id) under different
#     (track, conditions) positions, same car + physics, <=1 s time spread;
#   - exactly one REAL row (carries at least one track-content field:
#     compound / vehicle class / known conditions / category / nationality /
#     ghost — a stub is the all-defaults degraded half) -> the keeper; the
#     stub siblings are deleted after their non-conflicting missing pieces
#     (splits / penalties / livery / wheel / assists) are absorbed into it;
#   - an all-stub group -> keep the richest row, delete the rest (same absorb);
#   - two or more REAL rows -> ABORT, left untouched (the RX best-lap stamp
#     points several real rows of a group at one run_id; never merge those).
# A group whose run_id no longer points at a stage_runs row (or the run row's
# username differs) is ABORTED too.
#
# Default is DRY RUN (prints the plan, changes nothing). Pass APPLY as the
# second argument to commit (one transaction per group). Idempotent: a second
# run finds nothing to do.
# Usage: repair_best_times_run_twins.sh [DAYS] [APPLY]
cd /opt/dr3/web
DAYS="${1:-7}"
APPLY="${2:-dry}"
/opt/dr3/.venv/bin/python - "$DAYS" "$APPLY" <<'EOF'
import re, sys
from collections import defaultdict
days = int(sys.argv[1])
APPLY = sys.argv[2] == 'APPLY'
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)',
             env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

cur.execute("""SELECT b.id, b.username, b.run_id, b.track, b.conditions,
                      b.stage_time_ms, b.vehicle_id, b.physics, b.tyre_compound,
                      b.vclass, b.category, b.nationality_id, b.ghost_data_b64,
                      b.splits_json, b.penalties_ms, b.livery_id, b.using_wheel,
                      b.using_assists, b.submitted_at,
                      r.id AS run_row, r.username AS run_user
               FROM best_times b LEFT JOIN stage_runs r ON r.id = b.run_id
               WHERE b.run_id IS NOT NULL
               AND b.submitted_at >= NOW() - INTERVAL %s DAY
               ORDER BY b.submitted_at""", (days,))
COLS = ("id username run_id track conditions stage_time_ms vehicle_id physics "
        "tyre_compound vclass category nationality_id ghost_data_b64 "
        "splits_json penalties_ms livery_id using_wheel using_assists "
        "submitted_at run_row run_user").split()
rows = [dict(zip(COLS, r)) for r in cur.fetchall()]
by_run = defaultdict(list)
for r in rows:
    by_run[(r['username'], r['run_id'])].append(r)

def is_stub(x):
    return (not x['tyre_compound']
            and (x['vclass'] or '0') == '0'
            and (x['conditions'] or '0') == '0'
            and not x['category']
            and not x['nationality_id']
            and x['ghost_data_b64'] is None)

def desc(x):
    kind = 'STUB' if is_stub(x) else 'REAL'
    return (f"bt#{x['id']} {kind} tr={x['track']}/{x['conditions']} "
            f"ms={x['stage_time_ms']} comp={x['tyre_compound']} "
            f"vcl={x['vclass']} cat={x['category']} "
            f"gh={'y' if x['ghost_data_b64'] else 'n'} "
            f"sp={'y' if x['splits_json'] else 'n'} "
            f"recv={x['submitted_at']}")

n_merged = n_deleted = n_abort = 0
for (user, rid), group in sorted(by_run.items(), key=lambda kv: kv[0]):
    pos = {(r['track'], r['conditions']) for r in group}
    if len(pos) < 2:
        continue
    print(f"\n=== run #{rid} {user} ({len(group)} rows, {len(pos)} positions) ===")
    for r in group:
        print(f"    {desc(r)}")
    vids = {r['vehicle_id'] for r in group}
    phys = {r['physics'] for r in group}
    spread = (max(r['stage_time_ms'] or 0 for r in group)
              - min(r['stage_time_ms'] or 0 for r in group))
    if len(vids) > 1 or len(phys) > 1:
        print(f"  ABORT: differing car/physics {vids} {phys} — left untouched")
        n_abort += 1
        continue
    if spread > 1000:
        print(f"  ABORT: time spread {spread} ms > 1000 — left untouched")
        n_abort += 1
        continue
    if any(r['run_row'] is None for r in group):
        print(f"  ABORT: run_id {rid} no longer points at a stage_runs row "
              f"— left untouched")
        n_abort += 1
        continue
    if any(r['run_user'] != user for r in group):
        print(f"  ABORT: run row belongs to {sorted({r['run_user'] for r in group})}, "
              f"not {user} — left untouched")
        n_abort += 1
        continue
    real = [r for r in group if not is_stub(r)]
    stubs = [r for r in group if is_stub(r)]
    if len(real) > 1:
        print(f"  ABORT: {len(real)} real rows share this run_id "
              f"(RX-stamp shape) — left untouched")
        n_abort += 1
        continue
    keeper = (real[0] if real else max(stubs, key=lambda r: (
        1 if r['splits_json'] else 0,
        1 if r['penalties_ms'] is not None else 0,
        1 if r['livery_id'] is not None else 0,
        str(r['submitted_at'] or ''))))
    dead = [r for r in group if r['id'] != keeper['id']]
    sets = []
    for field in ('splits_json', 'penalties_ms', 'livery_id', 'using_wheel',
                  'using_assists'):
        if keeper[field] is None:
            vals = [r[field] for r in dead if r[field] is not None]
            if vals and len(set(vals)) == 1:
                sets.append((field, vals[0]))
    print(f"  KEEP bt#{keeper['id']}  DELETE {[r['id'] for r in dead]}"
          + (f"  ABSORB " + ", ".join(f"{f}={str(v)[:40]}" for f, v in sets)
             if sets else ""))
    if APPLY:
        if sets:
            assigns = ", ".join(f"{f}=%s" for f, _ in sets)
            cur.execute(f"UPDATE best_times SET {assigns} WHERE id=%s",
                        [v for _, v in sets] + [keeper['id']])
        if dead:
            ph = ",".join(str(r['id']) for r in dead)
            cur.execute(f"DELETE FROM best_times WHERE id IN ({ph})")
        conn.commit()
    n_merged += 1
    n_deleted += len(dead)

print(f"\nSUMMARY ({'APPLIED' if APPLY else 'dry run'}, last {days}d): "
      f"twin groups merged {n_merged} (stub rows deleted {n_deleted}), "
      f"groups aborted {n_abort}")
EOF
