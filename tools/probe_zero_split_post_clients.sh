#!/bin/bash
# Probe for Filipe's follow-up question (dr3_dnf_splits_followup_2026-12-27.md):
# the [0.0] stage-detail rows are written by a non-LO Python program on the
# players' machines (UA Python-urllib/3.12). Which clients do those players run?
#
# 1) DB: every stage_runs row with splits=[0.0] or time_ms=0, plus club_results
#    entries whose stages_json carries splits == [0.0].
# 2) Nginx (all rotated logs, Dec 17 -> now): every stage-detail AND
#    stage-complete POST line -> IP + UA; each DB row matched by timestamp
#    (±5 s) so DLL (WinHTTP "Legacy Overhaul") vs Python writers separate.
# 3) Per involved IP: full request fingerprint — UA mix, top paths, old-DR3-
#    client endpoints (client-version poll, zip downloads), LO mirror paths
#    (/lo/<phy>/mirror/<dll version>/... carry the installed LO version).
#
# Read-only. Usage: python tools/vps.py --sudo --run-script tools/probe_zero_split_post_clients.sh
set -u

cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python <<'PYEOF'
import re, glob, gzip, datetime as dt
from collections import Counter, defaultdict

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
user, pw, host, port, dbname = m.group(1), m.group(2), m.group(3), int(m.group(4) or 3306), m.group(5).split('?')[0]
import pymysql
conn = pymysql.connect(host=host, port=port, user=user, password=pw, database=dbname)
cur = conn.cursor()

zero_rows = []
print('== stage_runs rows with splits=[0.0] or time_ms=0 ==')
cur.execute("""SELECT id, username, event_id, source_type, flat_stage_index, time_ms,
                      LEFT(splits_json, 60), received_at
               FROM stage_runs
               WHERE splits_json LIKE '[0.0]%' OR time_ms = 0
               ORDER BY received_at""")
for r in cur.fetchall():
    zero_rows.append(r)
    print(' ', r)

print()
print('== club_results entries with splits == [0.0] (Python-side scan) ==')
cur.execute("SELECT event_id, username, stages_json FROM club_results")
import json as _json
for eid, uname, sj in cur.fetchall():
    if not sj:
        continue
    try:
        stages = _json.loads(sj)
    except ValueError:
        continue
    for i, s in enumerate(stages):
        if isinstance(s, dict) and s.get('splits') == [0.0]:
            print(f'  evt={eid} {uname} pos={i} t={s.get("time_ms")}ms '
                  f'rs={s.get("race_status", 0)} pct={s.get("percent_of_stage_completed")}')
conn.close()

# ---- nginx: read every available access log once ----------------------------
def open_log(p):
    return gzip.open(p, 'rt', errors='replace') if p.endswith('.gz') else open(p, errors='replace')

logs = sorted(glob.glob('/var/log/nginx/access.log*'))
MONTHS = {m: i + 1 for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'])}

def parse_ts(ts):
    try:
        parts = ts.split(':')           # ['27/Dec/2026', '15', '37', '00 +0000']
        day, mon, year = parts[0].split('/')
        h, mi = int(parts[1]), int(parts[2])
        s = int(parts[3].split()[0]) if len(parts) > 3 else 0
        return dt.datetime(int(year), MONTHS[mon], int(day), h, mi, s)
    except Exception:
        return None

posts = defaultdict(list)   # ip -> [(dt, method, path, ua)]
all_lines = defaultdict(list)  # ip -> [raw line]
for p in logs:
    for line in open_log(p):
        ip = line.split(' ', 1)[0]
        all_lines[ip].append(line.rstrip())
        if 'stage-detail' not in line and 'stage-complete' not in line:
            continue
        parts = line.split('"')
        if len(parts) < 6:
            continue
        req = parts[1].split()
        ua = parts[5]
        ts = parse_ts(line.split('[', 2)[1].split(']', 1)[0])
        posts[ip].append((ts, req[0], req[1], ua))

print()
print('== every stage-detail / stage-complete POST line (Dec 17 -> now) ==')
for ip in sorted(posts):
    for ts, method, path, ua in sorted(posts[ip], key=lambda x: x[0] or dt.datetime.min):
        print(f'  {ts} {ip} {method} {path.split("?")[0]} [{ua}]')

print()
print('== match DB rows to POST lines (±5 s) ==')
involved = set()
for r in zero_rows:
    rid, uname, ev, stype, idx, tms, splits, received = r
    hits = []
    for ip, entries in posts.items():
        for ts, method, path, ua in entries:
            if ts and abs((ts - received).total_seconds()) <= 5:
                hits.append(f'{ip} {method} {path.split("?")[0]} [{ua}]')
                involved.add(ip)
    print(f'  row {rid} {uname} ev={ev} idx={idx} t={tms}ms splits={splits} '
          f'at {received} -> {hits or "no POST line in available logs (rotated out or other path)"}')

# ---- per-IP fingerprint ------------------------------------------------------
print()
print('== per-IP request fingerprint (Dec 17 -> now) ==')
MIRROR_RE = re.compile(r'/lo/(\w+)/mirror/([\d.]+)/')
for ip in sorted(involved):
    lines = all_lines.get(ip, [])
    uas = Counter()
    paths = Counter()
    mirrors = Counter()
    interesting = []
    for line in lines:
        parts = line.split('"')
        ua = parts[5] if len(parts) > 5 else '?'
        req = parts[1].split() if len(parts) > 1 else ['?']
        path = req[1].split('?')[0] if len(req) > 1 else '?'
        uas[ua] += 1
        paths[path] += 1
        mm = MIRROR_RE.search(path)
        if mm:
            mirrors[f'{mm.group(1)} v{mm.group(2)}'] += 1
        low = path.lower()
        if any(k in low for k in ('client-version', '.zip', '/download', 'token-test', '/login', '/register')):
            ts = line.split('[', 2)[1].split(']', 1)[0] if '[' in line else '?'
            interesting.append(f'{ts} {req[0]} {path} [{ua}]')
    print(f'-- IP {ip}: {len(lines)} requests')
    print('   UAs:', dict(uas))
    print('   top paths:', paths.most_common(12))
    print('   LO mirror (physics v dll):', dict(mirrors) or 'none seen')
    if interesting:
        print('   client-endpoint hits:')
        for i in interesting[:40]:
            print('     ', i)
PYEOF
