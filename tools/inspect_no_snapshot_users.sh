#!/bin/bash
# Per-user PostTime vs DataEvent counts for a day in lo_debug.jsonl - to find
# players whose TT uploads carry no StageEnded snapshot at all (like Niko666).
# Usage: python tools/vps.py --run-script tools/inspect_no_snapshot_users.sh [DAY]
set -euo pipefail
cd /opt/dr3/web
DAY="${1:-}"

/opt/dr3/.venv/bin/python - "$DAY" <<'EOF'
import json, sys
from collections import Counter
day = sys.argv[1]
pt = Counter()
de = Counter()
for line in open('lo_debug.jsonl', 'r', errors='replace'):
    if not line.strip():
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if day and not str(r.get('ts', '')).startswith(day):
        continue
    u = str(r.get('user'))
    m = r.get('method')
    if m == 'TimeTrial.PostTime':
        pt[u] += 1
    elif m == 'DataMining.DataEvent':
        de[u] += 1
print(f"day={day or 'all'}")
print("== users with PostTime but ZERO DataEvents ==")
for u in sorted(pt):
    if de.get(u, 0) == 0:
        print(f"  {u}: PostTime={pt[u]} DataEvent=0")
print()
print("== all other PostTime users (DataEvent count) ==")
for u in sorted(pt, key=lambda x: -de.get(x, 0)):
    if de.get(u, 0) > 0:
        print(f"  {u}: PostTime={pt[u]} DataEvent={de[u]}")
EOF
