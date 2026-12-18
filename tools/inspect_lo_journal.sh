#!/bin/bash
# dr3-web service journal for an LO session window (needs root): dispatcher
# [STAGE]/[SPLITS]/[LB]/[LO] lines, stage-detail loopback POSTs, errors.
# Usage: inspect_lo_journal.sh <SINCE> <UNTIL>   (single shell-safe words, 'YYYY-MM-DDTHH:MM:SS')
echo "## server date ##"
date -u
journalctl -u dr3-web.service --since "$1" --until "$2" --no-pager 2>&1 \
 | grep -E '\[STAGE\]|\[SPLITS\]|\[LB\]|\[LO\]|stage-detail|PostTime|DataMining|Traceback|ERROR|WARNING|physics|/api/game/' \
 | tail -n 300
