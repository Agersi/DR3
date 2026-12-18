#!/bin/bash
# Compact per-line summary of the env-gated /lo/ body dump (user/method/status only, no bodies)
/opt/dr3/.venv/bin/python - <<'PYEOF'
import json
for r in map(json.loads, open('/opt/dr3/web/lo_debug.jsonl', encoding='utf-8')):
    print(r.get('ts'), '|', r.get('user'), '|', r.get('physics'), '/', r.get('route'),
          '|', r.get('method'), '|', r.get('status'), '|', r.get('note', ''))
PYEOF
