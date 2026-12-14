#!/usr/bin/env python3
"""Run one EgoNet RPC through the deployed dispatcher with a live token and
print the result (or the full traceback) — for debugging /lo/ channel issues.

Usage (VPS):
    /opt/dr3/.venv/bin/python debug_lo_dispatch.py METHOD [PARAMS_JSON] [--club CLUB_ID]

--club picks a live token from any member of that club instead of the newest
token in the DB (useful to see what a specific club's members get served).

Example:
    /opt/dr3/.venv/bin/python debug_lo_dispatch.py Clubs.GetClubs --club club-302ec2f1
"""
import json
import os
import re
import sys


def main() -> int:
    argv = sys.argv[1:]
    club_id = None
    for i, a in enumerate(argv):
        if a == '--club':
            club_id = argv[i + 1]
            del argv[i:i + 2]
            break
    method = argv[0] if len(argv) > 0 else 'Clubs.GetClubs'
    params = json.loads(argv[1]) if len(argv) > 1 else {}

    env_file = '/opt/dr3/web/.env'
    env = {}
    for line in open(env_file):
        line = line.strip()
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            env[k] = v
    os.environ.setdefault('SECRET_KEY', env.get('SECRET_KEY', ''))
    os.environ.setdefault('DATABASE_URL', env['DATABASE_URL'])

    sys.path.insert(0, '/opt/dr3')
    sys.path.insert(0, '/opt/dr3/web')

    import pymysql
    m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)',
                 env['DATABASE_URL'])
    conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                           user=m.group(1), password=m.group(2),
                           database=m.group(5).split('?')[0])
    cur = conn.cursor()
    if club_id:
        cur.execute(
            "SELECT gt.token FROM game_tokens gt "
            "JOIN club_members cm ON cm.user_id = gt.user_id "
            "WHERE gt.revoked_at IS NULL AND cm.club_id = %s "
            "ORDER BY gt.id DESC LIMIT 1", (club_id,))
        row = cur.fetchone()
        if row is None:
            print(f'no live token for a member of {club_id}')
            return 1
        token = row[0]
    else:
        cur.execute("SELECT token FROM game_tokens WHERE revoked_at IS NULL "
                    "ORDER BY id DESC LIMIT 1")
        token = cur.fetchone()[0]

    from dr2server.api_client import UpstreamClient
    from dr2server.dispatcher import RpcDispatcher

    d = RpcDispatcher(None, api_client=UpstreamClient(
        'http://127.0.0.1:8001', api_token=token))
    try:
        result = d.dispatch(method, params)
    except Exception:
        import traceback
        traceback.print_exc()
        return 1
    if isinstance(result, bytes):
        print(f'{method} -> {len(result)} raw bytes (template relay)')
    else:
        print(f'{method} -> ' + json.dumps(result, default=str)[:2000])
    return 0


if __name__ == '__main__':
    sys.exit(main())
