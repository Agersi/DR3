#!/bin/bash
# Read-only: dump the home recent-times board rows for one username (the
# /api/home/recent-times JSON, i.e. exactly what the home page renders).
# Usage: probe_recent_times.sh <USERNAME> [LIMIT]
cd /opt/dr3/web
U="${1:?usage: probe_recent_times.sh USERNAME [LIMIT]}"
L="${2:-300}"
/opt/dr3/.venv/bin/python - "$U" "$L" <<'EOF'
import json, sys, urllib.request
uname, limit = sys.argv[1], sys.argv[2]
url = f"http://127.0.0.1:8001/api/home/recent-times?limit={limit}"
with urllib.request.urlopen(url, timeout=60) as r:
    body = json.load(r)
rows = body.get('rows') or body.get('items') or []
if isinstance(body, list):
    rows = body
print(f"total rows fetched: {len(rows)}")
hits = 0
for x in rows:
    u = x.get('username') or ''
    if u.lower() == uname.lower():
        hits += 1
        keep = {k: v for k, v in x.items() if k != 'tyre_damage'}
        print(f"  {json.dumps(keep, separators=(',', ':'))}")
print(f"hits for {uname}: {hits}")
EOF
