#!/usr/bin/env python3
"""Summarize a --full dump from tools/inspect_lo_debug.py into one compact line per event.

Usage: python tools\\summarize_lo_debug.py <dump.txt> [max_value_len]

The dump file is captured stdout of:
    vps.py "python3 /tmp/inspect_lo_debug.py [USER] TS_FROM TS_TO --full"
i.e. one JSON object per line, plus a leading command echo and trailing stderr
notes (both skipped). DataMining.DataEvent payloads are expanded from their
Statistics.Data keys/values lists so stage/event indices and journey ids are
visible without scrolling raw JSON.
"""
import json
import sys


def short(v, n):
    s = str(v)
    return s if len(s) <= n else s[:n] + '…'


def main():
    path = sys.argv[1]
    maxlen = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    for line in open(path, encoding='utf-8', errors='replace'):
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        req = ev.get('req') or {}
        parts = [f"{ev.get('ts')} {ev.get('user')} phys={ev.get('physics')} "
                 f"route={ev.get('route')} {ev.get('method')} st={ev.get('status')}"]
        # top-level scalars of the request (EgoNet method args)
        for k, v in req.items():
            if not isinstance(v, (dict, list)):
                parts.append(f"{k}={short(v, maxlen)}")
        # DataMining.DataEvent: Statistics.Data values/keys
        stats = req.get('Statistics') or {}
        data = stats.get('Data') or {}
        if isinstance(data, dict) and 'values' in data:
            keys = data.get('keys') or []
            vals = data.get('values') or []
            pairs = []
            for k, v in zip(keys, vals):
                if str(k).startswith('journey_'):
                    pairs.append(f"{k}={short(v, 8)}")
                else:
                    pairs.append(f"{k}={short(v, maxlen)}")
            parts.append('DATA{' + ', '.join(pairs) + '}')
        resp = ev.get('resp')
        if isinstance(resp, dict):
            n_entries = len(resp.get('Entries') or [])
            parts.append(f"resp{{TotalEntries={resp.get('TotalEntries')}, entries={n_entries}}}")
        print(' '.join(parts))


if __name__ == '__main__':
    main()
