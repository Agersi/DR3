#!/bin/bash
# One-off (2026-12-23): allow large LO zip uploads on the DR3 /rally/ location.
# The server-level client_max_body_size is 25M, but the /upload page accepts
# the full LO mod zip (hundreds of MB). Additive + idempotent: only touches
# the DR3-owned M6 `location /rally/` block and backs the vhost up first.
set -e
VHOST=/etc/nginx/sites-available/byagersi.com
if grep -q 'client_max_body_size 512M' "$VHOST"; then
    echo 'already applied'
    exit 0
fi
cp "$VHOST" "${VHOST}.bak-upload-$(date +%Y%m%d-%H%M%S)"
sed -i '/location \/rally\/ {/a\        client_max_body_size 512M;' "$VHOST"
nginx -t
systemctl reload nginx
echo '--- resulting DR3 block ---'
grep -A7 'location /rally/ {' "$VHOST" | head -9
