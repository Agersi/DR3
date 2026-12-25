#!/bin/bash
# Add --timeout 600 to the gunicorn command in dr3-web.service so multi-GB
# uploads are not killed mid-request by the default 30s worker timeout.
# Touches ONLY DR3's own unit. Idempotent: no-op once applied; aborts if the
# expected line is not found exactly once. Pass --no-restart to defer applying
# until the next service restart (e.g. a redeploy running right after).
set -euo pipefail

UNIT=/etc/systemd/system/dr3-web.service
NO_RESTART=0
[ "${1:-}" = "--no-restart" ] && NO_RESTART=1

if grep -qF -- '--timeout 600' "$UNIT"; then
  echo "already has --timeout 600 - nothing to do"
  exit 0
fi
COUNT=$(grep -cF -- '--workers 2 "' "$UNIT")
if [ "$COUNT" -ne 1 ]; then
  echo "ERROR: expected exactly one gunicorn workers line in $UNIT, found $COUNT - aborting" >&2
  exit 1
fi

TS=$(date +%Y%m%d-%H%M%S)
cp "$UNIT" "${UNIT}.bak-${TS}"
sed -i 's/--workers 2 "/--workers 2 --timeout 600 "/' "$UNIT"
echo "--- diff (backup -> new) ---"
diff -u "${UNIT}.bak-${TS}" "$UNIT" || true

systemctl daemon-reload
if [ "$NO_RESTART" -eq 1 ]; then
  echo "unit updated; restart deferred (--no-restart)"
else
  systemctl restart dr3-web.service
  sleep 4
  echo "active: $(systemctl is-active dr3-web.service)"
fi
