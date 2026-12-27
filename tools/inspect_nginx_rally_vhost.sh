#!/bin/bash
# Read the byagersi.com vhost directly (world-readable), list log paths,
# and snapshot live connections to the gunicorn port.
echo "=== /etc/nginx/sites-available/byagersi.com ==="
cat /etc/nginx/sites-available/byagersi.com 2>&1
echo "=== /var/log/nginx ==="
ls -la /var/log/nginx/ 2>&1
echo "=== live TCP to 127.0.0.1:8001 ==="
ss -tn state established '( sport = :8001 or dport = :8001 )' 2>/dev/null | head -n 30
echo "=== gunicorn worker etime now ==="
ps -eo pid,rss,etime,args | grep -E '[g]unicorn'
