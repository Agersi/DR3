"""Stage LegacyOverhaul DR2 web assets from the four LO zips into static/dr2/.

The LO asset kit ships as four zips (car cards, class icons x2, location
images) under ``LOCAL ONLY/MOD/...`` — gitignored and not present on the VPS.
Each zip nests its files under a top-level folder; the index CSV's ``file``
column is relative to that folder. This tool reads each CSV, selects the
deterministic assets per game identifier (one card/icon/art each — except
liveries, which stages every card), copies/renames them under
``dr3/web/static/dr2/{cars,classes,locations,liveries}`` and writes a JSON
manifest recording the mapping. Re-runnable/idempotent (overwrites staged
files). A ``--only`` run merges into the existing manifest so the other
sections survive.

Selection rules (deterministic):
  cars      one default livery per vehicle  -> the card whose card_id ends "_00"
            (fallback: first row for that vehicle)
  classes   every class icon, main + small variants (``logo_<code>.png`` and
            ``logo_<code>_s.png``); the redundant ``_l`` (== main) and the
            704x448 masters are skipped
   locations one location-art per location_id -> kind "location art"
             (``s_<key>.png``), falling back to "location tile" (panel_)
    liveries  EVERY livery card, both sets -> ``liveries/<set>/<card_id>.png``
              (set: codemasters = stock, legacy_overhaul = LO); rows without a
              vehicle_id are unused leftovers per the CSV note column and are
              skipped; entries sorted by numeric livery_id. The mapping is
              written to a separate ``assets_liveries.json`` (gitignored —
              the PNGs are ~214 MB and stay out of the public repo); the web
              app merges it over ``assets_manifest.json`` when present.

Join keys are the same game int ids the site already uses (source of truth:
dr2server/game_data.py): Vehicle id, VehicleClass id, Location id. When
game_data is importable the tool cross-checks every staged id against it and
reports mismatches (informational — staging still proceeds).

The car-card category also accepts one or more EXTRA zips with the same
format (cards_index.csv + nested PNGs) via --extra-car-zip — e.g. a later
LO release that adds new vehicles without changing the existing cards. The
rows are merged, so a `--only cars` / `--only liveries` run rebuilds those
manifest sections from ALL zips at once (existing + extra).

Usage (from project root):
    python tools/stage_dr2_assets.py --dry-run           # report only
    python tools/stage_dr2_assets.py                      # stage + write manifest
    python tools/stage_dr2_assets.py --only cars          # one category
    python tools/stage_dr2_assets.py --src <dir>          # override zip dir
    python tools/stage_dr2_assets.py --only cars,liveries \\
        --extra-car-zip 'LOCAL ONLY/.../legacy_overhaul_car_cards_dirt4_v1.zip'
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_STATIC_DR2 = ROOT / 'dr3' / 'web' / 'static' / 'dr2'
DEFAULT_SRC = ROOT / 'LOCAL ONLY' / 'MOD' / 'dr2_ui_style_guide_2026-12-20'

CAR_ZIP = ('legacy_overhaul_car_cards_v1.zip', 'cards_index.csv')
CLASS_ZIPS = (
    ('legacy_overhaul_icons_v1.zip', 'icons_index.csv'),
    ('legacy_overhaul_icons_v2.zip', 'icons_index.csv'),
)
LOC_ZIP = ('legacy_overhaul_location_images_v1.zip', 'images_index.csv')

MANIFEST_NAME = 'assets_manifest.json'
LIVERIES_MANIFEST_NAME = 'assets_liveries.json'


class Zip:
    """A zip whose entries are addressed relative to a discovered top folder."""

    def __init__(self, path: Path, csv_suffix: str):
        self.path = path
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        match = [n for n in names if n.lower().endswith(csv_suffix)]
        if not match:
            raise FileNotFoundError(f'{csv_suffix} not found in {path.name}')
        self.csv_entry = match[0]
        self.topdir = self.csv_entry.split('/', 1)[0] + '/' if '/' in self.csv_entry else ''

    def read_csv(self) -> list[dict]:
        with zipfile.ZipFile(self.path) as zf:
            raw = zf.read(self.csv_entry)
        text = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        return list(csv.DictReader(io.StringIO(text)))

    def entry_for(self, file_col: str) -> str:
        """Resolve a CSV ``file`` column value to its full zip entry path."""
        return self.topdir + file_col.strip()

    def read_png(self, file_col: str) -> bytes:
        with zipfile.ZipFile(self.path) as zf:
            return zf.read(self.entry_for(file_col))

    def size_of(self, file_col: str) -> int:
        with zipfile.ZipFile(self.path) as zf:
            for i in zf.infolist():
                if i.filename == self.entry_for(file_col):
                    return i.file_size
        return 0


# ---------------------------------------------------------------------------
# Selection (each chosen item carries its source zip + file column)
# ---------------------------------------------------------------------------

def select_cars(rows: list[dict]) -> dict[str, dict]:
    """One default livery card per vehicle. Rows may come from several zips;
    each row carries its source zip in ``_src`` (set by main)."""
    by_vehicle: dict[str, list[dict]] = {}
    for r in rows:
        vid = (r.get('vehicle_id') or '').strip()
        if not vid:
            continue
        by_vehicle.setdefault(vid, []).append(r)

    out: dict[str, dict] = {}
    for vid, rs in by_vehicle.items():
        default = next((r for r in rs if (r.get('card_id') or '').strip().endswith('_00')), None)
        r = default or rs[0]
        out[vid] = {'row': r, 'src': r['_src'], 'dest': f"{(r.get('card_id') or '').strip()}.png"}
    return out


def select_classes(rows: list[dict], z: Zip) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        if (r.get('kind') or '').strip() != 'class':
            continue
        cid = (r.get('id') or '').strip()
        fname = (r.get('file') or '').strip()
        base = fname.rsplit('/', 1)[-1]
        if not cid or not base.startswith('logo_') or not base.endswith('.png'):
            continue
        if '_master_' in fname:          # 704x448 masters — too big for web
            continue
        slot = 'small' if base.endswith('_s.png') else ('main' if not base.endswith('_l.png') else None)
        if slot is None:                  # _l == main image; skip the redundant copy
            continue
        v = out.setdefault(cid, {'rows': {}})
        v['rows'][slot] = {'row': r, 'src': z, 'dest': base}
    return {cid: v for cid, v in out.items() if 'main' in v.get('rows', {})}


def select_locations(rows: list[dict], z: Zip) -> dict[str, dict]:
    by_loc: dict[str, list[dict]] = {}
    for r in rows:
        lid = (r.get('location_id') or '').strip()
        kind = (r.get('kind') or '').strip()
        if not lid or kind not in ('location art', 'location tile'):
            continue
        by_loc.setdefault(lid, []).append(r)

    out: dict[str, dict] = {}
    for lid, rs in by_loc.items():
        art = next((r for r in rs if (r.get('kind') or '').strip() == 'location art'), None)
        r = art or rs[0]
        out[lid] = {'row': r, 'src': z, 'dest': f"{(r.get('file') or '').strip().rsplit('/', 1)[-1]}"}
    return out


def select_liveries(rows: list[dict]) -> dict[str, dict]:
    """ALL livery cards per vehicle, split into stock (codemasters) and LO.

    Rows without a vehicle_id are unused leftovers (CSV note column) and are
    skipped. Each set's rows are sorted by numeric livery_id."""
    by_vehicle: dict[str, dict] = {}
    for r in rows:
        vid = (r.get('vehicle_id') or '').strip()
        if not vid:
            continue
        key = 'lo' if (r.get('set') or '').strip() == 'legacy_overhaul' else 'stock'
        by_vehicle.setdefault(vid, {'stock': [], 'lo': []})[key].append(r)

    def sort_key(r):
        lid = (r.get('livery_id') or '').strip()
        return (0, int(lid)) if lid.isdigit() else (1, lid)

    return {vid: {k: sorted(v, key=sort_key) for k, v in sets.items()}
            for vid, sets in by_vehicle.items()}


