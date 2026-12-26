#!/bin/bash
# Dump DataMining.DataEvent records from lo_debug.jsonl — StageEnded snapshot
# forensics for the stage-detail ingestion halves. Always prints a compact
# summary line per record; with FULL as 4th arg, also every key/value pair.
# Read-only.
# Usage (via vps.py --run-script): tools/inspect_lo_dataevent.sh [ROUTE] [USER] [YYYY-MM-DD] [FULL]
set -u
ROUTE_F="${1:--}"
USER_F="${2:--}"
DATE_F="${3:--}"
FULL_F="${4:-0}"
# '-' sentinel = no filter (empty args are lost in remote word-splitting).
[ "$ROUTE_F" = "-" ] && ROUTE_F=""
[ "$USER_F" = "-" ] && USER_F=""
[ "$DATE_F" = "-" ] && DATE_F=""
[ "$FULL_F" = "-" ] && FULL_F="0"
/opt/dr3/.venv/bin/python - "$ROUTE_F" "$USER_F" "$DATE_F" "$FULL_F" <<'EOF'
import json, sys

route_f, user_f, date_f, full_f = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
try:
    f = open('/opt/dr3/web/lo_debug.jsonl')
except FileNotFoundError:
    print('(no lo_debug.jsonl)')
    sys.exit(0)

SUMMARY_KEYS = ('event', 'challenge_type', 'track_model_id', 'stage_time_seconds',
                'vehicle_id', 'player_finished', 'race_position',
                'event_id', 'championship_id', 'journey_event_id',
                'discipline_id', 'stage_count')

def field_map(data):
    keys = data.get('keys') or []
    vals = data.get('values') or []
    return dict(zip(keys, vals))

n = 0
for line in f:
    try:
        rec = json.loads(line)
    except Exception:
        continue
    if rec.get('method') != 'DataMining.DataEvent':
        continue
    ts = rec.get('ts') or ''
    if route_f and rec.get('route') != route_f:
        continue
    if user_f and rec.get('user') != user_f:
        continue
    if date_f and not ts.startswith(date_f):
        continue
    stats = (rec.get('req') or {}).get('Statistics') or {}
    data = stats.get('Data') or {}
    m = field_map(data)
    n += 1
    bits = ' '.join('%s=%r' % (k, m.get(k)) for k in SUMMARY_KEYS if k in m)
    print(ts, rec.get('route'), rec.get('user'), bits)
    if full_f == '1':
        for k, v in m.items():
            print('   %-32s %r' % (k, v))
print('(%d records)' % n)
EOF
