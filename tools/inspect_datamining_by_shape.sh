#!/bin/bash
# Aggregate DataMining.DataEvent + TimeTrial.PostTime calls in lo_debug.jsonl
# by (physics, route) pair for a day - to see which traffic shapes carry
# StageEnded snapshots and which never do.
# Usage: python tools/vps.py --run-script tools/inspect_datamining_by_shape.sh [DAY]
set -euo pipefail
cd /opt/dr3/web
DAY="${1:-}"

/opt/dr3/.venv/bin/python - "$DAY" <<'EOF'
import json, sys
from collections import Counter
day = sys.argv[1]
de = Counter()
pt = Counter()
users_de = Counter()
for line in open('lo_debug.jsonl', 'r', errors='replace'):
    if not line.strip():
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if day and not str(r.get('ts', '')).startswith(day):
        continue
    m = r.get('method')
    shape = (str(r.get('physics')), str(r.get('route')))
    if m == 'DataMining.DataEvent':
        de[shape] += 1
        users_de[str(r.get('user'))] += 1
    elif m == 'TimeTrial.PostTime':
        pt[shape] += 1
print(f"day={day or 'all'}")
shapes = sorted(set(list(de) + list(pt)))
print(f"{'physics':8} {'route':8} DataEvent PostTime")
for s in shapes:
    print(f"{s[0]:8} {s[1]:8} {de.get(s, 0):9} {pt.get(s, 0)}")
print()
print("users with DataEvents:", dict(users_de.most_common(20)))
EOF
