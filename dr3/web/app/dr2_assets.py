"""Additive DR2 preview asset resolvers (Phase 3).

Maps game int ids (Vehicle / VehicleClass / Location) to staged LegacyOverhaul
artwork under ``static/dr2/`` via ``assets_manifest.json``. Purely additive —
the live resolvers (class_thumbs / locations / cars_data) are untouched. Every
helper returns '' when an id has no staged asset so templates can fall back to
the kit's default surface instead of 404ing.

The manifest is loaded once per process and cached. Like the other resolvers,
``url_for``/``current_app`` are imported lazily inside functions (request- or
app-scoped only).
"""
from __future__ import annotations

import json
from pathlib import Path

_MANIFEST: dict | None = None


def _manifest() -> dict:
    global _MANIFEST
    if _MANIFEST is None:
        from flask import current_app

        dr2 = Path(current_app.static_folder) / 'dr2'
        p = dr2 / 'assets_manifest.json'
        try:
            _MANIFEST = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            _MANIFEST = {'cars': {}, 'classes': {}, 'locations': {}}
        # Livery cards live in a separate local-only manifest (the PNGs are
        # gitignored); merge it over the tracked one when present.
        lp = dr2 / 'assets_liveries.json'
        try:
            _MANIFEST['liveries'] = json.loads(lp.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
    return _MANIFEST


def _static_url(relpath: str) -> str:
    from flask import url_for

    return url_for('static', filename='dr2/' + relpath) if relpath else ''


# --- cars (keyed by Vehicle id) -------------------------------------------

def dr2_car_url(vehicle_id) -> str:
    e = _manifest().get('cars', {}).get(str(vehicle_id))
    return _static_url(e['file']) if e else ''


def dr2_car_name(vehicle_id) -> str:
    e = _manifest().get('cars', {}).get(str(vehicle_id))
    return (e or {}).get('name', '')


def dr2_car_class_id(vehicle_id):
    """Vehicle id -> VehicleClass int, or None when unknown."""
    e = _manifest().get('cars', {}).get(str(vehicle_id))
    if not e:
        return None
    cid = str(e.get('class_id', ''))
    return int(cid) if cid.isdigit() else None


def dr2_liveries(vehicle_id) -> dict:
    """All staged livery cards for a vehicle: {'stock': [...], 'lo': [...]}.

    Each entry is {'id', 'name', 'url'} (url '' when the file is missing).
    Returns {} when the vehicle has no staged livery cards."""
    v = _manifest().get('liveries', {}).get(str(vehicle_id))
    if not v:
        return {}
    out = {}
    for key in ('stock', 'lo'):
        out[key] = [
            {'id': e.get('id', ''), 'name': e.get('name', ''),
             'url': _static_url(e['file']) if e.get('file') else ''}
            for e in (v.get(key) or [])
        ]
    return out


# --- classes (keyed by VehicleClass id) -----------------------------------

def dr2_class_label(class_id) -> str:
    e = _manifest().get('classes', {}).get(str(class_id))
    return (e or {}).get('name', '')


def dr2_class_icon(class_id, size: str = 'main') -> str:
    """Class icon URL; ``size`` is 'main' (176x112) or 'small' (80x48)."""
    e = _manifest().get('classes', {}).get(str(class_id))
    if not e:
        return ''
    key = 'small' if size == 'small' and 'small' in e else 'main'
    return _static_url(e[key])


# --- locations (keyed by Location id) -------------------------------------

def dr2_location_url(location_id) -> str:
    e = _manifest().get('locations', {}).get(str(location_id))
    return _static_url(e['file']) if e else ''


def dr2_location_name(location_id) -> str:
    e = _manifest().get('locations', {}).get(str(location_id))
    return (e or {}).get('name', '')


def dr2_location_url_by_name(name) -> str:
    """Location art URL from a display name (championship rounds carry names,
    not ids). Case-insensitive first match; '' when no staged art."""
    if not name:
        return ''
    want = str(name).strip().lower()
    for e in _manifest().get('locations', {}).values():
        if str(e.get('name', '')).strip().lower() == want and e.get('file'):
            return _static_url(e['file'])
    return ''


def dr2_all_cars() -> list[dict]:
    """Every staged car as {vehicle_id, name, class_id, class_label, img,
    class_icon}, ordered by class label then car name. Purely additive and
    safe on an empty manifest."""
    cars = []
    for vid, e in _manifest().get('cars', {}).items():
        cid = str(e.get('class_id', ''))
        cid_i = int(cid) if cid.isdigit() else None
        cars.append({
            'vehicle_id': vid,
            'name': e.get('name', ''),
            'class_id': cid_i,
            'class_label': dr2_class_label(cid_i),
            'img': _static_url(e['file']) if e.get('file') else '',
            'class_icon': dr2_class_icon(cid_i, 'small'),
        })
    cars.sort(key=lambda c: (c['class_label'] or '~', c['name']))
    return cars


def dr2_class_count() -> int:
    """Distinct VehicleClass ids referenced by staged cars."""
    return len({str(e.get('class_id'))
                for e in _manifest().get('cars', {}).values()
                if e.get('class_id') is not None})
