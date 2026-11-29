#!/usr/bin/env bash
# Install the DR3 VPS SSH public key for the dedicated 'dr3' service user so
# deploys can log in as dr3 (key auth, no sudo). Additive + idempotent: only
# touches /home/dr3/.ssh. The embedded value is a PUBLIC key (not secret) —
# same convention as pc_setup_dr3backup.ps1.
# Run elevated: python tools/vps.py --sudo --run-script tools/install_dr3_ssh_key.sh
set -e

PUB='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOUQ19863sz4HVETGDyAxqUM0bmw7mKmefCm253nGjer dr3-vps@byagersi'

id dr3 >/dev/null 2>&1 || { echo "ERROR: user dr3 does not exist"; exit 1; }

mkdir -p /home/dr3/.ssh
chown dr3:dr3 /home/dr3/.ssh
chmod 700 /home/dr3/.ssh

touch /home/dr3/.ssh/authorized_keys
if grep -qxF "$PUB" /home/dr3/.ssh/authorized_keys; then
    echo "key already present (no change)"
else
    printf '%s\n' "$PUB" >> /home/dr3/.ssh/authorized_keys
    echo "key appended to /home/dr3/.ssh/authorized_keys"
fi
chown dr3:dr3 /home/dr3/.ssh/authorized_keys
chmod 600 /home/dr3/.ssh/authorized_keys

if grep -qxF "$PUB" /home/dr3/.ssh/authorized_keys; then
    echo "VERIFY: dr3-vps key present"
else
    echo "VERIFY: FAIL - key not found after install"
    exit 1
fi

echo "--- /home/dr3/.ssh ---"
ls -la /home/dr3/.ssh
echo "--- authorized_keys line count ---"
wc -l < /home/dr3/.ssh/authorized_keys
