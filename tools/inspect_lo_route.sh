#!/bin/bash
# Inspect /lo/ traffic for one route prefix (default: lobby) from the
# DR3_LO_DEBUG body capture + nginx method log.
# Usage: vps.py --sudo --run-script tools/inspect_lo_route.sh [ROUTE] [LIMIT]
set -u
ROUTE="${1:-lobby}"
LIMIT="${2:-5}"

echo "== lo_debug.jsonl: route=$ROUTE (count) =="
grep -c "\"route\": \"$ROUTE\"" /opt/dr3/web/lo_debug.jsonl 2>/dev/null || echo 0

TMP=$(mktemp)
grep "\"route\": \"$ROUTE\"" /opt/dr3/web/lo_debug.jsonl 2>/dev/null | tail -"$LIMIT" > "$TMP"
echo "== lo_debug.jsonl: last $LIMIT route=$ROUTE lines =="
python3 - "$TMP" <<'PYEOF'
import sys, json
path = sys.argv[1]
with open(path, encoding='utf-8', errors='replace') as f:
    for line in f:
        try:
            d = json.loads(line)
        except Exception:
            print("UNPARSEABLE:", line[:200])
            continue
        req = d.get('req', {})
        resp = d.get('resp', {})
        req_keys = sorted(req.keys()) if isinstance(req, dict) else type(req).__name__
        stub = ('stub' in resp) if isinstance(resp, dict) else None
        print('ts={} method={} physics={} req_keys={} resp_stub={}'.format(
            d.get('ts'), d.get('method'), d.get('physics'), req_keys, stub))
PYEOF
rm -f "$TMP"

echo "== nginx dr3_lo.log: last $LIMIT route=$ROUTE lines =="
grep "/lo/[^ ]*/$ROUTE/" /var/log/nginx/dr3_lo.log 2>/dev/null | tail -"$LIMIT" || echo "(none)"
