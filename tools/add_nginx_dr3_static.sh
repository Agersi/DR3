#!/bin/bash
# Additive nginx offload for DR3 — serves LO release zips + site static files
# directly from disk so multi-GB downloads never occupy a gunicorn worker
# (root cause of the 2026-12-27 multi-minute 504s; see AGENTS.md).
#
# What it does, all additive:
#   1. writes /etc/nginx/snippets/dr3-static.conf (new file) with two locations:
#        - ^~ /rally/static/            -> alias /opt/dr3/web/static/
#        - regex /rally/files/lo-<ver>.zip -> alias into /opt/dr3/uploads/
#          ONLY for names in the LO version format (staging + everything else
#          in uploads stays invisible)
#   2. inserts ONE `include` line into the 443 server block of
#      /etc/nginx/sites-available/byagersi.com (timestamped backup first).
#   3. nginx -t, then reload (no restart), then probes the new locations.
# Idempotent: no-ops when the include line is already present.
set -euo pipefail

VHOST=/etc/nginx/sites-available/byagersi.com
SNIPPET=/etc/nginx/snippets/dr3-static.conf

if grep -qF 'dr3-static' "$VHOST"; then
  echo "include already present in $VHOST - nothing to do"
  exit 0
fi

[ -d /opt/dr3/web/static ] || { echo "ERROR: /opt/dr3/web/static missing" >&2; exit 1; }
[ -d /opt/dr3/uploads ]    || { echo "ERROR: /opt/dr3/uploads missing" >&2; exit 1; }

TS=$(date +%Y%m%d-%H%M%S)
cp "$VHOST" "${VHOST}.bak-${TS}"

cat > "$SNIPPET" <<'EOF'
# DR3 static offload — added 2026-12-27 (additive; tools/add_nginx_dr3_static.sh).
# Release zips + site static files are served straight from disk so multi-GB
# downloads never occupy a gunicorn worker. Flask's /download/lo[/<version>]
# routes do the DB lookup and 302 here; only lo-<version>.zip files matching
# the LO version format are exposed - nothing else in /opt/dr3/uploads.
location ^~ /rally/static/ {
    alias /opt/dr3/web/static/;
    expires 1h;
    add_header X-Content-Type-Options "nosniff";
    add_header X-Frame-Options "DENY";
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
}

# NOTE: no {n,m} quantifiers here - the nginx config parser reads an unescaped
# '{' as a block opener before PCRE ever sees the pattern.
location ~ ^/rally/files/(lo-[0-9][0-9]?\.[0-9][0-9](?:\.[0-9][0-9]?)?[a-z]?\.zip)$ {
    alias /opt/dr3/uploads/$1;
    expires 1h;
    add_header X-Content-Type-Options "nosniff";
    add_header X-Frame-Options "DENY";
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
}
EOF

# www-data (nginx worker user) needs read access to our own dirs/files.
chmod o+rx /opt/dr3 /opt/dr3/web /opt/dr3/web/static /opt/dr3/uploads
find /opt/dr3/web/static -type d -exec chmod o+rx {} +
find /opt/dr3/web/static -type f -exec chmod o+r {} +
find /opt/dr3/uploads -maxdepth 1 -type f -name 'lo-*.zip' -exec chmod o+r {} +

# Insert the include right before the "# Main location" comment in the 443
# server block (unique anchor — exactly one such line exists in the file).
ANCHOR_COUNT=$(grep -cF '# Main location' "$VHOST")
if [ "$ANCHOR_COUNT" -ne 1 ]; then
  echo "ERROR: expected exactly one '# Main location' line, found $ANCHOR_COUNT - aborting (vhost untouched)" >&2
  exit 1
fi
sed -i '/# Main location/i\    include /etc/nginx/snippets/dr3-static.conf;' "$VHOST"

if ! nginx -t; then
  echo "ERROR: nginx -t failed; restoring backup" >&2
  cp "${VHOST}.bak-${TS}" "$VHOST"
  exit 1
fi
systemctl reload nginx
sleep 1

echo "--- verify ---"
curl -sk -o /dev/null -w 'static logo: %{http_code} in %{time_total}s\n' https://byagersi.com/rally/static/logo.png
curl -sk -o /dev/null -w 'rally root:  %{http_code}\n' https://byagersi.com/rally/
for f in /opt/dr3/uploads/lo-*.zip; do
  [ -e "$f" ] || continue
  v=$(basename "$f" .zip); v=${v#lo-}
  curl -skI "https://byagersi.com/rally/files/lo-$v.zip" | head -1
done
curl -sk -o /dev/null -w 'staging hidden: %{http_code} (404 expected)\n' https://byagersi.com/rally/files/lo-staging.zip
