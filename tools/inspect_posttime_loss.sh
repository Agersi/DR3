#!/bin/bash
# PostTime-loss forensics (Dec 29 question, Filipe reply
# dr3_posttime_loss_dec29_and_original_time_2026-12-29.md). For a window and a
# set of username patterns:
#   A. each user's stage_runs + best_times rows, best_times flagged
#      POSTTIME=YES when a PostTime touched the row (ghost blob, livery,
#      non-zero category or splits present — a snapshot-only row is POSTTIME=no);
#   B. hourly best_times census over the window: total rows vs POSTTIME=YES rows
#      (shows when PostTime rows stop and resume, against deploys);
#   C. app-level /lo/ digest (lo_debug.jsonl): every DataMining.DataEvent /
#      TimeTrial.PostTime request that REACHED the app, with the status our
#      handler returned ("never came" vs "came but was not paired");
#   D. optional EVENT_ID: the distinct drivers of that club event in the window
#      are folded into A/C automatically.
# Usage (via vps.py --run-script):
#   tools/inspect_posttime_loss.sh USER[,USER2..] FROM_ISO TO_ISO [EVENT_ID]
# Datetimes are single words (run-script args can't carry spaces):
#   YYYY-MM-DDTHH:MM:SS or naive-UTC; 'YYYY-MM-DD' = that whole day is NOT
#   supported — always give both ends (e.g. 2026-12-30T00:00:00).
U=${1:?username pattern(s), comma-separated}
F=${2:?from datetime YYYY-MM-DDTHH:MM:SS}
T=${3:?to datetime YYYY-MM-DDTHH:MM:SS}
E=${4:-}
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$U" "$F" "$T" "$E" <<'EOF'
import json, os, re, sys
from datetime import datetime
import pymysql

pats = sys.argv[1]
event_id = sys.argv[4]

def norm(s):
    # T-separated (run-script args can't carry spaces) -> space-separated.
    return s.replace("T", " ", 1)

from_iso, to_iso = norm(sys.argv[2]), norm(sys.argv[3])

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

users = []
for p in [x for x in pats.split(',') if x]:
    cur.execute("SELECT username FROM users WHERE username LIKE %s", ('%' + p + '%',))
    for (u,) in cur.fetchall():
        if u not in users:
            users.append(u)

# D first: fold in the event's drivers.
if event_id:
    cur.execute("SELECT DISTINCT username FROM stage_runs WHERE event_id=%s"
                " AND received_at BETWEEN %s AND %s", (event_id, from_iso, to_iso))
    for (u,) in cur.fetchall():
        if u not in users:
            users.append(u)

print(f"users resolved: {users or '(none)'}")

def section_a(u):
    print(f"== A. stage_runs {u} {from_iso} .. {to_iso} ==")
    cur.execute(
        "SELECT id, received_at, source_type, event_id, track_model_id, vehicle_id,"
        " time_ms, player_finished, LENGTH(splits_json), penalties_ms, event_index,"
        " stage_index FROM stage_runs WHERE username=%s AND received_at BETWEEN %s AND %s"
        " ORDER BY received_at", (u, from_iso, to_iso))
    for (i, at, src, ev, trk, car, t, fin, spl, pen, ei, si) in cur.fetchall():
        print(f"  sr id={i} {at} src={src} ev={ev} track={trk} car={car} t={t} fin={fin}"
              f" splits={spl} pen={pen} eidx/sidx={ei}/{si}")

    print(f"== A. best_times {u} {from_iso} .. {to_iso} ==")
    cur.execute(
        "SELECT id, submitted_at, vclass, track, conditions, category, stage_time_ms,"
        " vehicle_id, livery_id, physics, nationality_id, ghost_data_b64, splits_json,"
        " penalties_ms, run_id FROM best_times WHERE username=%s"
        " AND submitted_at BETWEEN %s AND %s ORDER BY submitted_at",
        (u, from_iso, to_iso))
    for (i, at, vc, trk, cd, cat, t, car, liv, phys, nat, ghost, spl, pen, run) in cur.fetchall():
        # Ghost is the clean PostTime marker: only a PostTime carries the
        # ghost blob. Livery alone is NOT a marker — club StageComplete RPCs
        # carry livery too, and club runs never POST a PostTime.
        pt = "YES" if ghost else "no"
        print(f"  bt id={i} {at} vclass={vc} track={trk} cond={cd} cat={cat} t={t}"
              f" car={car} liv={liv} phys={phys} nat={nat} ghost={bool(ghost)}"
              f" splits={bool(spl)} pen={pen} run={run} POSTTIME={pt}")

def section_c(u):
    print(f"== C. lo_debug.jsonl {u} {from_iso} .. {to_iso} ==")
    t0 = datetime.strptime(from_iso, "%Y-%m-%d %H:%M:%S")
    t1 = datetime.strptime(to_iso, "%Y-%m-%d %H:%M:%S")
    found = 0
    for path in ("/opt/dr3/web/lo_debug.jsonl", "/opt/dr3/lo_debug.jsonl"):
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("user") != u:
                    continue
                if r.get("method") not in ("DataMining.DataEvent", "TimeTrial.PostTime"):
                    continue
                try:
                    ts = datetime.strptime(r.get("ts", ""), "%Y-%m-%dT%H:%M:%SZ")
                except Exception:
                    continue
                if not (t0 <= ts <= t1):
                    continue
                note = r.get("note", "")
                print(f"  {r.get('ts')} {r.get('method')}/{r.get('physics')}/{r.get('route')}"
                      f" status={r.get('status')}" + (f" note={note}" if note else ""))
                found += 1
        if found:
            break
    if not found:
        print("  (no DataEvent/PostTime lines in window)")

for u in users:
    section_a(u)
    section_c(u)

print(f"== B. best_times census {from_iso} .. {to_iso} (hour | total | ghost=PostTime marker) ==")
cur.execute(
    "SELECT DATE_FORMAT(submitted_at, '%%m-%%d %%H:00'), COUNT(*),"
    " SUM(CASE WHEN ghost_data_b64 IS NOT NULL THEN 1 ELSE 0 END)"
    " FROM best_times WHERE submitted_at BETWEEN %s AND %s GROUP BY 1 ORDER BY 1",
    (from_iso, to_iso))
for hour, total, pt in cur.fetchall():
    print(f"  {hour} | {total} | {pt}")
EOF
