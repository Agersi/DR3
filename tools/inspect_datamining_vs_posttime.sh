#!/bin/bash
# Correlate DataMining.DataEvent calls with TimeTrial.PostTime calls per user
# in lo_debug.jsonl - to establish whether a StageEnded snapshot (DataEvent)
# precedes TT uploads for users whose timetrial stage_runs exist.
# Usage: python tools/vps.py --run-script tools/inspect_datamining_vs_posttime.sh [USERNAME] [DAY]
set -euo pipefail
cd /opt/dr3/web
U="${1:-TheBac0nat0or}"
DAY="${2:-}"

/opt/dr3/.venv/bin/python - "$U" "$DAY" <<'EOF'
import json, sys
u, day = sys.argv[1], sys.argv[2]
recs = []
for line in open('lo_debug.jsonl', 'r', errors='replace'):
    if not line.strip():
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if r.get('user') != u:
        continue
    if day and not str(r.get('ts', '')).startswith(day):
        continue
    recs.append(r)
recs.sort(key=lambda r: r.get('ts', ''))
de = [r for r in recs if r.get('method') == 'DataMining.DataEvent']
pt = [r for r in recs if r.get('method') == 'TimeTrial.PostTime']
sc = [r for r in recs if 'StageComplete' in str(r.get('method', ''))]
print(f"user={u} day={day or 'all'} total={len(recs)} "
      f"DataEvent={len(de)} PostTime={len(pt)} StageComplete={len(sc)}")
# For each DataEvent, show the event name if visible in the truncated dump
for r in de:
    req = r.get('req') or {}
    stats = req.get('Statistics') if isinstance(req, dict) else None
    data = stats.get('Data') if isinstance(stats, dict) else None
    ev = ''
    if isinstance(data, dict):
        keys = data.get('keys') or []
        vals = data.get('values') or []
        for i, k in enumerate(keys):
            if k == 'event' and i < len(vals):
                ev = str(vals[i])
                break
    print(f"  DE {r.get('ts')} phy={r.get('physics')} route={r.get('route')} event={ev or '?'}")
for r in pt:
    req = r.get('req') or {}
    track = req.get('TrackModelId') if isinstance(req, dict) else None
    t = getattr(track, 'value', track)
    print(f"  PT {r.get('ts')} phy={r.get('physics')} route={r.get('route')} track={t}")
for r in sc:
    print(f"  SC {r.get('ts')} fn={r.get('method')} phy={r.get('physics')} route={r.get('route')}")
EOF
