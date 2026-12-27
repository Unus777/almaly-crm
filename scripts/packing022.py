"""Read text cells of the 1C packing form, without exporting them or altering the PDF."""

import io
import json
import logging
import re
import sys
from decimal import Decimal

MAX = 8 * 1024 * 1024
NUMBER = re.compile(r"((?:УУ)?ЦБ)\s*[-–—‑]?\s*([0-9]{1,14})(?!\d)", re.IGNORECASE)
TOTAL = re.compile(
    r"Всего наименований (\d{1,3}), паллет (\d{1,6}), упаковок (\d{1,6}), штук (\d{1,6}), вес ([\d ]{1,12}(?:[.,]\d{1,6})?) кг",
    re.IGNORECASE,
)
SKU = re.compile(r"(?<![A-Z0-9])[A-Z]{2,6}[0-9]{5,8}(?![0-9])", re.IGNORECASE)
ZERO = Decimal(0)


def _require(ok):
    if not ok:
        raise ValueError("unverified_packing")


def _number(parts):
    raw = "".join(parts).replace(" ", "").replace(",", ".")
    _require(re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,6})?", raw))
    return Decimal(raw)


def _kg(num):
    return format(num.normalize(), "f").replace(".", ",")


def _item(row, scale):
    # 1C omits empty cells. A heavy line such as '1 555,200' may wrap its last
    # digit below the other values. Classify by column before joining fragments.
    cols = [[] for _ in range(6)]
    for value, x in row:
        x = x / scale
        idx = (
            0
            if x < 455
            else 1
            if x < 555
            else 2
            if x < 620
            else 3
            if x < 692
            else 4
            if x < 755
            else 5
        )
        cols[idx].append(value)
    name = " ".join(cols[0])
    _require(name and name[0] not in "=+-@" and name.isprintable() and len(name) <= 480)
    _require(not re.search(r"[;|]|\d\s*уп\b", name, re.IGNORECASE))
    matches = list(SKU.finditer(name))
    if matches:
        name = name[matches[-1].start() :]
    values = [_number(parts) if parts else ZERO for parts in cols[1:]]
    area, pallets, packs, pieces, weight = values
    units = (pallets, packs, pieces)
    _require(all(n == int(n) and n < 1000000 for n in units))
    extra = not any(units) and not weight
    if extra:
        _require(area > 0)
        desc = f"{name} (количество уточнить)"
    else:
        _require(any(units) and weight > 0)
        amount = " + ".join(
            f"{int(n)} {unit}"
            for n, unit in zip(units, ("палл.", "уп", "шт"), strict=True)
            if n
        )
        desc = f"{amount} · {name}"
    return (
        {
            "name": name,
            "packs": int(packs),
            "pallets": int(pallets),
            "pieces": int(pieces),
            "kg": float(weight),
            "m2": float(area),
            "extra": extra,
        },
        desc,
        weight,
    )


def _parse(cells, cb):
    text = " ".join(c[0] for c in cells)
    totals = TOTAL.findall(text)
    _require(len(totals) == 1)
    n, pallets, count, pieces = map(int, totals[0][:4])
    kg = _number([totals[0][4]])
    _require(0 < n <= 500 and 0 < kg < 1000000 and (count or pieces or pallets))
    headers = [i for i, (v, x) in enumerate(cells) if v.casefold() == "вес"]
    ends = [i for i, (v, x) in enumerate(cells) if v.casefold().rstrip(":") == "итого"]
    _require(headers and ends and headers[0] < ends[0])
    scale = cells[headers[0]][1] / 780
    _require(0.3 < scale < 4)
    table = cells[headers[0] + 1 : ends[0]]
    starts = [
        i
        for i, (v, x) in enumerate(table)
        if x / scale < 85 and re.fullmatch(r"[0-9]+", v)
    ]
    _require(len(starts) == n and starts[0] == 0)
    items, lines = [], []
    total_kg = ZERO
    for pos, start in enumerate(starts):
        _require(table[start][0] == str(pos + 1))
        stop = starts[pos + 1] if pos + 1 < len(starts) else len(table)
        item, line, value = _item(table[start + 1 : stop], scale)
        # The dealer sheet preserves detailed cargo only if it finds “N уп”.
        if not count and not item["extra"] and not total_kg:
            line = "0 уп + " + line
        lines.append(line)
        items.append(item)
        total_kg += value
    for attr, expected in (("packs", count), ("pallets", pallets), ("pieces", pieces)):
        _require(sum(item[attr] for item in items) == expected)
    _require(abs(total_kg - kg) <= Decimal("0.005"))
    summary = "; ".join(lines) + f" | Всего упаковок: {count} | Вес 1С: {_kg(kg)} кг"
    _require(len(summary) <= 45000)
    return {
        "cb": cb,
        "count": count,
        "pallets": pallets,
        "pieces": pieces,
        "kg": float(kg),
        "items": items,
        "packs": summary,
    }


def parse_cells(cells, *, warehouse=False):
    if warehouse:
        cells = [(re.sub(r"\bпозиций\b", "наименований", re.sub(r"УУ\s+ЦБ", "УУЦБ", v, flags=re.IGNORECASE),
                         flags=re.IGNORECASE), x) for v, x in cells]
    ids = {
        a.upper() + "-" + b for a, b in NUMBER.findall(" ".join(v for v, x in cells))
    }
    if len(ids) != 1:
        return {}
    cb = ids.pop()
    try:
        result = _parse(cells, cb)
        if not warehouse:
            for item in result["items"]:
                item.pop("m2")
        return result
    except ValueError:
        return {"cb": cb}


def extract(data, *, warehouse=False):
    from pypdf import PdfReader

    _require(
        0 < len(data) <= MAX
        and data.startswith(b"%PDF-")
        and data.rstrip().endswith(b"%%EOF")
    )
    pdf = PdfReader(io.BytesIO(data))
    _require(not pdf.is_encrypted and 1 <= len(pdf.pages) <= 16)
    root = pdf.root_object
    _require(
        not any(k in root for k in ("/OpenAction", "/AA", "/AcroForm", "/Collection"))
    )
    names = root.get("/Names")
    if names:
        _require(
            not any(k in names.get_object() for k in ("/JavaScript", "/EmbeddedFiles"))
        )
    cells = []

    def visit(text, cm, tm, font, size):
        value = " ".join(text.split())
        if value:
            _require(len(cells) < 16000 and len(value) <= 4096)
            cells.append((value, float(tm[4])))

    for page in pdf.pages:
        _require(not page.get("/AA") and not page.get("/Annots"))
        page.extract_text(visitor_text=visit)
    return parse_cells(cells, warehouse=warehouse)


def main():
    # Parser subprocess receives no application environment or credentials.
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (320 * 1024**2,) * 2)
    logging.disable(logging.CRITICAL)
    try:
        result = extract(sys.stdin.buffer.read(MAX + 1), warehouse=sys.argv[1:] == ["--warehouse"])
    except Exception:  # noqa: BLE001 - malformed PDF data never goes in the log
        result = {}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
