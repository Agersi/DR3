#!/usr/bin/env python3
"""Inspect /opt/dr3/web/lo_debug.jsonl (DR3_LO_DEBUG body capture) on the VPS.

Usage: inspect_lo_debug.py [USER] [TS_FROM] [TS_TO] [--full]

Filters JSON lines by user and/or timestamp window (ISO, compared as strings)
and prints one summary line per /lo/ call: ts, user, physics, route, method,
status + a few key request fields. --full dumps the whole req/resp objects
(long values truncated). Secrets are never present in the capture (the session
token header is excluded by the dumper), but GhostData and other long blobs
are still truncated for readability.
"""
import json
import sys

PATH = "/opt/dr3/web/lo_debug.jsonl"
KEY_FIELDS = ("StageTime", "TrackModelId", "VehicleId", "VehicleClassId",
              "ConditionsId", "Category", "EventIndex", "StageIndex",
              "FlatStageIndex", "ChallengeId", "ChallengeType", "EventId",
              "Laps", "Limit", "LeaderboardId")


def trunc(v, n=80):
    s = str(v)
    return s if len(s) <= n else s[:n] + f"...<{len(s)}b>"


def main():
    args = [a for a in sys.argv[1:] if a != "--full"]
    full = "--full" in sys.argv[1:]
    user = ts_from = ts_to = None
    stamps = [a for a in args if a.startswith("20")]
    names = [a for a in args if not a.startswith("20")]
    if names:
        user = names[0].lower()
    if len(stamps) >= 1:
        ts_from = stamps[0]
    if len(stamps) >= 2:
        ts_to = stamps[1]

    n = 0
    with open(PATH, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = rec.get("ts", "")
            u = (rec.get("user") or "").lower()
            if user and u != user:
                continue
            if ts_from and ts < ts_from:
                continue
            if ts_to and ts >= ts_to:
                continue
            n += 1
            req = rec.get("req") or {}
            if full:
                print(json.dumps(rec, default=str)[:4000])
                continue
            bits = []
            for k in KEY_FIELDS:
                if k in req:
                    bits.append(f"{k}={trunc(req[k], 40)}")
            splits = req.get("Splits")
            if isinstance(splits, list):
                bits.append(f"Splits=[{len(splits)} segs]")
            elif splits is not None:
                bits.append(f"Splits={trunc(splits)}")
            if "PenaltiesMs" in req:
                bits.append(f"PenaltiesMs={req['PenaltiesMs']}")
            print(f"{ts} {rec.get('user')} phys={rec.get('physics')} "
                  f"route={rec.get('route')} {rec.get('method')} "
                  f"st={rec.get('status')} {' '.join(bits)}")
    print(f"-- {n} lines matched", file=sys.stderr)


if __name__ == "__main__":
    main()
