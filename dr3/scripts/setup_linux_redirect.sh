#!/bin/sh
# DR3: point DiRT Rally 2.0's online domains at the local server.
# Usage: sh setup_linux_redirect.sh [server-ip]   (asks for sudo if needed)
set -eu

SERVER_IP="${1:-127.0.0.1}"
HOSTS="/etc/hosts"
BEGIN_MARKER="# BEGIN DR3"
END_MARKER="# END DR3"
LEGACY_BEGIN_MARKER="# BEGIN DR2 COMMUNITY SERVER"
LEGACY_END_MARKER="# END DR2 COMMUNITY SERVER"

if [ "$(id -u)" != "0" ]; then
    echo "Requesting root access to update hosts entries..."
    exec sudo sh "$0" "$SERVER_IP"
fi

DOMAINS="prod.egonet.codemasters.com qa.egonet.codemasters.com terms.codemasters.com aurora.codemasters.local"

# Strip our current block plus the legacy pre-rename block, so an upgrade
# never leaves a duplicate redirect behind.
strip_dr3_blocks() {
    awk '
        $0 == "# BEGIN DR3" || $0 == "# BEGIN DR2 COMMUNITY SERVER" { skip = 1; next }
        skip && ($0 == "# END DR3" || $0 == "# END DR2 COMMUNITY SERVER") { skip = 0; next }
        skip { next }
        { print }
    ' "$HOSTS"
}

tmp="$(mktemp)"
{
    strip_dr3_blocks
    printf '\n%s\n' "$BEGIN_MARKER"
    for d in $DOMAINS; do
        printf '%s\t%s\n' "$SERVER_IP" "$d"
    done
    printf '%s\n' "$END_MARKER"
} > "$tmp"
mv "$tmp" "$HOSTS"

echo "Updated hosts file: $HOSTS"
echo "Redirected domains to $SERVER_IP"

# Port 443 is privileged on Linux: grant the DR3 binary cap_net_bind_service
# so it can bind without running as root. The binary sits next to this
# script's parent folder (scripts/ inside the extracted DR3-linux-<arch>
# folder); skip quietly when not found. Only cap_net_bind_service is granted —
# no CAP_SYS_PTRACE (the onedir build needs no process-inspection capability).
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DR3_BIN="$(dirname "$SCRIPT_DIR")/DR3-linux-x86_64"
if [ -f "$DR3_BIN" ]; then
    if command -v setcap >/dev/null 2>&1; then
        setcap cap_net_bind_service=+ep "$DR3_BIN" && \
            echo "Granted port-443 permission (cap_net_bind_service) to $DR3_BIN"
    else
        echo "WARNING: 'setcap' not found - install libcap2-bin (Debian/Ubuntu)"
        echo "or libcap (Fedora), then run:"
        echo "    sudo setcap cap_net_bind_service=+ep $DR3_BIN"
    fi
fi

echo ""
echo "Important:"
echo "The game uses HTTPS for these backends, so hosts redirection alone is not"
echo "enough - the local certificate must be trusted by the game as well."
echo "Start DR3 and press START (it trusts the certificate into the Proton"
echo "prefix automatically), or run: sh scripts/install_dev_cert_linux.sh"
