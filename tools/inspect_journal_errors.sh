#!/bin/bash
# Dump dr3-web gunicorn journal lines for a UTC time window (500 forensics).
# Usage: inspect_journal_errors.sh SINCE UNTIL [PATTERN]
#   SINCE/UNTIL like "2026-12-21_01:35:00" (underscore stands in for the space,
#   which the remote shell would split); PATTERN optional grep filter.
set -u
SINCE="${1:?since}"
UNTIL="${2:?until}"
PAT="${3:-}"
SINCE="${SINCE//_/ }"
UNTIL="${UNTIL//_/ }"
echo "== dr3-web journal $SINCE .. $UNTIL =="
J=$(journalctl -u dr3-web.service --since "$SINCE" --until "$UNTIL" --no-pager 2>&1)
if [ -z "$J" ]; then
  echo "(empty)"
else
  if [ -n "$PAT" ]; then
    printf '%s\n' "$J" | grep -nE "$PAT"
  else
    printf '%s\n' "$J"
  fi
fi
