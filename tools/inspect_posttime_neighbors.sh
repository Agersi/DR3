#!/bin/bash
# For one user, print each Timetrial.PostTime call with the N calls before and
# after it (chronologically) from lo_debug.jsonl - to reveal what LO sends
# around a TT upload (snapshot/DataEvent/StageComplete follow-ups).
# Usage: python tools/vps.py --run-script tools/inspect_posttime_neighbors.sh [USERNAME] [DAY] [CONTEXT]
set -euo pipefail
cd /opt/dr3/web
U="${1:-TheBac0nat0or}"
DAY="${2:-}"
CTX="${3:-3}"

/opt/dr3/.venv/bin/python - "$U" "$DAY" "$CTX" <<'EOF'
import json, sys
u, day, ctx = sys.argv[1], sys.argv[2], int(sys.argv[3])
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
print(f"user={u} day={day or 'all'} total_calls={len(recs)}")
hits = [i for i, r in enumerate(recs) if r.get('method') == 'TimeTrial.PostTime']
print(f"PostTime calls: {len(hits)}")
shown = 0
for h in hits:
    lo, hi = max(0, h - ctx), min(len(recs), h + ctx + 1)
    print(f"\n== PostTime at {recs[h]['ts']} (showing {lo}..{hi-1} of {len(recs)}) ==")
    for i in range(lo, hi):
        r = recs[i]
        mark = '>>' if i == h else '  '
        req = r.get('req') or {}
        keys = sorted(req.keys()) if isinstance(req, dict) else []
        print(f"  {mark} {r.get('ts')} phy={r.get('physics')} route={r.get('route')} "
              f"fn={r.get('method')} status={r.get('status')} note={r.get('note','')} keys={keys}")
    shown += 1
    if shown >= 6:
        print("  (truncated at 6 PostTimes)")
        break
EOF
