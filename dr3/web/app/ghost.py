"""Web-side ghost blob decoder (meta TLV only — no sample stream).

Ported from tools/ghost_decode.py for use at ingest time in game_api.py.
Stdlib only; must NOT import app.config (import-time env gotcha).
"""
import base64
import struct
import zlib
from typing import Dict, Optional


def decode_meta(ghost_b64: str) -> Optional[Dict]:
    """Decode the metadata TLV from a base64-encoded GhostData blob.

    Returns a dict with keys:
        sector_times_ms  – list[int] (per-sector times in ms, incl. penalty)
        total_time_ms    – int (total T including penalty)
        penalty_ms       – int (penalty portion)
        route_id         – int | None
        vehicle_id       – int | None
        class_id         – int | None
        livery_id_text   – str | None

    Returns None on any decode error (malformed b64, bad magic, version > 7,
    truncated TLV, etc.). Non-fatal by design (G10).
    """
    try:
        raw = base64.b64decode(ghost_b64, validate=True)
    except Exception:
        return None

    # Unwrap: u64 LE plain size + zlib stream
    if len(raw) < 8:
        return None
    try:
        size = struct.unpack_from('<Q', raw, 0)[0]
        ghst = zlib.decompress(raw[8:])
    except Exception:
        return None
    if len(ghst) != size:
        return None

    # GHST header
    if len(ghst) < 9 or ghst[:4] != b'GHST':
        return None
    try:
        meta_offset = _find_meta_offset(ghst)
        if meta_offset is None:
            return None
        meta = _parse_meta_tlv(ghst, meta_offset)
    except Exception:
        return None

    result: Dict = {
        'sector_times_ms': meta.get('sector_times_ms'),
        'total_time_ms': meta.get('total_time_ms'),
        'penalty_ms': meta.get('penalty_ms', 0),
        'route_id': meta.get('route_id'),
        'vehicle_id': meta.get('vehicle_id'),
        'class_id': meta.get('class_id'),
        'livery_id_text': meta.get('livery_id_text'),
    }
    # Require at least sector times to be useful
    if not result['sector_times_ms']:
        return None
    return result


def _find_meta_offset(ghst: bytes) -> Optional[int]:
    """Walk the GHST header to find where the meta TLV section starts."""
    version = ghst[8]
    if version > 7:
        return None
    p = 9
    # track_mask varint
    track_mask, p = _varint(ghst, p)
    # per-track entries (u32 count + u8 entry_size) for each set bit
    for i in range(32):
        if track_mask >> i & 1:
            if p + 5 > len(ghst):
                return None
            p += 5  # count(4) + entry_size(1)
    # meta_size (u16)
    if p + 2 > len(ghst):
        return None
    meta_size = struct.unpack_from('<H', ghst, p)[0]
    p += 2
    if p + meta_size > len(ghst):
        return None
    return p


def _parse_meta_tlv(ghst: bytes, start: int) -> Dict:
    """Parse the meta TLV section starting at `start`."""
    meta_size = struct.unpack_from('<H', ghst, start - 2)[0]
    end = start + meta_size
    meta: Dict = {}
    p = start
    while p < end:
        if p + 2 > len(ghst):
            break
        tag = ghst[p]
        ln = ghst[p + 1]
        p += 2
        val_bytes = ghst[p:p + ln]
        if len(val_bytes) < ln:
            break
        p += ln
        meta[_decode_tag(tag, val_bytes)] = _decode_value(tag, val_bytes)
    return meta


def _decode_tag(tag: int, val: bytes) -> str:
    names = {
        0x00: 'livery_id_text',
        0x03: 'sector_times_ms',
        0x04: 'total_time_ms',
        0x05: 'route_id',
        0x0A: 'class_id',
        0x0F: 'vehicle_id',
        0x10: 'penalty_ms',
    }
    return names.get(tag, 'tag_%02x' % tag)


def _decode_value(tag: int, val: bytes):
    if tag == 0x00:
        return val.decode('ascii', 'replace')
    if tag == 0x03:
        n = len(val) // 4
        return list(struct.unpack('<%dI' % n, val[:n * 4]))
    if len(val) == 4:
        return struct.unpack('<I', val)[0]
    if len(val) == 8:
        return struct.unpack('<Q', val)[0]
    return val.hex()


def _varint(b: bytes, p: int):
    v = shift = 0
    while True:
        c = b[p]
        p += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return v, p
