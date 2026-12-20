#!/usr/bin/env python3
"""Verify stored ghost blobs decode with the reference GHST decoder.

Usage: ghost_decode_check.py <input> [input ...]

Each input is one of:
  - a capture JSON (dispatcher capture of TimeTrial.PostTime / GhostCar.Download):
    the blob is read from decoded_body.GhostData.blob_base64 and the decoded
    metadata is cross-checked against the capture's own fields (TrackModelId,
    VehicleId, LiveryId, StageTime);
  - a raw GhostData blob file (u64 size + zlib), a GHST file, or base64 text;
  - an inspect_ghost_blobs.sh VPS dump (stats + ===DUMP=== JSON) — each DB row's
    blob is checked against its stored track/vehicle/livery/stage_time_ms.

Checks per blob: wrapper size field, GHST magic/version, header track counts
vs decoded sample counts, and (for captures) metadata vs ground truth.
Prints one summary block per input; exits 1 if any check fails.
"""
import base64
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ghost_decode as gd


def load_blob(path):
    data = open(path, "rb").read()
    text = data.strip()
    b64 = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n"
    if text and all(c in b64 for c in text):
        return base64.b64decode(text)
    return data


def check_blob(blob, label, truth=None):
    fails = []
    try:
        ghst = blob if blob[:4] == b"GHST" else gd.unwrap(blob)
    except Exception as e:
        print(f"[FAIL] {label}: cannot unwrap ({e})")
        return False
    if ghst[:4] != b"GHST":
        print(f"[FAIL] {label}: missing GHST magic after unwrap")
        return False
    try:
        g = gd.parse(ghst)
    except Exception as e:
        print(f"[FAIL] {label}: parse error ({e})")
        return False
    m = g["meta"]
    for i in sorted(g["tracks"]):
        name = gd.TRACK_NAMES[i] if i < 7 else f"track{i}"
        declared = g["tracks"][i]["count"]
        got = len(g["samples"].get(name, []))
        if declared != got:
            fails.append(f"track {name}: header count {declared} != decoded {got}")
    pos = g["samples"].get("position", [])
    if not pos:
        fails.append("no position samples")
    else:
        # The first position frame is recorded slightly after the start line
        # (and jump-start penalties start the clock ~5-10 s in), so allow a
        # tiny non-zero progress instead of exactly 0.0.
        if pos[0]["progress"] > 0.001:
            fails.append(f"first progress {pos[0]['progress']:.5f} (> 0.001)")
        # The final position frame lands either just before the finish line
        # (progress ~0.99-1.0) or one sample just after it, where the u16
        # progress has wrapped past 1.0 (~0.0+eps). Both are complete runs;
        # a mid-range value means the run was cut short.
        last = pos[-1]["progress"]
        if not (last >= 0.95 or last <= 0.05):
            fails.append(f"last progress {last:.5f} (mid-range, run may be truncated)")
    total = m.get("total_time_ms")
    sectors = m.get("sector_times_ms") or []
    # Each sector is a u32 ms; with up to 10 sectors the rounding can drift a
    # few ms (a real rev run showed 6 ms).
    if total is not None and sectors and abs(sum(sectors) - total) > 10:
        fails.append(f"sector sum {sum(sectors)} != total {total} (diff > 10 ms)")
    print(f"[{'FAIL' if fails else 'PASS'}] {label}")
    print(f"   version={g['version']} chunks={g['chunks']} blob={len(blob)}B ghst={len(ghst)}B")
    print(f"   route={m.get('route_id')} class={m.get('class_id')} vehicle={m.get('vehicle_id')} "
          f"livery={m.get('livery_id_text')!r} penalty={m.get('penalty_ms')}ms")
    print(f"   total={total}ms sectors={sectors}")
    for name in ("position", "rotation", "inputs", "tyres"):
        lst = g["samples"].get(name, [])
        if lst:
            print(f"   {name}: {len(lst)} samples t {lst[0]['t_ms']}..{lst[-1]['t_ms']}ms")
    if truth:
        checks = [
            ("route_id", "TrackModelId"),
            ("vehicle_id", "VehicleId"),
            ("livery_id_text", "LiveryId"),
        ]
        for meta_key, cap_key in checks:
            want, got = truth.get(cap_key), m.get(meta_key)
            if want is None:
                continue
            ok = str(want) == str(got)
            print(f"   vs capture {cap_key}: {'OK' if ok else f'MISMATCH (blob={got!r} capture={want!r})'}")
            if not ok:
                fails.append(f"{meta_key} != capture {cap_key}")
        st = truth.get("StageTime")
        if isinstance(st, (int, float)) and total is not None:
            diff = abs(total - round(st * 1000))
            ok = diff <= 10
            print(f"   vs capture StageTime: {'OK' if ok else 'MISMATCH'} "
                  f"(blob={total}ms capture={st:.3f}s diff={diff}ms)")
            if not ok:
                fails.append(f"total_time_ms {total} vs StageTime {st}")
    for f in fails:
        print(f"   !! {f}")
    return not fails


def load_dump(path):
    """inspect_ghost_blobs.sh output: stats lines, then ===DUMP=== + a JSON array
    of {id, username, track, vehicle_id, livery_id, stage_time_ms, physics, ghost_b64}."""
    raw = open(path, "r", encoding="utf-8-sig").read()
    i = raw.index("===DUMP===")
    for line in raw[:i].strip().splitlines():
        print(line)
    return json.loads(raw[i + len("===DUMP==="):])


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    all_ok = True
    for path in args:
        with open(path, "rb") as fh:
            head = fh.read()
        if b"===DUMP===" in head:
            rows = load_dump(path)
            print()
            for r in rows:
                truth = {"TrackModelId": r.get("track"), "VehicleId": r.get("vehicle_id"),
                         "LiveryId": r.get("livery_id"),
                         "StageTime": (r.get("stage_time_ms") or 0) / 1000.0}
                label = f"bt={r['id']} {r['username']} (db row, phys={r.get('physics')})"
                if not check_blob(base64.b64decode(r["ghost_b64"]), label, truth):
                    all_ok = False
                print()
            continue
        truth = None
        if path.lower().endswith(".json"):
            cap = json.load(open(path, "r", encoding="utf-8"))
            db = cap.get("decoded_body") or {}
            ghost = db.get("GhostData") or {}
            b64 = ghost.get("blob_base64")
            if not b64:
                print(f"[FAIL] {os.path.basename(path)}: no decoded_body.GhostData.blob_base64")
                all_ok = False
                continue
            blob = base64.b64decode(b64)
            truth = db
            declared = ghost.get("size")
            if declared is not None and int(declared) != len(blob):
                print(f"[FAIL] {os.path.basename(path)}: GhostData.size {declared} != blob {len(blob)}B")
                all_ok = False
                continue
        else:
            blob = load_blob(path)
        if not check_blob(blob, os.path.basename(path), truth):
            all_ok = False
        print()
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
