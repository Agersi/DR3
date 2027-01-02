#!/bin/bash
# Inspect what the LO EgoNet channel serves: POST /lo/orig/clubs/... on the box
# with a live token, then decode the vdic response (club names + each
# challenge's physics restriction array). Token is never printed.
#
# Optional args:
#   $1 club id — pick a live token from a member of that club (default: newest token in the DB)
#   $2 User-Agent (default: Legacy Overhaul/0.96) — fallback version signal, used
#      only when the path version is unparseable; "no-version" omits the header.
#   $3 DLL version path segment (default: 0.7.46) — the AUTHORITATIVE signal:
#      the version gate serves the tyre keys only to a parseable version
#      >= DLL 0.7.44 / v0.95; pass an older segment (e.g. 0.7.43) to see the
#      stripped challenge.
cd /opt/dr3/web
CLUB="${1:-}"
UA="${2:-Legacy Overhaul/0.96}"
PV="${3:-0.7.46}"
[ "$UA" = "no-version" ] && UA=""
TOKEN=$(/opt/dr3/.venv/bin/python - "$CLUB" <<'EOF'
import re, sys
import pymysql
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
club = sys.argv[1]
if club:
    cur.execute("SELECT gt.token FROM game_tokens gt JOIN club_members cm ON cm.user_id = gt.user_id WHERE gt.revoked_at IS NULL AND cm.club_id = %s ORDER BY gt.id DESC LIMIT 1", (club,))
else:
    cur.execute("SELECT token FROM game_tokens WHERE revoked_at IS NULL ORDER BY id DESC LIMIT 1")
row = cur.fetchone()
if row is None:
    sys.exit(f'no live token{" for a member of " + club if club else ""}')
print(row[0])
EOF
) || exit 1
printf 'vdic\x00\x00\x00\x00' > /tmp/lo_req.bin
UA_ARG=()
[ -n "$UA" ] && UA_ARG=(-H "User-Agent: $UA")
CODE=$(curl -s -D /tmp/lo_hdrs.txt -o /tmp/lo_resp.bin -w "%{http_code}" http://127.0.0.1:8001/lo/orig/clubs/$PV/RP17/1.18.0/STEAM/x \
  -H "Content-Type: application/egonet-stream" \
  -H "X-EgoNet-Function: Clubs.GetClubs" \
  -H "X-EgoNet-SessionID: $TOKEN" \
  "${UA_ARG[@]}" \
  --data-binary @/tmp/lo_req.bin)
echo "== POST /lo/orig/clubs/$PV/... -> HTTP $CODE (token redacted${CLUB:+, club=$CLUB}, path-ver=$PV, UA=${UA:-<none>}) =="
grep -i '^X-EgoNet-' /tmp/lo_hdrs.txt | sed 's/^/  header: /'
cd /opt/dr3 && /opt/dr3/.venv/bin/python - <<'EOF'
import sys
sys.path.insert(0, '/opt/dr3')
from dr2server.egonet import decode_stream
raw = open('/tmp/lo_resp.bin', 'rb').read()
print(f'body: {len(raw)} bytes, magic={raw[:4]!r}')
p = decode_stream(raw)
if set(p) == {'raw_base64'}:
    print('response is not a vdic stream')
    sys.exit(0)
chals = p.get('Challenges', [])
print(f'clubs={len(p.get("Clubs", []))} challenges={len(chals)}')
for c in chals:
    name = c.get('Name', '?')
    phys = c.get('physics')
    evts = c.get('Events', [])
    tyre_bits = [f' ty={c["tyre_compounds"]}' if 'tyre_compounds' in c else '',
                 f' tydef={c["tyre_default"]}' if 'tyre_default' in c else '',
                 f' tuning={c.get("tuning")}' if 'tuning' in c else '']
    print(f'  challenge {name!r} physics={phys!r} events={len(evts)}' + ''.join(tyre_bits))
    for i, e in enumerate(evts):
        for j, s in enumerate(e.get('Stages', [])):
            if 'new_tyres' in s:
                print(f'    evt {i} stage {j} new_tyres={s.get("new_tyres")}')
EOF
