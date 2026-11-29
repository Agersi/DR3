#!/bin/sh
# DR3: remove the local-server hosts redirects (undo setup_linux_redirect.sh).
# Usage: sh remove_linux_redirect.sh   (asks for sudo if needed)
set -eu

HOSTS="/etc/hosts"

if [ "$(id -u)" != "0" ]; then
    echo "Requesting root access to remove hosts entries..."
    exec sudo sh "$0"
fi

if [ ! -f "$HOSTS" ]; then
    echo "Hosts file not found."
    exit 0
fi

# Remove our current block plus the legacy pre-rename block.
tmp="$(mktemp)"
awk '
    $0 == "# BEGIN DR3" || $0 == "# BEGIN DR2 COMMUNITY SERVER" { skip = 1; next }
    skip && ($0 == "# END DR3" || $0 == "# END DR2 COMMUNITY SERVER") { skip = 0; next }
    skip { next }
    { print }
' "$HOSTS" > "$tmp"
mv "$tmp" "$HOSTS"

echo "Removed DR3 hosts entries."
