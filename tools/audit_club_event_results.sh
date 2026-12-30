#!/bin/bash
# Read-only audit of per-stage completeness for one event: for every user with
# any activity, cross-reference stage_runs rows vs the authoritative
# club_results.stages_json entries per flat stage, and flag:
#   RUN_NO_EVENT / RUN_NO_TRACK  - run row incomplete (DNF close-out shape)
#   TWIN                        - 2+ run rows for one flat with <=1 s spread
#   RUNS_NO_RESULT              - run rows exist, club_results entry missing
#   RESULT_NO_RUNS              - result entry exists, no run row
#   RESULT_DNF                  - result entry race_status != 0
#   TIME_GAP                    - run time vs result time drift > 1 s
# Usage: audit_club_event_results.sh <EVENT_ID> [USERNAME]
cd /opt/dr3/web
E="${1:?usage: audit_club_event_results.sh EVENT_ID [USERNAME]}"
U="${2:-}"
/opt/dr3/.venv/bin/python - "$E" "$U" <<'EOF'
import json, re, sys
eid, uname = sys.argv[1], sys.argv[2]
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

cur.execute("SELECT legs_json, stages_json FROM events WHERE id=%s", (eid,))
row = cur.fetchone()
if not row:
    sys.exit(f"no such event: {eid}")
legs, top = [], json.loads(row[1] or '[]') or []
try:
    legs = json.loads(row[0] or '[]') or []
except ValueError:
    pass
if not legs:
    legs = [{'stages': top}] if top else []
flat = []
for leg in legs:
    for s in (leg.get('stages') or []):
        flat.append(int(s.get('track_id')) if s.get('track_id') is not None else None)
print(f"event {eid}: {len(legs)} legs, {len(flat)} stages "
      f"(tracks: {','.join('?' if t is None else str(t) for t in flat)})")

cur.execute("SELECT username, id, received_at, source_type, event_id, flat_stage_index, "
            "stage_index, track_model_id, time_ms, player_finished, player_end_status, "
            "LENGTH(splits_json) AS splits_len FROM stage_runs WHERE event_id=%s "
            "ORDER BY received_at", (eid,))
runs = {}   # username -> flat -> [rows]
for u, rid, at, src, ev, f, si, tr, t, fin, pes, sl in cur.fetchall():
    if uname and u != uname:
        continue
    runs.setdefault(u, {}).setdefault(f, []).append(
        (rid, at, src, ev, f, si, tr, t, fin, pes, sl))

cur.execute("SELECT username, stages_json FROM club_results WHERE event_id=%s", (eid,))
results = {}
for u, sj in cur.fetchall():
    if uname and u != uname:
        continue
    try:
        results[u] = json.loads(sj or '[]') or []
    except ValueError:
        results[u] = []

def entry_real(e):
    """A stages_json slot that actually happened (time set or DNF status)."""
    if not isinstance(e, dict) or not e:
        return False
    return int(e.get('time_ms') or 0) > 0 or int(e.get('race_status') or 0) != 0

total_flags = 0
for u in sorted(set(runs) | set(results)):
    rmap = runs.get(u, {})
    st = results.get(u, [])
    none_rs = rmap.pop(None, [])
    flats = sorted(set(rmap) | {i for i, e in enumerate(st) if entry_real(e)})
    if not flats and not none_rs:
        continue
    print(f"\n=== {u} ===")
    for (rid, at, src, ev, ff, si, tr, t, fin, pes, sl) in sorted(none_rs, key=lambda x: x[1]):
        total_flags += 1
        print(f"!! RUN_FLAT_NULL: #{rid} {at} src={src} stidx={si} track={tr} "
              f"ms={t} fin={fin} pes={pes} spl={sl}")
    for f in flats:
        rs = sorted(rmap.get(f, []), key=lambda x: x[1])
        e = st[f] if f < len(st) else None
        e = e if isinstance(e, dict) and e else None
        flags = []
        for (rid, at, src, ev, ff, si, tr, t, fin, pes, sl) in rs:
            if ev is None: flags.append('RUN_NO_EVENT')
            if tr is None: flags.append('RUN_NO_TRACK')
        if len(rs) > 1 and rs:
            ts = [x[7] or 0 for x in rs]
            if max(ts) - min(ts) <= 1000:
                flags.append(f"TWIN(n={len(rs)})")
        if rs and e is None:
            flags.append('RUNS_NO_RESULT')
        if e is not None and not rs and entry_real(e):
            flags.append('RESULT_NO_RUNS')
        if e is not None and int(e.get('race_status') or 0) != 0:
            flags.append(f"RESULT_DNF(rs={e.get('race_status')})")
        if e is not None and rs:
            # run rows store the penalised total (time_ms + penalties_ms)
            et = int(e.get('time_ms') or 0) + int(e.get('penalties_ms') or 0)
            rt = max([x[7] or 0 for x in rs])
            if et and rt and abs(et - rt) > 1000:
                flags.append(f"TIME_GAP(run={rt}ms, res+pen={et}ms)")
        if flags:
            total_flags += 1
        rdesc = '; '.join(
            f"#{rid} {at} src={src} flat={ff} stidx={si} track={tr} "
            f"ms={t} fin={fin} pes={pes} spl={sl}"
            for (rid, at, src, ev, ff, si, tr, t, fin, pes, sl) in rs)
        edesc = (f"res: time={e.get('time_ms')} rs={e.get('race_status')} "
                 f"pen={e.get('penalties_ms') or 0} "
                 f"spl={'y' if e.get('splits') else 'n'} sub={e.get('submitted_at')}"
                 if e else 'res: <none>')
        mark = '  ' if not flags else '!! '
        print(f"{mark}S{f + 1} (flat {f}, track {flat[f] if f < len(flat) else '?'}): "
              f"{rdesc} | {edesc}"
              + (f" | FLAGS: {','.join(sorted(set(flags)))}" if flags else ''))
print(f"\ntotal flagged stages: {total_flags}")
EOF
