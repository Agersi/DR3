#!/bin/bash
# Count DataMining.DataEvent StageEnded snapshots in lo_debug.jsonl by
# (challenge_type, route) — read-only forensics for the source-type labelling.
# With MIX as 2nd arg: per-(challenge_type, track_model_id, discipline_id)
# counts instead, to see which tracks carry which type.
# Usage (via vps.py --run-script): tools/count_datamining_chaltype.sh [YYYY-MM-DD] [MIX]
set -u
DATE_F="${1:--}"
MODE_F="${2:-0}"
[ "$DATE_F" = "-" ] && DATE_F=""
/opt/dr3/.venv/bin/python - "$DATE_F" "$MODE_F" <<'EOF'
import json, sys
from collections import Counter

date_f, mix_f = sys.argv[1], sys.argv[2]
try:
    f = open('/opt/dr3/web/lo_debug.jsonl')
except FileNotFoundError:
    print('(no lo_debug.jsonl)')
    sys.exit(0)
c = Counter()
per_user_by_type = {}
for line in f:
    try:
        rec = json.loads(line)
    except Exception:
        continue
    if rec.get('method') != 'DataMining.DataEvent':
        continue
    ts = rec.get('ts') or ''
    if date_f and not ts.startswith(date_f):
        continue
    stats = (rec.get('req') or {}).get('Statistics') or {}
    data = stats.get('Data') or {}
    if str(data.get('event', '')) != 'StageEnded':
        continue
    keys = data.get('keys') or []
    vals = data.get('values') or []
    m = dict(zip(keys, vals))
    ct = m.get('challenge_type')
    if mix_f == 'MIX':
        c[(ct, m.get('track_model_id'), m.get('discipline_id'))] += 1
    else:
        c[(ct, rec.get('route'))] += 1
        per_user_by_type.setdefault(rec.get('user'), Counter())[ct] += 1
if mix_f == 'MIX':
    print('-- (challenge_type, track_model_id, discipline_id) counts --')
    for (ct, tm, disc), n in sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        print('  challenge_type=%-4s track_model_id=%-5s discipline=%-3s %d'
              % (ct, tm, disc, n))
else:
    print('-- (challenge_type, route) counts --')
    for (ct, route), n in sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        print('  challenge_type=%-4s route=%-8s %d' % (ct, route, n))
    print('-- per user (challenge_type) --')
    for user, cc in sorted(per_user_by_type.items(), key=lambda kv: -sum(kv[1].values())):
        if sum(cc.values()) >= 3:
            print('  %-20s %s' % (user, dict(cc)))
EOF
