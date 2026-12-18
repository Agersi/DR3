#!/bin/bash
# Final LO-session forensics (needs root for nginx log): stage_runs/best_times
# row timestamps (created vs updated = single merge POST or two flushed halves),
# full nginx method list for the session, and any since-flushed [STAGE]/[TT] burst.
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'PYEOF'
import re
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1),
                       password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor(pymysql.cursors.DictCursor)
for t, ids in (('stage_runs', (2379, 2381)), ('best_times', (2081, 2082))):
    cur.execute(f"SELECT * FROM {t} WHERE id IN ({','.join(str(i) for i in ids)})")
    for r in cur.fetchall():
        keep = {k: v for k, v in r.items() if k not in ('ghost_data_b64', 'splits_json')}
        print(f"== {t} ==")
        for k, v in keep.items():
            print(f"  {k} = {v!r}")
PYEOF
echo "## nginx: which log files carry the IP ##"
grep -c '93\.160\.209\.8' /var/log/nginx/dr3_lo.log /var/log/nginx/dr3_lo.log.1 2>/dev/null
echo "## nginx session lines (current log) ##"
grep '93\.160\.209\.8' /var/log/nginx/dr3_lo.log | tail -n 60
echo "## journal since 01:25 (buffered burst check) ##"
journalctl -u dr3-web.service --since '2026-12-17 01:25:00' --no-pager 2>&1 \
 | grep -E '\[STAGE\]|\[TT\]|\[LB\]|\[LO\]|\[STREAM\]|\[CLUBS\]|Traceback|ERROR|WARNING' | tail -n 120
