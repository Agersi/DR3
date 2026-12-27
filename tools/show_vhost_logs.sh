#!/bin/bash
# Show which log files the byagersi.com vhost writes to + list /var/log/nginx.
# Usage: python tools/vps.py --sudo --run-script tools/show_vhost_logs.sh
set -u
echo "== access_log/error_log directives in enabled sites =="
grep -rn "access_log\|error_log" /etc/nginx/sites-enabled/ 2>/dev/null
grep -rn "access_log\|error_log" /etc/nginx/conf.d/ 2>/dev/null
echo
echo "== /var/log/nginx listing =="
ls -la /var/log/nginx/
