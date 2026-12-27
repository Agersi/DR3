#!/bin/bash
# Additive: isolated gunicorn pool for DR3 uploads (dr3-upload.service on
# 127.0.0.1:8002) + an nginx location so /rally/upload* never occupies a
# worker of the main site pool (8001). Multi-GB release uploads are buffered
# by nginx to disk first (default proxy_request_buffering), so the upload
# pool only sees a fast local-disk copy; it also gets its own long timeout
# (--timeout 3600) for slow connections.
#
# What it does, all additive:
#   1. writes /etc/systemd/system/dr3-upload.service (new unit; timestamped
#      backup if a previous version exists), enables + (re)starts it.
#   2. writes /etc/nginx/snippets/dr3-upload.conf (new file) and, when the
#      include line is not in the vhost yet, inserts ONE include line before
#      the unique "# Main location" anchor (timestamped backup first).
#   3. nginx -t gate with automatic vhost restore on failure, then reload
#      (no restart) — only when something actually changed.
# Idempotent: re-running leaves everything untouched unless content differs.
set -euo pipefail

UNIT=/etc/systemd/system/dr3-upload.service
SNIPPET=/etc/nginx/snippets/dr3-upload.conf
VHOST=/etc/nginx/sites-available/byagersi.com

[ -x /opt/dr3/.venv/bin/gunicorn ] || { echo "ERROR: /opt/dr3/.venv/bin/gunicorn missing" >&2; exit 1; }
/opt/dr3/.venv/bin/gunicorn --help 2>&1 | grep -qF -- '--control-socket' \
  || { echo "ERROR: gunicorn lacks --control-socket (two instances must not share the default control socket)" >&2; exit 1; }

# --- 1. systemd unit (mirror of dr3-web.service; port/timeout/socket differ) -
if [ -f "$UNIT" ]; then
  cp "$UNIT" "${UNIT}.bak-$(date +%Y%m%d-%H%M%S)"
fi
cat > "$UNIT" <<'EOF'
[Unit]
Description=DR3 upload backend (isolated gunicorn pool for /upload)
After=network.target mariadb.service

[Service]
User=dr3
Group=dr3
WorkingDirectory=/opt/dr3/web
ExecStart=/opt/dr3/.venv/bin/gunicorn --bind 127.0.0.1:8002 --workers 2 --timeout 3600 --control-socket /home/dr3/.gunicorn/gunicorn-upload.ctl "app:create_app()"
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable dr3-upload.service >/dev/null 2>&1 || true
systemctl restart dr3-upload.service
sleep 4
ss -ltn | grep -q ':8002 ' || { echo "ERROR: port 8002 not listening" >&2; exit 1; }
echo "dr3-upload active: $(systemctl is-active dr3-upload.service)"

# --- 2. nginx snippet + (one-time) include line -----------------------------
BEFORE=$(md5sum "$SNIPPET" 2>/dev/null || echo none)
cat > "$SNIPPET" <<'EOF'
# DR3 upload offload — added 2026-12-27 (additive; tools/add_dr3_upload_service.sh).
# /rally/upload* is routed to the isolated gunicorn pool on 8002 so multi-GB
# release uploads can never occupy a worker of the main site pool (8001).
# nginx buffers the request body to disk first (default proxy_request_buffering),
# so the upload pool only sees a fast local-disk copy. client_max_body_size must
# stay in sync with MAX_UPLOAD_BYTES (5 GB) in app/preview.py.
location ^~ /rally/upload {
    client_max_body_size 5G;
    proxy_pass http://127.0.0.1:8002/upload;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_connect_timeout 60s;
    proxy_send_timeout 3600s;
    proxy_read_timeout 3600s;
}
EOF
AFTER=$(md5sum "$SNIPPET")

CHANGED_VHOST=0
TS=''
if ! grep -qF 'dr3-upload' "$VHOST"; then
  TS=$(date +%Y%m%d-%H%M%S)
  cp "$VHOST" "${VHOST}.bak-${TS}"
  ANCHOR_COUNT=$(grep -cF '# Main location' "$VHOST")
  if [ "$ANCHOR_COUNT" -ne 1 ]; then
    echo "ERROR: expected exactly one '# Main location' line, found $ANCHOR_COUNT - aborting (vhost untouched)" >&2
    exit 1
  fi
  sed -i '/# Main location/i\    include /etc/nginx/snippets/dr3-upload.conf;' "$VHOST"
  CHANGED_VHOST=1
fi

if [ "$CHANGED_VHOST" -eq 1 ] || [ "${AFTER%% *}" != "${BEFORE%% *}" ]; then
  if ! nginx -t; then
    if [ "$CHANGED_VHOST" -eq 1 ]; then
      echo "ERROR: nginx -t failed; restoring vhost backup" >&2
      cp "${VHOST}.bak-${TS}" "$VHOST"
    fi
    exit 1
  fi
  systemctl reload nginx
  sleep 1
else
  echo "vhost + snippet unchanged - no nginx reload needed"
fi

echo "--- verify ---"
curl -sk -o /dev/null -w 'upload page (anon): %{http_code} (302 to login expected)\n' https://byagersi.com/rally/upload
journalctl -u dr3-upload.service --no-pager | grep -F 'GET /upload' | tail -1 || true
curl -sk -o /dev/null -w 'rally root:  %{http_code}\n' https://byagersi.com/rally/
