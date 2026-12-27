r"""LO release versioning — format, ordering and upload auto-fill.

Implements the contract from Filipe's 2026-12-26 spec (section 5) for the
versioned download area:

    ^(\d{1,2})\.(\d{2})(?:\.(\d{1,2}))?([a-z])?$

First number (up to 36), a dot, exactly two digits, an optional third number
and an optional lowercase letter. ``0.95`` == ``0.95.0``; order is the first
number, then the two digits, then the third (missing = 0), then the letter
(none < a < b ...). The sort key below is the same integer the mod DLL
compares with in-game, so "latest" computed here and the mod's own check can
never disagree.
"""

import json
import os
import re
import zipfile

# ^(\d{1,2})\.(\d{2})(?:\.(\d{1,2}))?([a-z])?$
LO_VERSION_RE = re.compile(r'^(\d{1,2})\.(\d{2})(?:\.(\d{1,2}))?([a-z])?$')

# Spec: "The first number goes up to 36." The regex alone would accept up to
# 99 — anything higher the mod's own format check would refuse at game start,
# so enforce the cap here too.
LO_VERSION_FIRST_MAX = 36

# Spec section 2.2 step 2 — the version at the end of the file name, e.g.
# "DR2 Legacy Overhaul BETA v0.96.zip" -> 0.96.
LO_FILENAME_VERSION_RE = re.compile(r'v(\d{1,2}\.\d{2}(?:\.\d{1,2})?[a-z]?)\.(zip|exe)$')

# Spec section 2.2 step 1 — the package's own version file (v0.96+ packages).
LO_VERSION_JSON_NAME = 'legacy_overhaul_version.json'


def normalize_lo_version(raw):
    """Trim, drop a leading v/V and validate against the spec format.

    Returns the canonical number without the ``v`` ('0.96') or None when the
    value is not a valid LO version (wrong shape, first number above 36)."""
    if raw is None:
        return None
    s = str(raw).strip()
    if s[:1] in ('v', 'V'):
        s = s[1:]
    m = LO_VERSION_RE.match(s)
    if m is None or int(m.group(1)) > LO_VERSION_FIRST_MAX:
        return None
    return s


def lo_version_sort_key(version):
    """The spec's integer sort key — the same one the mod DLL uses.

    ((first * 100 + two_digits) * 100 + third) * 27 + letter, with letter
    a = 1 .. z = 26 and none = 0. '0.96' -> 259200, '1.00' -> 270000."""
    m = LO_VERSION_RE.match(version)
    if m is None:
        raise ValueError(f'not a valid LO version: {version!r}')
    first, two = int(m.group(1)), int(m.group(2))
    third = int(m.group(3) or 0)
    letter = ord(m.group(4)) - 96 if m.group(4) else 0
    return ((first * 100 + two) * 100 + third) * 27 + letter


def suggest_lo_version(zip_path, filename):
    """Spec section 2.2 auto-fill order for the upload form's Version field:

    1. ``legacy_overhaul_version.json`` inside the zip (found by name in any
       folder) — read its "version" value (and its "label" while we are at
       it); a file that is missing or carries no usable version falls through;
    2. the version at the end of the file name;
    3. nothing — the field stays empty for manual entry.

    Returns ``(version_or_None, label_or_None)``."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if info.filename.rsplit('/', 1)[-1] != LO_VERSION_JSON_NAME:
                    continue
                data = json.loads(zf.read(info).decode('utf-8', 'replace'))
                version = normalize_lo_version(data.get('version'))
                if version is not None:
                    label = str(data.get('label') or '').strip()[:120]
                    return version, (label or None)
    except Exception:
        pass   # unreadable archive — fall through to the file name
    m = LO_FILENAME_VERSION_RE.search(os.path.basename(filename))
    if m is not None:
        return normalize_lo_version(m.group(1)), None
    return None, None
