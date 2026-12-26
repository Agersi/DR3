#!/bin/bash
# Read-only verification (2026-12-26): Filipe asked to check `penalties_ms` in
# the DNF-fallback POSTs behind the 6 close-out time mismatches. LO's own
# convention is time_ms + penalties_ms == StageTime (the DLL only posts when
# the result total matches within 2 ms), so a mismatched row should carry
# penalties_ms exactly equal to the gap between its stored total and the
# EgoNet close-out stage_time.
#
# Of the 6 mismatch rows, 4 were wiped by tools/repair_dnf_fallback_rows.sh
# ('clear' resets the slot to the empty placeholder — REST POST body was never
# captured) and are unverifiable from the DR3 side. The 4 surviving slots:
#   DonDiEGO66  evt-9bccdd8e pos 41  left as-is (gap 80 s -> expect 80000)
#   Filipe411   evt-2078c0c9 pos 2   fillin  (gap  8 s -> expect  8000)
#   Agersi      evt-9bccdd8e pos 41  fillin  (gap ~0 s -> expect     0)
#   DomingoTis  evt-13bf5f83 pos 2   fillin  (gap ~0 s -> expect     0)
#
# Prints every slot in those club_results rows with race_status != 0 or
# penalties_ms > 0, plus the full target slots for cross-reference.
# Usage:  python tools/vps.py --run-script tools/inspect_dnf_penalties.sh
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python <<'PYEOF'
import json, re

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

# (event_id, username, global_pos, expected_penalties_ms, note)
TARGETS = [
    ('evt-9bccdd8e', 'DonDiEGO66', 41, 80000, 'left as-is; gap 80 s'),
    ('evt-2078c0c9', 'Filipe411',   2,  8000, 'fillin; gap 8 s (car-reset penalty)'),
    ('evt-9bccdd8e', 'Agersi',     41,     0, 'fillin; gap ~0 s'),
    ('evt-13bf5f83', 'DomingoTis', 2,     0, 'fillin; gap ~0 s'),
]

for eid, uname, pos, expect, note in TARGETS:
    cur.execute("SELECT total_time_ms, attempts_used, stages_json FROM club_results "
                "WHERE event_id=%s AND username=%s", (eid, uname))
    row = cur.fetchone()
    if not row:
        print(f'!! {eid} {uname}: NO ROW')
        continue
    tot, att, sj = row
    stages = json.loads(sj or '[]')
    slot = stages[pos] if pos < len(stages) and isinstance(stages[pos], dict) else {}
    pm = slot.get('penalties_ms') or 0
    verdict = 'OK' if pm == expect else f'MISMATCH (expect {expect})'
    print(f'== {eid} {uname} pos={pos} [{note}]')
    print(f'   target slot: time_ms={slot.get("time_ms")} penalties_ms={pm} rs={slot.get("race_status", 0)} '
          f'percent={slot.get("percent_of_stage_completed")} submitted_at={slot.get("submitted_at")}')
    print(f'   -> penalties_ms {verdict}; row total={tot} attempts={att or 0}')
    for i, s in enumerate(stages):
        if not isinstance(s, dict):
            continue
        if (s.get('race_status') or 0) != 0 or (s.get('penalties_ms') or 0) > 0:
            print(f'   ctx pos={i}: time_ms={s.get("time_ms")} penalties_ms={s.get("penalties_ms") or 0} '
                  f'rs={s.get("race_status", 0)} percent={s.get("percent_of_stage_completed")} '
                  f'submitted_at={s.get("submitted_at")}')
    print()
conn.close()
PYEOF
