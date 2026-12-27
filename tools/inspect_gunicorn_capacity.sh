#!/bin/bash
# Capacity check for the DR3 gunicorn instance (127.0.0.1:8001):
# worker count from the unit file, CPU/RAM headroom on the shared box,
# per-worker RSS, how /rally + downloads are served by nginx, and recent
# download traffic in the access logs. Read-only; prints no secrets
# (password/secret lines in the unit file are redacted).
echo "=== dr3-web.service unit ==="
systemctl cat dr3-web.service 2>/dev/null | sed -E 's/=(PASSWORD|SECRET|KEY)[^=]*=.*/=\1**/' | sed -E 's/(PASSWORD|SECRET|KEY)=.*/\1=**/'
echo "=== cpu / mem / load ==="
nproc
free -m
uptime
echo "=== top memory consumers (RSS KB) ==="
ps -eo rss,pid,args --sort=-rss | head -n 15 | sed -E 's/((PASSWORD|SECRET|KEY|TOKEN)[^ ]*)=([^ ]*)/\1=**/'
echo "=== gunicorn procs ==="
ps -eo pid,ppid,rss,etime,args | grep -E '[g]unicorn'
echo "=== nginx vhosts mentioning byagersi/rally ==="
grep -rlsE 'byagersi|rally' /etc/nginx/sites-enabled/ /etc/nginx/conf.d/ 2>/dev/null
for f in $(grep -rlsE 'server_name .*byagersi' /etc/nginx/sites-enabled/ /etc/nginx/conf.d/ 2>/dev/null); do
  echo "--- $f ---"
  grep -nE 'location|proxy_pass|root |alias |sendfile|gzip|limit_rate|try_files' "$f"
done
echo "=== recent /download access log lines (rotated included) ==="
zgrep -h 'download' /var/log/nginx/access.log* 2>/dev/null | tail -n 40
echo "=== nginx error log tail ==="
tail -n 15 /var/log/nginx/error.log 2>/dev/null