# ---------------------------------------------------------------------------
# game_data cross-check (informational)
# ---------------------------------------------------------------------------

def _load_game_data():
    try:
        sys.path.insert(0, str(ROOT / 'dr3'))
        import dr2server.game_data as gd  # noqa: E402
        return gd
    except Exception as e:  # pragma: no cover - tool must run without game_data too
        print(f'  [warn] could not import game_data for cross-check: {e}')
        return None


def _validate(gd, cars: dict, classes: dict, locs: dict) -> None:
    if gd is None:
        return
    veh = {int(v) for v in gd.Vehicle}
    cls = {int(c) for c in gd.VehicleClass}
    loc = {int(l) for l in gd.Location}

    bad_cars = [v for v in cars if not (v.isdigit() and int(v) in veh)]
    bad_cls = [c for c in classes if not (c.isdigit() and int(c) in cls)]
    bad_loc = [l for l in locs if not (l.isdigit() and int(l) in loc)]

    print(f'  game_data cross-check: vehicles {len(veh)} classes {len(cls)} locations {len(loc)}')
    if bad_cars:
        print(f'  [car ids NOT in game_data] ({len(bad_cars)}): {", ".join(sorted(bad_cars)[:25])}')
    else:
        print('  all car vehicle_ids match game_data.Vehicle')
    if bad_cls:
        print(f'  [class ids NOT in game_data] ({len(bad_cls)}): {", ".join(sorted(bad_cls))}')
    else:
        print('  all class ids match game_data.VehicleClass')
    if bad_loc:
        print(f'  [location ids NOT in game_data] ({len(bad_loc)}): {", ".join(sorted(bad_loc))}')
    else:
        print('  all location ids match game_data.Location')


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def build_manifest(base: dict, gd, cars=None, classes=None, locs=None, liveries=None) -> dict:
    """Fill the manifest sections that were staged this run (``None`` = keep
    whatever ``base`` already has, so ``--only`` runs don't clobber the rest)."""
    def vname(vid):
        try:
            return gd.Vehicle(int(vid)).display_name if gd else ''
        except Exception:
            return ''

    def cname(cid):
        try:
            return gd.VehicleClass(int(cid)).label if gd else ''
        except Exception:
            return ''

    def lname(lid):
        try:
            return gd.Location(int(lid)).display_name if gd else ''
        except Exception:
            return ''

    m = base
    m.setdefault('generated_by', 'tools/stage_dr2_assets.py')
    m.setdefault('note', ('Staged LegacyOverhaul DR2 web assets. Keys are game int ids '
                           '(Vehicle/VehicleClass/Location). Values hold static/dr2-relative filenames.'))

    if cars is None and classes is None and locs is None and liveries is None:
        return m

    if cars is not None:
        m['cars'] = {}
    for vid in sorted(cars or {}, key=lambda k: (int(k) if k.isdigit() else 0)):
        r = cars[vid]['row']
        m['cars'][vid] = {
            'file': f"cars/{cars[vid]['dest']}",
            'livery_id': (r.get('livery_id') or '').strip(),
            'class_id': (r.get('class_id') or '').strip(),
            'vehicle_code': (r.get('vehicle_code') or '').strip(),
            'name': vname(vid) or (r.get('vehicle_name') or '').strip(),
        }

    if classes is not None:
        m['classes'] = {}
    for cid in sorted(classes or {}, key=lambda k: (int(k) if k.isdigit() else 0)):
        v = classes[cid]
        main = v['rows']['main']
        small = v['rows'].get('small')
        entry = {
            'code': (main['row'].get('code') or '').strip(),
            'name': cname(cid) or (main['row'].get('name') or '').strip(),
            'main': f"classes/{main['dest']}",
        }
        if small:
            entry['small'] = f"classes/{small['dest']}"
        m['classes'][cid] = entry

    if locs is not None:
        m['locations'] = {}
    for lid in sorted(locs or {}, key=lambda k: (int(k) if k.isdigit() else 0)):
        r = locs[lid]['row']
        m['locations'][lid] = {
            'file': f"locations/{locs[lid]['dest']}",
            'key': (r.get('location_key') or '').strip(),
            'name': lname(lid) or (r.get('location_name') or '').strip(),
        }

    if liveries is not None:
        m['liveries'] = {}
        for vid in sorted(liveries, key=lambda k: (int(k) if k.isdigit() else 0)):
            sets = liveries[vid]
            m['liveries'][vid] = {
                key: [
                    {'id': (r.get('livery_id') or '').strip(),
                     'name': (r.get('livery_name') or '').strip(),
                     'file': f"liveries/{(r.get('set') or '').strip()}/{(r.get('card_id') or '').strip()}.png"}
                    for r in rs
                ]
                for key, rs in sets.items()
            }

    return m


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--src', type=Path, default=DEFAULT_SRC, help='directory holding the four LO zips')
    ap.add_argument('--out', type=Path, default=WEB_STATIC_DR2, help='static/dr2 output dir')
    ap.add_argument('--only', default=None,
                    help='stage a single category or comma-separated list '
                         '(cars,classes,locations,liveries)')
    ap.add_argument('--extra-car-zip', action='append', default=[], type=Path, metavar='ZIP',
                    help='additional car-card zip (same format as the main one); repeatable. '
                         'Its rows merge into the cars + liveries selection.')
    ap.add_argument('--dry-run', action='store_true', help='report selections + sizes, write nothing')
    args = ap.parse_args()

    if not args.src.is_dir():
        print(f'error: source dir not found: {args.src}')
        return 2

    gd = None if args.dry_run else _load_game_data()

    only = None
    if args.only:
        only = {c.strip() for c in args.only.split(',') if c.strip()}
        bad = only - {'cars', 'classes', 'locations', 'liveries'}
        if bad:
            print(f'error: unknown --only categories: {", ".join(sorted(bad))}')
            return 2
    jobs = [c for c in ('cars', 'classes', 'locations', 'liveries') if only is None or c in only]

    cars: dict[str, dict] = {}
    classes: dict[str, dict] = {}
    locs: dict[str, dict] = {}
    liveries: dict[str, dict] = {}
    # staged: list of (category, out-relative dest, src_zip, csv_file_col)
    staged: list[tuple[str, str, Zip, str]] = []

    car_zips: list[Zip] = []
    if 'cars' in jobs or 'liveries' in jobs:
        zname, csuffix = CAR_ZIP
        z = Zip(args.src / zname, csuffix)
        car_zips.append(z)
        rows = z.read_csv()
        for r in rows:
            r['_src'] = z
        print(f'car cards: {len(rows)} rows in {zname}')
        for extra in args.extra_car_zip:
            ze = Zip(extra, csuffix)
            car_zips.append(ze)
            erows = ze.read_csv()
            for r in erows:
                r['_src'] = ze
            rows.extend(erows)
            print(f'car cards: +{len(erows)} rows in {extra.name}')
    else:
        zname, rows = None, []

    if 'cars' in jobs:
        cars = select_cars(rows)
        for vid in sorted(cars):
            v = cars[vid]
            staged.append(('cars', f"cars/{v['dest']}", v['src'], v['row']['file'].strip()))
        print(f'cars: {len(cars)} default livery cards (from {len(rows)} rows in '
              f'{len(car_zips)} zip{"s" if len(car_zips) != 1 else ""})')

    if 'liveries' in jobs:
        liveries = select_liveries(rows)
        n_cards = sum(len(v['stock']) + len(v['lo']) for v in liveries.values())
        for vid, sets in liveries.items():
            for key, rs in sets.items():
                for r in rs:
                    fcol = (r.get('file') or '').strip()
                    staged.append(('liveries', f"liveries/{(r.get('set') or '').strip()}/{(r.get('card_id') or '').strip()}.png", r['_src'], fcol))
        print(f'liveries: {n_cards} cards for {len(liveries)} vehicles (from {len(rows)} rows in '
              f'{len(car_zips)} zip{"s" if len(car_zips) != 1 else ""})')

    if 'classes' in jobs:
        merged: dict[str, dict] = {}
        for zname, csuffix in CLASS_ZIPS:
            z = Zip(args.src / zname, csuffix)
            sel = select_classes(z.read_csv(), z)
            for cid, v in sel.items():
                for slot, item in v['rows'].items():
                    merged.setdefault(cid, {'rows': {}})['rows'][slot] = item
        classes = {cid: v for cid, v in merged.items() if 'main' in v.get('rows', {})}
        for cid in sorted(classes):
            for slot, item in classes[cid]['rows'].items():
                staged.append(('classes', f"classes/{item['dest']}", item['src'], item['row']['file'].strip()))
        n_small = sum(1 for v in classes.values() if 'small' in v['rows'])
        print(f'classes: {len(classes)} class icons ({n_small} with small variant)')

    if 'locations' in jobs:
        zname, csuffix = LOC_ZIP
        z = Zip(args.src / zname, csuffix)
        rows = z.read_csv()
        locs = select_locations(rows, z)
        for lid in sorted(locs):
            v = locs[lid]
            staged.append(('locations', f"locations/{v['dest']}", z, v['row']['file'].strip()))
        print(f'locations: {len(locs)} location arts (from {len(rows)} rows in {zname})')

    if not args.dry_run:
        _validate(gd, cars, classes, locs)

    # ---- size report (always read from source so it works pre-write too) ----
    total = 0
    per_cat_bytes: dict[str, int] = {}
    missing = []
    for cat, name, z, fcol in staged:
        size = z.size_of(fcol)
        if size == 0:
            missing.append(f'{cat}/{name}')
        total += size
        per_cat_bytes[cat] = per_cat_bytes.get(cat, 0) + size

    print('--- staged bytes ---')
    for cat in ('cars', 'classes', 'locations', 'liveries'):
        if cat in per_cat_bytes:
            print(f'  {cat:<10} {per_cat_bytes[cat]/1e6:8.2f} MB')
    print(f'  {"TOTAL":<10} {total/1e6:8.2f} MB   ({len(staged)} files)')
    if missing:
        print(f'  [missing source] ({len(missing)}): {", ".join(missing[:15])}')

    if args.dry_run:
        print('\n[dry-run] nothing written.')
        return 0

    # ---- apply ----
    for cat, rel, z, fcol in staged:
        dest = args.out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(z.read_png(fcol))
        except KeyError:
            print(f'  [skip missing source] {cat}/{rel}')

    # ---- manifest (merge on --only so other sections survive) ----
    args.out.mkdir(parents=True, exist_ok=True)
    mpath = args.out / MANIFEST_NAME
    base = {}
    if args.only and mpath.exists():
        try:
            base = json.loads(mpath.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            print(f'  [warn] could not parse existing manifest; rebuilding from scratch')
    manifest = build_manifest(base, gd, cars=cars or None, classes=classes or None,
                              locs=locs or None, liveries=liveries or None)
    # Livery cards stay out of the tracked manifest (the PNGs are ~214 MB and
    # gitignored); ship them in a separate local-only file the web app merges.
    liveries_map = manifest.pop('liveries', None)
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'\nwrote manifest: {mpath}')
    if liveries_map:
        lpath = args.out / LIVERIES_MANIFEST_NAME
        lpath.write_text(json.dumps(liveries_map, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        print(f'wrote livery manifest (gitignored): {lpath}')
    counts = ' '.join(f'{k}={len(liveries_map or {})}' if k == 'liveries'
                      else f'{k}={len(manifest.get(k, {}))}'
                      for k in ('cars', 'classes', 'locations', 'liveries'))
    print(f'  {counts}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
