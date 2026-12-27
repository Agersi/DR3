#!/bin/bash
# Run tools/inspect_lo_debug.py on the VPS. Upload it first (it is not
# part of the web tarball):
#   python tools/vps.py --upload tools/inspect_lo_debug.py /tmp/inspect_lo_debug.py
# Usage: python tools/vps.py --run-script tools/inspect_lo_debug_run.sh [USER] [TS_FROM] [TS_TO] [--full]
set -u
if [ ! -f /tmp/inspect_lo_debug.py ]; then
  echo "/tmp/inspect_lo_debug.py missing - upload it first"
  exit 1
fi
exec /usr/bin/python3 /tmp/inspect_lo_debug.py "$@"
