#!/bin/bash
# Read-only: find club_stage_states.comp_damage gaps for one championship.
# A "gap" = a driver has a clean finished stage_run with comp_damage_json but
# their club_stage_states row for that flat index is NULL/empty (the pre-fix
# stage-complete 500 rolled back the upsert). Flags rows where NO run carries
# damage either (NEEDS-LOG) vs recoverable straight from stage_runs.
# usage: scan_comp_damage_gaps.sh <event_id> [flat,comma,list]
cd /opt/dr3/web
E="${1:?event id required}"
F="${2:-}"

/opt/dr3/.venv/bin/python - "$E" "$F" <<'EOF'
import json, re, sys
ev = sys.argv[1]
flats = [int(x) for x in sys.argv[2].split(',')] if len(sys.argv) > 2 and sys.argv[2] else None
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

def flat_filter():
    if not flats:
        return '', []
    return ' AND flat_stage_index IN (%s)' % ','.join(['%s']*len(flats)), flats

ff, fa = flat_filter()

# clean runs (finished, end=0, time>0) with damage
q = f"""SELECT username, flat_stage_index, id, time_ms, LENGTH(comp_damage_json) AS dmg_len, received_at
        FROM stage_runs WHERE event_id=%s AND player_finished=1 AND player_end_status=0
          AND time_ms>0{ff} ORDER BY username, flat_stage_index, id"""
cur.execute(q, [ev]+fa)
clean = {}
for u, flat, rid, t, dlen, at in cur.fetchall():
    if flat is None: continue
    clean.setdefault(u, {}).setdefault(flat, []).append((rid, t, dlen, at))

# any run (incl. non-clean) with damage — fallback source
cur.execute(f"""SELECT username, flat_stage_index, id, LENGTH(comp_damage_json) AS dmg_len, received_at
                FROM stage_runs WHERE event_id=%s{ff} ORDER BY username, flat_stage_index, id""", [ev]+fa)
anyrun = {}
for u, flat, rid, dlen, at in cur.fetchall():
    if flat is None: continue
    anyrun.setdefault(u, {}).setdefault(flat, []).append((rid, dlen, at))

# club_stage_states damage present?
cur.execute(f"""SELECT username, flat_stage_index, LENGTH(comp_damage_json) AS dmg_len
                FROM club_stage_states WHERE event_id=%s{ff}""", [ev]+fa)
css = {}
for u, flat, dlen in cur.fetchall():
    if flat is None: continue
    css.setdefault(u, {})[flat] = dlen

def best_clean(u, flat):
    runs = clean.get(u, {}).get(flat, [])
    # lowest time wins (the credited run)
    return min(runs, key=lambda r: r[1]) if runs else None

rows = []
users = sorted(set(clean) | set(anyrun))
for u in users:
    for flat in sorted(set(clean.get(u, {})) | set(anyrun.get(u, {}))):
        css_dmg = css.get(u, {}).get(flat)
        bc = best_clean(u, flat)
        # any run with damage (prefer clean lowest-time, else latest any-run)
        src = None
        if bc and bc[2]:
            src = ('clean', bc[0], bc[2])
        else:
            cand = [r for r in anyrun.get(u, {}).get(flat, []) if r[1]]
            if cand:
                src = ('any', cand[-1][0], cand[-1][1])
        if css_dmg:
            continue  # fine
        rows.append((u, flat, css_dmg, bc, src))

print(f'event={ev}  gaps (club_stage_states.comp_damage empty): {len(rows)}')
db_ok = [r for r in rows if r[4]]
need_log = [r for r in rows if not r[4]]
print(f'  recoverable from stage_runs: {len(db_ok)}')
print(f'  NEEDS-LOG (no run carries damage): {len(need_log)}')
for u, flat, css_dmg, bc, src in rows:
    bcs = f'clean#{bc[0]} t={bc[1]} dmg={bc[2]}' if bc else 'no-clean-run'
    s = f'{src[0]}#{src[1]} dmg={src[2]}' if src else 'NONE'
    print(f'   {u:<14} flat={flat:>2}  css={css_dmg}  best_clean[{bcs}]  source[{s}]')
EOF
