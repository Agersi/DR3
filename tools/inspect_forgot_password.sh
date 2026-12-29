#!/bin/bash
# Probe DR3 password-reset attempts on the VPS: nginx access-log hits for
# /forgot_password + /reset_password (all rotated logs) and gunicorn
# tracebacks inside the window — answers "why did POST /rally/forgot_password
# return 500".
# Usage (via vps.py --sudo --run-script): tools/inspect_forgot_password.sh [SINCE] [UNTIL]
S=${1:-"2026-12-28 00:00:00"}
U=${2:-}
echo "== box time / tz =="
date
readlink /etc/localtime 2>/dev/null || cat /etc/timezone 2>/dev/null
echo "== nginx access log hits (all rotated logs) =="
for f in /var/log/nginx/access.log /var/log/nginx/access.log.*.gz; do
  [ -e "$f" ] || continue
  case "$f" in
    *.gz) zgrep -a "forgot_password\|reset_password" "$f" 2>/dev/null ;;
    *) grep -a "forgot_password\|reset_password" "$f" 2>/dev/null ;;
  esac
done | tail -n 60
echo "== gunicorn journal: Flask exceptions $S -> ${U:-now} =="
if [ -n "$U" ]; then
  journalctl -u dr3-web.service --since "$S" --until "$U" --no-pager \
    | grep -a -B 2 -A 45 "Exception on" | tail -n 250
else
  journalctl -u dr3-web.service --since "$S" --no-pager \
    | grep -a -B 2 -A 45 "Exception on" | tail -n 250
fi
