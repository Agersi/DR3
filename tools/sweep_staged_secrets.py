"""Secret sweep: verify no live secret value from build/web.env appears in the
staged diff. Run from the repo root:  python tools\\sweep_staged_secrets.py
Exit 0 = clean, exit 1 = LEAK."""
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
env_file = root / 'build' / 'web.env'
raw = env_file.read_bytes().decode('utf-8', errors='replace').replace('\x00', '')

secrets = []
for line in raw.splitlines():
    if '=' not in line or line.startswith('#'):
        continue
    key, _, value = line.partition('=')
    key, value = key.strip(), value.strip()
    # Only the secret-bearing keys matter for a leak check.
    if key in {'SECRET_KEY', 'DATABASE_URL', 'CRON_API_KEY', 'EMAIL_HOST_PASSWORD'} and value:
        secrets.append((key, value))

diff = subprocess.run(['git', 'diff', '--cached'], cwd=root,
                      capture_output=True, text=True, check=True).stdout

leaks = [(k, v[:4] + '...') for k, v in secrets if v in diff]
for key, val in secrets:
    print(f'checked {key} (len {len(val)})')
if leaks:
    for key, head in leaks:
        print(f'LEAK: {key} value ({head}) found in staged diff')
    sys.exit(1)
print('CLEAN: no live secret values in staged diff')
