#!/bin/bash
# Raise the DR3 /rally/ upload limit from 512M to 5G in the byagersi.com vhost.
# Touches ONLY the single client_max_body_size line inside DR3's own /rally/
# location; the pre-existing server-level 25M (other project) stays untouched.
# Idempotent: re-running is a no-op once applied; aborts if the expected line
# is not found exactly once. Backs up the vhost before editing, reloads nginx
# only after `nginx -t` passes (graceful reload, no downtime).
set -euo pipefail

VHOST=/etc/nginx/sites-available/byagersi.com
TS=$(date +%Y%m%d-%H%M%S)

if grep -qF 'client_max_body_size 5G;' "$VHOST"; then
  echo "already at 5G - nothing to do"
  exit 0
fi
COUNT=$(grep -cF 'client_max_body_size 512M;' "$VHOST")
if [ "$COUNT" -ne 1 ]; then
  echo "ERROR: expected exactly one 'client_max_body_size 512M;' line in $VHOST, found $COUNT - aborting" >&2
  exit 1
fi

cp "$VHOST" "${VHOST}.bak-${TS}"
sed -i 's/client_max_body_size 512M;/client_max_body_size 5G;/' "$VHOST"
echo "--- diff (backup -> new) ---"
diff -u "${VHOST}.bak-${TS}" "$VHOST" || true

nginx -t
systemctl reload nginx
echo "reloaded. effective client_max_body_size values now:"
nginx -T 2>/dev/null | grep -n 'client_max_body_size'
