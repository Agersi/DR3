#!/bin/bash
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'EOF'
import re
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
cur.execute('SHOW COLUMNS FROM best_times LIKE "physics"')
c = cur.fetchall()
print('physics column:', (c[0][1], c[0][3], 'default=' + str(c[0][5])) if c else 'MISSING')
cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.STATISTICS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='best_times' "
            "AND INDEX_NAME='uq_best_times_key' ORDER BY SEQ_IN_INDEX", (dbname,))
print('uq_best_times_key:', [r[0] for r in cur.fetchall()])
cur.execute('SELECT physics, COUNT(*) FROM best_times GROUP BY physics')
print('rows per physics:', cur.fetchall())
conn.close()
EOF
