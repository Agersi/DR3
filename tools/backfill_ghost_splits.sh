#!/bin/bash
# Backfill splits + penalties from stored ghost blobs into best_times,
# stage_runs, and club_results.stages_json. Decodes every best_times row that
# has a ghost blob but missing/incorrect splits, then propagates to matching
# stage_runs rows (by username+track+time tolerance) and club entries (by
# event position + total-time match).
#
# Idempotent: re-running only touches rows whose splits_json or penalties_ms
# differ from the decoded ghost values.
#
# Usage: backfill_ghost_splits.sh [apply]   (default: dry run)
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$@" <<'EOF'
import sys, re, json, base64, zlib, struct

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

apply = len(sys.argv) > 1 and sys.argv[1] == 'apply'

sys.path.insert(0, '/opt/dr3/web')
from app.ghost import decode_meta

TOL_MS = 1000
stats = {'a': 0, 'a_skip': 0, 'b': 0, 'c': 0, 'decode_fail': 0}


def ghost_splits_seconds(meta):
    """Convert decoded sector times (ms) to seconds list."""
    if not meta or not meta.get('sector_times_ms'):
        return None
    return [ms / 1000.0 for ms in meta['sector_times_ms']]


# ── Pass A: best_times ───────────────────────────────────
print("Pass A: best_times rows with ghost blobs...")
cur.execute("""
    SELECT id, username, track, stage_time_ms,
           ghost_data_b64, splits_json, penalties_ms
    FROM best_times
    WHERE ghost_data_b64 IS NOT NULL AND ghost_data_b64 != ''
    ORDER BY id
""")
rows_a = cur.fetchall()
print(f"  {len(rows_a)} rows with ghost blobs")

best_updates = {}  # (username, track, time_ms) -> (splits_json, penalties_ms)
for row in rows_a:
    rid, username, track, time_ms, blob_b64, splits_json, penalties_ms = row
    if time_ms is None:
        stats['decode_fail'] += 1
        continue
    meta = decode_meta(blob_b64)
    if meta is None or not meta.get('sector_times_ms'):
        stats['decode_fail'] += 1
        continue
    gs = ghost_splits_seconds(meta)
    new_sj = json.dumps(gs)
    new_pm = meta.get('penalty_ms') or None
    # Idempotent: skip if already correct
    if splits_json == new_sj and penalties_ms == new_pm:
        stats['a_skip'] += 1
        continue
    best_updates[(username, track, time_ms)] = (new_sj, new_pm)
    stats['a'] += 1
    if apply:
        cur.execute(
            "UPDATE best_times SET splits_json=%s, penalties_ms=%s WHERE id=%s",
            (new_sj, new_pm, rid))

print(f"  would update {stats['a']} rows (skip {stats['a_skip']}, decode-fail {stats['decode_fail']})")

# ── Pass B: stage_runs ───────────────────────────────────
print("Pass B: matching stage_runs rows...")
for (username, track, time_ms), (new_sj, new_pm) in best_updates.items():
    cur.execute("""
        SELECT id, splits_json, penalties_ms
        FROM stage_runs
        WHERE username=%s AND track_model_id=%s
          AND time_ms BETWEEN %s AND %s
    """, (username, track, time_ms - TOL_MS, time_ms + TOL_MS))
    for sr_id, sr_sj, sr_pm in cur.fetchall():
        if sr_sj == new_sj and sr_pm == new_pm:
            continue
        stats['b'] += 1
        if apply:
            cur.execute(
                "UPDATE stage_runs SET splits_json=%s, penalties_ms=%s WHERE id=%s",
                (new_sj, new_pm, sr_id))

print(f"  would update {stats['b']} stage_runs rows")

# ── Pass C: club_results.stages_json ─────────────────────
print("Pass C: club_results stage entries...")
cur.execute("""
    SELECT r.id, r.event_id, r.username, r.stages_json
    FROM club_results r
    WHERE r.stages_json IS NOT NULL AND r.stages_json != '[]'
""")
rows_c = cur.fetchall()
print(f"  {len(rows_c)} result rows to scan")

for res_id, event_id, username, stages_b64 in rows_c:
    try:
        stages = json.loads(stages_b64)
    except (json.JSONDecodeError, TypeError):
        continue
    changed = False
    for pos, entry in enumerate(stages):
        t = entry.get('time_ms', 0) or 0
        if t <= 0:
            continue
        pm = entry.get('penalties_ms', 0) or 0
        total_ms = int(t) + int(pm)
        # Look up the decoded ghost for this user at this total time
        match_key = None
        for (u, track, tm), (sj, p) in best_updates.items():
            if u != username or tm is None:
                continue
            try:
                if abs(int(tm) - total_ms) <= TOL_MS:
                    match_key = (u, track, tm)
                    break
            except (TypeError, ValueError):
                continue
        if match_key is None:
            continue
        new_sj, new_pm = best_updates[match_key]
        gs = json.loads(new_sj)
        # Entry stores net time; ghost penalties replace the stored ones
        if entry.get('splits') == gs and entry.get('penalties_ms') == new_pm:
            continue
        entry['splits'] = gs
        entry['penalties_ms'] = new_pm
        # Rebase: displayed total stays T (net + penalty invariant)
        entry['time_ms'] = total_ms - (new_pm or 0)
        changed = True
        stats['c'] += 1
    if changed and apply:
        cur.execute(
            "UPDATE club_results SET stages_json=%s WHERE id=%s",
            (json.dumps(stages), res_id))

print(f"  would update {stats['c']} stage entries")

# ── Summary ──────────────────────────────────────────────
if apply:
    conn.commit()
    print(f"\nAPPLIED: A={stats['a']} B={stats['b']} C={stats['c']} "
          f"(decode-fail={stats['decode_fail']}, skip={stats['a_skip']})")
else:
    print(f"\nDRY RUN: A={stats['a']} B={stats['b']} C={stats['c']} "
          f"(decode-fail={stats['decode_fail']}, skip={stats['a_skip']})")
    print("Re-run with 'apply' to commit.")

conn.close()
EOF
