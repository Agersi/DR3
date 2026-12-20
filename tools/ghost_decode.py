#!/usr/bin/env python3
"""Reference decoder for DiRT Rally 2.0 ghost data (the GhostData blob of
TimeTrial.PostTime / GhostCar.Download, and the ghost files of the game save).

Format read from dirtrally2.exe (Steam build): GHST reader 0x1409D10B0,
metadata reader 0x1409D1840, recorder 0x1409D59D0. Checked on 69 real ghosts.
Filipe411 & Claude, 2026-12-20.

Usage:  python ghost_decode.py <blob file | base64 text file> [out.json]
Prints a summary; writes the full decoded ghost as JSON when out.json is given.
"""
import base64, json, struct, sys, zlib

# Track index = bit index in the record mask.
TRACK_NAMES = ('position', 'rotation', 'inputs', 'track3', 'tyres', 'state', 'damage')


def unwrap(blob: bytes) -> bytes:
    """GhostData blob = u64 LE plain size + zlib stream. Returns the GHST bytes."""
    size = struct.unpack_from('<Q', blob, 0)[0]
    ghst = zlib.decompress(blob[8:])
    if len(ghst) != size:
        raise ValueError('size field %d != inflated %d' % (size, len(ghst)))
    return ghst


def _varint(b, p):
    v = shift = 0
    while True:
        c = b[p]
        p += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return v, p


def _gear(byte):
    g = byte & 0x7F            # 7-bit signed in the game (clamped to -63..63)
    return g - 0x80 if g & 0x40 else g


def decode_record(track, raw):
    """Decode one sample of a known track from its raw bytes."""
    if track == 0:   # position + stage progress, 14 bytes
        x, y, z, prog = struct.unpack('<fffH', raw)
        return {'x': x, 'y': y, 'z': z, 'progress': prog / 65535.0}
    if track == 1:   # orientation quaternion, 4 x int8 / 127, order x y z w
        qx, qy, qz, qw = (c / 127.0 for c in struct.unpack('<4b', raw))
        n = (qx * qx + qy * qy + qz * qz + qw * qw) ** 0.5 or 1.0
        return {'qx': qx / n, 'qy': qy / n, 'qz': qz / n, 'qw': qw / n}
    if track == 2:   # driver inputs, 4 bytes
        thr, brk, steer, gb = struct.unpack('<BBbB', raw)
        return {'throttle': thr / 255.0, 'brake': brk / 255.0,
                'steer_rad': steer / 127.0, 'gear': _gear(gb),
                'handbrake': gb >> 7}
    if track == 3:   # one float per second (drivetrain value, meaning unconfirmed)
        return {'value': struct.unpack('<f', raw)[0]}
    if track == 4:   # two values per wheel; wheel order RL, RR, FL, FR
        return {'a': [raw[2 * w] / 127.0 for w in range(4)],
                'b': [raw[2 * w + 1] / 127.0 for w in range(4)]}
    if track == 5:   # u32 game state value, stored when it changes
        return {'value': struct.unpack('<I', raw)[0]}
    if track == 6:   # visible damage, 20 bytes
        return {'levels': [c / 255.0 for c in raw[:16]], 'flags': list(raw[16:20])}
    return {'raw': raw.hex()}


META_NAMES = {0x00: 'livery_id_text', 0x03: 'sector_times_ms', 0x04: 'total_time_ms',
              0x05: 'route_id', 0x0A: 'class_id', 0x0F: 'vehicle_id', 0x10: 'penalty_ms'}


def decode_meta(tag, v):
    if tag == 0x00:
        return v.decode('ascii', 'replace')
    if tag == 0x03:
        return list(struct.unpack('<%dI' % (len(v) // 4), v))
    if tag in (0x01, 0x08, 0x09) and len(v) == 4:
        return struct.unpack('<f', v)[0]
    if len(v) == 4:
        return struct.unpack('<I', v)[0]
    if len(v) == 8:
        return struct.unpack('<Q', v)[0]
    return v.hex()


def parse(ghst: bytes) -> dict:
    if ghst[:4] != b'GHST':
        raise ValueError('missing GHST magic')
    end = 8 + struct.unpack_from('<I', ghst, 4)[0]
    version = ghst[8]
    if version > 7:
        raise ValueError('version %d (the game reads up to 7)' % version)
    track_mask, p = _varint(ghst, 9)
    tracks = {}
    for i in range(32):
        if track_mask >> i & 1:
            count, esize = struct.unpack_from('<IB', ghst, p)
            p += 5
            tracks[i] = {'count': count, 'entry_size': esize}
    meta_size = struct.unpack_from('<H', ghst, p)[0]
    p += 2
    meta_end = p + meta_size
    meta = {}
    while p < meta_end:
        tag, ln = ghst[p], ghst[p + 1]
        p += 2
        val = decode_meta(tag, ghst[p:p + ln])
        meta[META_NAMES.get(tag, 'tag_%02x' % tag)] = val
        p += ln
    samples = {TRACK_NAMES[i] if i < 7 else 'track%d' % i: [] for i in tracks}
    chunks = 0
    while p < end:
        chunk_len = struct.unpack_from('<I', ghst, p)[0]
        p += 4
        chunk_end = p + chunk_len
        t = struct.unpack_from('<I', ghst, p)[0]       # chunk base time, ms
        p += 4
        chunks += 1
        while p < chunk_end:
            t += ghst[p]                                # time step, ms
            p += 1
            mask, p = _varint(ghst, p)
            for i in range(7):                          # the game reads bits 0..6 only
                if not mask >> i & 1:
                    continue
                size = tracks[i]['entry_size']
                rec = decode_record(i, ghst[p:p + size])
                rec['t_ms'] = t
                samples[TRACK_NAMES[i]].append(rec)
                p += size
    return {'version': version, 'tracks': tracks, 'meta': meta, 'chunks': chunks,
            'samples': samples}


def load_blob(path):
    """Reads a raw blob, a GHST file, or the same blob as base64 text."""
    data = open(path, 'rb').read()
    text = data.strip()
    b64 = b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n'
    if text and all(c in b64 for c in text):
        return base64.b64decode(text)
    return data


if __name__ == '__main__':
    blob = load_blob(sys.argv[1])
    g = parse(blob if blob[:4] == b'GHST' else unwrap(blob))
    m = g['meta']
    print('version', g['version'], '| chunks', g['chunks'])
    for k, v in m.items():
        print('  %-16s %s' % (k, v))
    for name, lst in g['samples'].items():
        print('  %-9s %5d samples, t %s..%s ms' % (name, len(lst), lst[0]['t_ms'] if lst else '-', lst[-1]['t_ms'] if lst else '-'))
    if len(sys.argv) > 2:
        with open(sys.argv[2], 'w') as f:
            json.dump(g, f, separators=(',', ':'))
