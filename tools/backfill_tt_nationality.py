#!/usr/bin/env python3
"""Backfill best_times.nationality_id for rows filed before the column existed
(the in-game TT board flag). Source of truth: the driver's stage entries in
club_results.stages_json — the same field the club leaderboards resolve via
events.entry_nationality (most recent non-zero wins, across all events).

Dry run by default; pass `apply` to write.

Usage (VPS):
    /opt/dr3/.venv/bin/python backfill_tt_nationality.py [apply]
"""
import json
import os
import re
import sys


def main() -> int:
    apply = len(sys.argv) > 1 and sys.argv[1] == 'apply'

    env_file = '/opt/dr3/web/.env'
    env = {}
    for line in open(env_file):
        line = line.strip()
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            env[k] = v

    import pymysql
    m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)',
                 env['DATABASE_URL'])
    conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                           user=m.group(1), password=m.group(2),
                           database=m.group(5).split('?')[0])
    cur = conn.cursor()

    cur.execute('SELECT DISTINCT username FROM best_times WHERE nationality_id = 0')
    users = [r[0] for r in cur.fetchall()]
    print(f'{len(users)} user(s) with zero-nationality best rows')

    resolved: dict[str, int] = {}
    for user in users:
        # Most recent club result first — the latest non-zero nationality wins.
        cur.execute(
            'SELECT stages_json FROM club_results WHERE username = %s '
            'ORDER BY id DESC', (user,))
        nat = 0
        for (stages_json,) in cur.fetchall():
            if not stages_json:
                continue
            try:
                entries = json.loads(stages_json)
            except (ValueError, TypeError):
                continue
            for e in entries or []:
                n = int((e or {}).get('nationality_id') or 0)
                if n > 0:
                    nat = n
                    break
            if nat:
                break
        if nat:
            resolved[user] = nat

    print(f'{len(resolved)} user(s) resolvable from club stage entries:')
    for user in sorted(resolved):
        cur.execute('SELECT COUNT(*) FROM best_times '
                    'WHERE username = %s AND nationality_id = 0', (user,))
        n_rows = cur.fetchone()[0]
        print(f'  {user}: nat={resolved[user]} rows={n_rows}')

    if not apply:
        print('dry run — nothing written (pass `apply` to write)')
        conn.close()
        return 0

    total = 0
    for user, nat in resolved.items():
        cur.execute('UPDATE best_times SET nationality_id = %s '
                    'WHERE username = %s AND nationality_id = 0', (nat, user))
        total += cur.rowcount
    conn.commit()
    print(f'updated {total} row(s)')

    cur.execute('SELECT COUNT(*) FROM best_times WHERE nationality_id = 0')
    print(f'remaining zero rows: {cur.fetchone()[0]}')
    conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
