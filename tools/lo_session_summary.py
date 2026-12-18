#!/usr/bin/env python3
"""Summarize a downloaded DR3_LO_DEBUG JSONL capture for one player.

The live dumper (DR3_LO_DEBUG=1, web/app/lo_api.py::_lo_debug_dump) appends one
JSON line per /lo/ call; PostTime lines carry the full ghost blob as base64 and
can exceed 65 KB, so plain grep/read tools choke on them. This tool prints a
compact per-call digest (ts, method, route, physics, status + truncated req/resp)
for one username, newest session first.

Usage:
    python tools/lo_session_summary.py <capture.jsonl> [USERNAME] [MAX_CHARS=400]

Without USERNAME every user is listed with a call count instead.
"""
import json
import sys
from collections import Counter


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    path = sys.argv[1]
    user = sys.argv[2] if len(sys.argv) > 2 else None
    max_chars = int(sys.argv[3]) if len(sys.argv) > 3 else 400

    counts: Counter = Counter()
    rows = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception as exc:
                print(f"line {i}: PARSE_FAIL {exc}")
                continue
            counts[rec.get("user")] += 1
            if user is None or rec.get("user") == user:
                rows.append((i, rec))

    if user is None:
        for u, n in counts.most_common():
            print(f"{u}: {n} calls")
        return 0

    if not rows:
        print(f"no lines for user {user!r}; users present: {sorted(counts)}")
        return 1

    for i, rec in rows:
        req = rec.get("req")
        resp = rec.get("resp")
        rq = json.dumps(req)[:max_chars] if req is not None else "-"
        rs = json.dumps(resp)[:max_chars] if resp is not None else "-"
        print(f"line {i} {rec.get('ts')} {rec.get('method')} "
              f"route={rec.get('route')} phys={rec.get('physics')} "
              f"status={rec.get('status')}")
        print(f"   REQ:  {rq}")
        print(f"   RESP: {rs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
