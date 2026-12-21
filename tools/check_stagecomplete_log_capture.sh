#!/bin/bash
# Read-only: does any server-side log capture the original stageComplete body
# (which carries comp_damage)? Checks lo_debug.jsonl (/lo/ EgoNet only) for
# comp_damage presence + our affected users, and nginx access logs for 500s on
# the stage-complete/stage-detail routes in the incident window.
cd /opt/dr3/web

echo '=== lo_debug.jsonl ==='
if [ -f lo_debug.jsonl ]; then
  echo "lines: $(wc -l < lo_debug.jsonl)"
  echo "time range:"; head -n1 lo_debug.jsonl | cut -c1-40; tail -n1 lo_debug.jsonl | cut -c1-40
  echo "distinct routes/paths (top 25):"
  /opt/dr3/.venv/bin/python - <<'PY'
import json, collections
routes = collections.Counter()
users_with_cd = collections.Counter()
cd_total = 0
for line in open('lo_debug.jsonl'):
    try: o = json.loads(line)
    except Exception: continue
    r = o.get('route') or o.get('path') or o.get('url') or '?'
    routes[r] += 1
    body = str(o.get('body','')) + str(o.get('payload','')) + str(o.get('data',''))
    if 'comp_damage' in line:
        cd_total += 1
        users_with_cd[o.get('username') or o.get('user') or '?'] += 1
for r,c in routes.most_common(25):
    print(f'   {c:>6}  {r}')
print(f'entries mentioning comp_damage: {cd_total}')
if users_with_cd:
    for u,c in users_with_cd.most_common():
        print(f'   {c:>4}  {u}')
PY
else
  echo 'lo_debug.jsonl not present'
fi

echo
echo '=== nginx access logs (stage-complete / stage-detail, 500s) ==='
for f in /var/log/nginx/access.log /var/log/nginx/access.log.1 /var/log/nginx/byagersi.com.access.log; do
  [ -f "$f" ] || continue
  echo "--- $f ---"
  grep -E 'stage-(complete|detail)' "$f" | awk '{print $9}' | sort | uniq -c | sed 's/^/   status /'
  echo "   500s on stage-complete/detail in window:"
  grep -E 'stage-(complete|detail)' "$f" | grep -E '" 500 ' | wc -l
done
