#!/bin/bash
# Deploy the byagersi.com vhost change that adds a dedicated LO access log (dr3_lo).
# Safe pattern: backup -> swap -> nginx -t -> (reload if valid, else restore backup).
# Expects the new file already uploaded to /tmp/byagersi.com.new. Needs root.
set -u
SRC=/tmp/byagersi.com.new
LIVE=/etc/nginx/sites-available/byagersi.com
TS=$(date +%Y%m%d-%H%M%S)
BAK="$LIVE.bak-$TS"

echo "## pre-checks ##"
[ -s "$SRC" ]  || { echo "FATAL: $SRC missing/empty"; exit 1; }
[ -f "$LIVE" ] || { echo "FATAL: $LIVE missing"; exit 1; }
echo "source lines: $(wc -l < "$SRC")   live lines: $(wc -l < "$LIVE")"

echo "## backup current -> $BAK ##"
cp -p "$LIVE" "$BAK" || { echo "FATAL: backup failed, aborting (no change made)"; exit 1; }
echo "backup ok"

echo "## swap in new file ##"
cp "$SRC" "$LIVE" && chown root:root "$LIVE" && chmod 644 "$LIVE" && echo "swapped"

echo "## nginx -t (validate) ##"
if nginx -t; then
  echo "VALID -> graceful reload"
  systemctl reload nginx && echo "RELOADED OK"
  sleep 1
  echo "nginx active: $(systemctl is-active nginx)"
else
  echo "INVALID -> restoring backup $BAK"
  cp -p "$BAK" "$LIVE" && chown root:root "$LIVE" && chmod 644 "$LIVE"
  if nginx -t; then echo "RESTORED OK (backup valid again)"; else echo "FATAL: restore also failed"; fi
  exit 2
fi

echo "## post checks (localhost, expect: /rally/ 200, / 302, node apps responding) ##"
for p in /rally/ / /server/ /download_rb/; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1$p")
  echo "  $p -> $code"
done
