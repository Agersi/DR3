#!/bin/bash
# Evidence table for the NULL-flat club stage_runs rows that
# tools/repair_null_flat_club_runs.sh acts on: per row, the layout track at
# the (event_index, stage_index) position, every layout flat where the row's
# track_model_id occurs (a unique hit away from the resolved flat is a
# mis-keyed close-out), and the driver's club_results entries (flat: t/pen/rs)
# so a res cross-match can be judged by eye. Read-only.
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'EOF'
import json, re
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

event_layout = {}
cur.execute("SELECT id, legs_json, stages_json FROM events")
for eid, legs_j, stages_j in cur.fetchall():
    try:
        legs = json.loads(legs_j or '[]')
    except ValueError:
        legs = []
    if not legs:
        try:
            legs = [{'stages': json.loads(stages_j or '[]')}]
        except ValueError:
            legs = []
    flat = []
    for leg in legs:
        for s in leg.get('stages') or []:
            tid = s.get('track_id')
            flat.append(int(tid) if tid is not None else None)
    if flat:
        event_layout[eid] = flat

cur.execute("SELECT id, username, event_id, event_index, stage_index, "
            "track_model_id, time_ms, player_finished, player_end_status, "
            "penalties_ms, received_at FROM stage_runs "
            "WHERE flat_stage_index IS NULL AND event_id IS NOT NULL "
            "ORDER BY received_at")
for (rid, user, eid, ei, si, trk, ms, fin, pes, pen, recv) in cur.fetchall():
    layout = event_layout.get(eid)
    print(f"\n#{rid} {user} evt={eid} ei={ei} si={si} trk={trk} ms={ms} "
          f"fin={int(fin)} pes={pes} pen={pen} recv={recv}")
    if not layout:
        print("  NO LAYOUT")
        continue
    print(f"  layout({len(layout)}): "
          + " ".join(f"{i}:{t}" for i, t in enumerate(layout)))
    trk_flats = [i for i, t in enumerate(layout) if t == trk] if trk else []
    print(f"  row track {trk} at flats: "
          + (",".join(map(str, trk_flats)) if trk_flats else "not in layout"))
    cur.execute("SELECT stages_json FROM club_results "
                "WHERE event_id=%s AND username=%s", (eid, user))
    r = cur.fetchone()
    try:
        seg = json.loads(r[0] or '[]') if r else []
    except (ValueError, IndexError):
        seg = []
    entries = []
    for i, se in enumerate(seg):
        if not isinstance(se, dict):
            continue
        t = int(se.get('time_ms', 0) or 0)
        if t <= 0 and not se.get('race_status'):
            continue
        rs = se.get('race_status') or 0
        p = int(se.get('penalties_ms', 0) or 0)
        entries.append(f"{i}:t={t},pen={p},rs={rs}")
    print(f"  res({len(seg)} entries, {len(entries)} non-empty):")
    for i in range(0, len(entries), 6):
        print("    " + "  ".join(entries[i:i + 6]))
EOF
