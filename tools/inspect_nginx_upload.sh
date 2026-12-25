#!/usr/bin/env bash
# Read-only inspection: current nginx upload limits, the DR3 /rally/ block,
# disk headroom for large uploads, and the gunicorn unit (worker timeout).
set -u

echo "=== client_max_body_size in effective config ==="
nginx -T 2>/dev/null | grep -n 'client_max_body_size' || echo "(none found)"

echo
echo "=== /etc/nginx/sites-available/byagersi.com (the only vhost) ==="
cat -n /etc/nginx/sites-available/byagersi.com

echo
echo "=== disk space (nginx body buffer + /opt/dr3/uploads land on root fs) ==="
df -h / | tail -1
nginx -T 2>/dev/null | grep -n 'client_body_temp_path' || echo "(client_body_temp_path: default /var/lib/nginx/body)"

echo
echo "=== dr3-web.service unit ==="
systemctl cat dr3-web.service 2>/dev/null || echo "(unit not found)"

echo
echo "=== gunicorn process cmdline (live timeout/worker settings) ==="
ps aux | grep '[g]unicorn' || echo "(no gunicorn process)"
