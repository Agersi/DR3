"""Dump an .xlsx workbook to plain text (stdlib only — no openpyxl needed).

Usage: python tools\\dump_xlsx.py <file.xlsx> [output.txt]

Writes one section per sheet ("==================== SHEET: <name> ====") with
rows as " | "-separated cells, matching the format of LOCAL ONLY/MOD/_xlsx_dump.txt.
With no output arg, prints to stdout. Cell kinds handled: shared strings (incl.
rich-text runs), inline strings, numbers, booleans, formulas (cached value).
"""
import sys
import zipfile
import xml.etree.ElementTree as ET

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
      'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}


def col_index(ref: str) -> int:
    """A1-style ref -> 0-based column index (letters only)."""
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return n - 1


def sheet_text(el):
    parts = []
    for node in el.iter('{%s}t' % NS['m']):
        parts.append(node.text or '')
    return ''.join(parts)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else None

    zf = zipfile.ZipFile(path)
    names = zf.namelist()

    shared = []
    if 'xl/sharedStrings.xml' in names:
        root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
        for si in root.findall('m:si', NS):
            shared.append(sheet_text(si))

    wb = ET.fromstring(zf.read('xl/workbook.xml'))
    rels = ET.fromstring(zf.read('xl/_rels/workbook.xml.rels'))
    relmap = {rel.get('Id'): rel.get('Target') for rel in rels}

    lines = []
    for sh in wb.find('m:sheets', NS).findall('m:sheet', NS):
        rid = sh.get('{%s}id' % NS['r'])
        target = relmap[rid]
        if target.startswith('/'):
            target = target.lstrip('/')
        elif not target.startswith('xl/'):
            target = 'xl/' + target
        sroot = ET.fromstring(zf.read(target))
        lines.append(f"==================== SHEET: {sh.get('name')} ====================")
        for row in sroot.iter('{%s}row' % NS['m']):
            cells = {}
            for c in row.findall('m:c', NS):
                ref = c.get('r') or ''
                t = c.get('t')
                v_el = c.find('m:v', NS)
                is_el = c.find('m:is', NS)
                if t == 's' and v_el is not None and v_el.text is not None:
                    val = shared[int(v_el.text)]
                elif t == 'inlineStr' and is_el is not None:
                    val = sheet_text(is_el)
                elif t == 'b' and v_el is not None:
                    val = 'TRUE' if v_el.text == '1' else 'FALSE'
                elif v_el is not None:
                    val = v_el.text or ''
                else:
                    val = ''
                cells[col_index(ref)] = str(val)
            if cells:
                width = max(cells) + 1
                lines.append(' | '.join(cells.get(i, '') for i in range(width)))
    text = '\n'.join(lines) + '\n'

    if out_path:
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'dumped {path} -> {out_path} ({len(lines)} lines)')
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
