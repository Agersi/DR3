#!/bin/bash
# Bump DR3 gunicorn sync workers from 2 to 4 in dr3-web.service (DR3's own unit).
# Why: the LO release zip is ~4 GB and /download/lo streams it through gunicorn,
# so two concurrent downloads parked both sync workers for minutes and every
# other request (pages, static, /api, and the /lo/ REST loopback) 504'd or
# timed out (observed live 2026-12-27 18:45-18:55 UTC). More workers buys headroom;
# the structural fix is serving release files from nginx directly.
# Additive: timestamped backup first, touches ONLY the --workers flag, then
# daemon-reload + restart. Idempotent: no-op if already at the target. Pass
# --no-restart to defer applying until the next service restart.
set -euo pipefail

UNIT=/etc/systemd/system/dr3-web.service
TARGET=4
NO_RESTART=0
[ "${1:-}" = "--no-restart" ] && NO_RESTART=1

if grep -qF -- "--workers ${TARGET} " "$UNIT"; then
  echo "already has --workers ${TARGET} - nothing to do"
  exit 0
fi
COUNT=$(grep -cF -- '--workers 2 ' "$UNIT")
if [ "$COUNT" -ne 1 ]; then
  echo "ERROR: expected exactly one '--workers 2' line in $UNIT, found $COUNT - aborting" >&2
  exit 1
fi

TS=$(date +%Y%m%d-%H%M%S)
cp "$UNIT" "${UNIT}.bak-${TS}"
sed -i "s/--workers 2 /--workers ${TARGET} /" "$UNIT"
echo "--- diff (backup -> new) ---"
diff -u "${UNIT}.bak-${TS}" "$UNIT" || true

systemctl daemon-reload
if [ "$NO_RESTART" -eq 1 ]; then
  echo "unit updated; restart deferred (--no-restart)"
else
  systemctl restart dr3-web.service
  sleep 4
  echo "active: $(systemctl is-active dr3-web.service)"
  ss -tlnp | grep 8001 || true
  ps -eo pid,rss,etime,args | grep -E '[g]unicorn'
fi
