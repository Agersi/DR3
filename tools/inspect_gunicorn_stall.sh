#!/bin/bash
# Live-stall forensics for DR3 gunicorn (127.0.0.1:8001). Read-only.
# Shows what the workers are doing right now: process states, open fds (an
# in-flight download shows as an open .zip), TCP peers on 8001/443, the nginx
# vhost's rally/download locations + timeouts, recent access lines, and the
# service journal. Prints no secrets (journal lines redacted).
echo "=== date ==="
date -u
echo "=== gunicorn procs ==="
ps -eo pid,ppid,stat,rss,etime,args | grep -E '[g]unicorn'
echo "=== per-worker: state + open fds (non-socket) + socket count ==="
for p in $(pgrep -f 'gunicorn --bind 127.0.0.1:8001'); do
  echo "--- pid $p ---"
  grep -E '^(State|Threads)' /proc/$p/status 2>/dev/null
  ls -l /proc/$p/fd 2>/dev/null | grep -vE 'socket:|/dev/null|pipe:|anon_inode'
  echo "sockets: $(ls -l /proc/$p/fd 2>/dev/null | grep -c 'socket:\[')"
done
echo "=== where LO release zips live on disk ==="
find /opt/dr3 -maxdepth 4 -name '*.zip' 2>/dev/null | head -n 10
echo "=== established TCP on port 8001 ==="
ss -tn state established '( sport = :8001 or dport = :8001 )' | head -n 40
echo "=== established TCP on port 443 (top peers) ==="
ss -tn state established '( sport = :443 )' | awk 'NR>1{print $5}' | sort | uniq -c | sort -rn | head -n 20
echo "=== vhost: rally/download locations + timeouts ==="
grep -nE 'location|proxy_pass|proxy_(read|send|connect)_timeout|sendfile' /etc/nginx/sites-available/byagersi.com 2>/dev/null
echo "=== access log: last 40 completed requests ==="
tail -n 40 /var/log/nginx/access.log 2>/dev/null
echo "=== all /download/lo lines across rotated access logs ==="
zgrep -h 'download/lo' /var/log/nginx/access.log* 2>/dev/null | tail -n 30
echo "=== local probe of gunicorn :8001 (5s cap) ==="
timeout 5 curl -s -o /dev/null -w 'local -> %{http_code} in %{time_total}s\n' http://127.0.0.1:8001/api/lo/version || echo "local probe timed out or failed (workers likely busy)"
echo "=== dr3-web journal (last 40) ==="
journalctl -u dr3-web.service --no-pager -n 40 2>/dev/null | sed -E 's/(PASSWORD|SECRET|KEY|TOKEN)=\S*/\1=**/g'
