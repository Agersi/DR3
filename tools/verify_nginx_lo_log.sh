#!/bin/bash
# Verify the LO access-log change: baseline HTTPS health + a synthetic LO probe that must
# land in /var/log/nginx/dr3_lo.log with fn="<method>". Needs root (reads nginx log).
echo "## baseline HTTPS health (public, via box) ##"
for p in /rally/ / /rollerbot; do
  code=$(curl -sk -o /dev/null -w '%{http_code}' --resolve byagersi.com:443:127.0.0.1 "https://byagersi.com$p")
  echo "  $p -> $code"
done

echo "## gunicorn backend (127.0.0.1:8001) alive? ##"
curl -s -o /dev/null -w '  127.0.0.1:8001/ -> %{http_code}\n' http://127.0.0.1:8001/ || echo "  backend not responding"

echo "## synthetic LO probe (no token -> expect 401/405, but MUST log fn=) ##"
curl -sk -o /dev/null -w '  LO probe -> %{http_code}\n' -X POST \
  -H 'X-EgoNet-Function: Test.Probe' \
  -H 'Content-Type: application/egonet-stream' \
  --resolve byagersi.com:443:127.0.0.1 \
  "https://byagersi.com/rally/lo/orig/clubs/probe/RP17/1.18.0/STEAM/x"

sleep 1
echo "## /var/log/nginx/dr3_lo.log (last 5 lines) ##"
tail -n 5 /var/log/nginx/dr3_lo.log 2>/dev/null || echo "  (log file not created yet)"
