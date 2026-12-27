#!/bin/bash
# Dump the DR3 systemd units + disk/nginx-body-temp state (pre-upload-service forensics).
systemctl cat dr3-web.service 2>&1
echo '=== upload unit ==='
systemctl cat dr3-upload.service 2>&1 || true
echo '=== disk ==='
df -h / /opt /var/lib/nginx 2>/dev/null
echo '=== nginx body temp (defaults if absent) ==='
nginx -T 2>/dev/null | grep -E 'client_body_temp_path|client_body_buffer_size' || echo '(defaults: /var/lib/nginx/body, 8k/16k buffer)'
echo '=== gunicorn control sockets ==='
ls -la /home/dr3/.gunicorn/ 2>&1 || true
