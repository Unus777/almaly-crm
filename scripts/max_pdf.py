"""1C ЦБ / УУЦБ PDF extraction, verification and diffing for MaxBot (pypdf)."""

import io
import re

from pypdf import PdfReader

FORMATS = {
    "60×60": {"m2": 1.8, "cost": 1602},
    "60×120": {"m2": 1.44, "cost": 1512},
}

_RE_UU_NAME = re.compile(r"УУ\s*ЦБ\s*[-–—№]?\s*(\d{3,7})", re.IGNORECASE)
_RE_UUCB_NAME = re.compile(r"UUCB\s*[-–—№]?\s*(\d{3,7})", re.IGNORECASE)
_RE_CB_NAME = re.compile(r"(?:ЦБ|CB)\s*[-–—№]?\s*(\d{3,7})", re.IGNORECASE)

_RE_UU_TEXT = re.compile(r"УУ\s*ЦБ\s*[-–—]\s*(\d{3,7})", re.IGNORECASE)
_RE_CB_TEXT = re.compile(r"(^|[^УA-ZА-Яа-я])ЦБ\s*[-–—]\s*(\d{3,7})")
_RE_CB_ALT = re.compile(r"^(УУ)?ЦБ-(\d+)$", re.IGNORECASE)

_RE_SKU = re.compile(r"\bV[A-Z]{1,4}\d{5,7}[A-Z]?\b")
_RE_STOP = re.compile(r"\bV[A-Z]{1,4}\d{5,7}[A-Z]?\b|ИТОГО|ВСЕГО")
_RE_DEC3 = re.compile(r"\d[\d ]*,\d{3}")
_RE_TOTAL_1 = re.compile(r"Всего[^\n]*?упаковок\s+(\d[\d ]*)", re.IGNORECASE)
_RE_TOTAL_2 = re.compile(r"упаковок\s+(\d[\d ]*)\s*,", re.IGNORECASE)
_RE_PALLETS = re.compile(r"Всего[^\n]*?паллет\s+(\d[\d ]*)", re.IGNORECASE)
_RE_ITEMS_TEXT = re.compile(r"(\d+)\s*уп\s*,\s*([A-Za-z]{1,6}\d{4,8}[A-Za-z]?)")
_RE_ROW_PACKS = re.compile(r"(\d+)\s*уп")
_RE_FMT_612 = re.compile(r"60\s*×\s*120")
_RE_FMT_600 = re.compile(r"60\s*×\s*60")

MAX_PDF_BYTES = 8 * 1024 * 1024


def detect_format(offer: str = "", name: str = "") -> str | None:
    off = str(offer or "")
    t = f"{off} {name or ''}".lower()
    for ch in ("x", "х", "*"):
        t = t.replace(ch, "×")
    if "612" in off or _RE_FMT_612.search(t):
        return "60×120"
    if "600" in off or _RE_FMT_600.search(t):
        return "60×60"
    return None


def extract_text(pdf_bytes: bytes) -> str:
    """Extract plain text from 1C ЦБ/УУЦБ PDF using pypdf."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("invalid_pdf")
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise ValueError("pdf_too_large")
    reader = PdfReader(io.BytesIO(bytes(pdf_bytes)))
    if reader.is_encrypted:
        raise ValueError("encrypted_pdf")
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts)


def cb_from_name(name: str) -> str:
    """Extract ЦБ-NNNN or УУЦБ-NNNN from filename (УУЦБ checked before ЦБ)."""
    s = str(name or "")
    m = _RE_UU_NAME.search(s) or _RE_UUCB_NAME.search(s)
    if m:
        return "УУЦБ-" + m.group(1)
    m = _RE_CB_NAME.search(s)
    return ("ЦБ-" + m.group(1)) if m else ""


def cb_from_text(text: str) -> list[str]:
    """Extract all unique ЦБ-NNNN / УУЦБ-NNNN numbers from PDF or message text."""
    s = str(text or "")
    out: list[str] = []
    for m in _RE_UU_TEXT.finditer(s):
        val = "УУЦБ-" + m.group(1)
        if val not in out:
            out.append(val)
    uu_nums = {x.split("-", 1)[1] for x in out}
    for m in _RE_CB_TEXT.finditer(s):
        num = m.group(2)
        if num in uu_nums:
            continue
        val = "ЦБ-" + num
        if val not in out:
            out.append(val)
    return out


def cb_alt(cb: str) -> str:
    m = _RE_CB_ALT.match(str(cb or ""))
    if not m:
        return ""
    return ("ЦБ-" if m.group(1) else "УУЦБ-") + m.group(2)


def cb_same(a: str, b: str) -> bool:
    return bool(a and b and (a == b or a == cb_alt(b)))


def cb_forms(cb: str) -> list[str]:
    out: list[str] = []
    a = str(cb or "")
    b = cb_alt(a)
    if a:
        out.append(a)
    if b and b not in out:
        out.append(b)
    return out


def parse_num(s: str) -> float:
    return float(str(s).replace(" ", "").replace("\u00a0", "").replace(",", "."))


def pallets_of(text: str) -> int:
    m = _RE_PALLETS.search(str(text or ""))
    return int(round(parse_num(m.group(1)))) if m else 0


def pallet_total_ok(text: str, cb_total: int | float, total_sum: int, m2_confirmed: bool) -> bool:
    pallets = pallets_of(text)
    diff = int(round(total_sum - cb_total))
    return bool(m2_confirmed and pallets > 0 and total_sum > cb_total and diff % pallets == 0)


def _total_packs_match(text: str):
    return _RE_TOTAL_1.search(text) or _RE_TOTAL_2.search(text)


def _sku_segment(up: str, sku: str) -> str:
    """Slice text after sku up to the next *different* SKU or ИТОГО/ВСЕГО.
    1C often repeats the same SKU in both 'Артикул' and 'Товар' columns."""
    pos = up.find(sku)
    if pos < 0:
        return ""
    cur = pos + len(sku)
    while True:
        rest = up[cur:]
        m = _RE_STOP.search(rest)
        if not m:
            return rest[:300]
        if m.group(0) == sku:
            cur += m.end()
            continue
        return rest[: m.start()]


def verify_cb(text: str, items: list[dict]) -> dict:
    """Verify PDF text against order items [{offer, qty}]. Returns {ok, problems, cbs}."""
    text = str(text or "")
    problems: list[str] = []
    up = text.upper()
    arts = {m.group(0) for m in _RE_SKU.finditer(up)}
    want: dict[str, int] = {}
    for it in items:
        key = str(it.get("offer") or "").upper()
        if key:
            want[key] = want.get(key, 0) + int(it.get("qty") or 0)

    for a in want:
        if a not in arts:
            problems.append(f"в ЦБ нет артикула {a}")
    for a in sorted(arts):
        if a not in want:
            problems.append(f"в ЦБ лишний артикул {a}")

    m2_confirmed = True
    for a, qty in want.items():
        if a not in up:
            m2_confirmed = False
            continue
        seg = _sku_segment(up, a)
        nums = [parse_num(x) for x in _RE_DEC3.findall(seg)]
        fmt = detect_format(a, "")
        m2_expected = FORMATS[fmt]["m2"] * qty if fmt else None
        m2_ok = m2_expected is not None and any(abs(n - m2_expected) < 0.01 for n in nums)
        if not m2_ok:
            m2_confirmed = False
        if nums and not any(abs(n - qty) < 1e-6 for n in nums) and not m2_ok:
            problems.append(f"{a}: в ЦБ не {qty} уп")

    total = sum(want.values())
    m = _total_packs_match(text)
    if m:
        cb_total = parse_num(m.group(1))
        if abs(cb_total - total) > 1e-6 and not pallet_total_ok(text, cb_total, total, m2_confirmed):
            cb_disp = int(cb_total) if cb_total == int(cb_total) else cb_total
            problems.append(f"в ЦБ упаковок {cb_disp}, в заказе {total}")
    else:
        problems.append("в ЦБ не нашёл итог «упаковок N»")

    return {"ok": not problems, "problems": problems, "cbs": cb_from_text(text)}


def parse_cb_items(text: str) -> dict:
    """Parse items [{offer, qty}] and total packs from 1C PDF text (for changed ЦБ)."""
    text = str(text or "")
    up = text.upper()
    arts: list[str] = []
    for m in _RE_SKU.finditer(up):
        if m.group(0) not in arts:
            arts.append(m.group(0))
    if not arts:
        return {"error": "не нашёл артикулов"}

    tm = _total_packs_match(text)
    total = int(round(parse_num(tm.group(1)))) if tm else None
    items: list[dict] = []
    all_m2 = True

    def _is_int(n: float) -> bool:
        return n >= 1 and abs(n - round(n)) < 0.001

    for a in arts:
        seg = _sku_segment(up, a)
        nums = [parse_num(x) for x in _RE_DEC3.findall(seg)]
        qty = None
        fmt = detect_format(a, "")
        if fmt and nums:
            q = nums[0] / FORMATS[fmt]["m2"]
            if _is_int(q) or abs(q - round(q)) < 0.01:
                qty = int(round(q))
        if qty is None or not fmt:
            all_m2 = False
        if qty is None and len(nums) > 1 and _is_int(nums[1]):
            qty = int(round(nums[1]))
        if qty is None and len(arts) == 1 and total:
            qty = total
        items.append({"offer": a, "qty": qty})

    if any(not x["qty"] for x in items):
        return {"error": "не понял число упаковок по артикулу"}
    total_sum = sum(x["qty"] for x in items)
    if total is not None and total != total_sum and not pallet_total_ok(text, total, total_sum, all_m2):
        return {"error": f"упаковки по строкам ({total_sum}) не сходятся с итогом ({total})"}
    if total is None:
        return {"error": "не нашёл итог «упаковок N»"}
    return {"items": items, "total": total_sum}


def items_total(items: list[dict] | None) -> int:
    return sum(int(x.get("qty") or 0) for x in (items or []))


def row_total(packs: str | None) -> int | None:
    vals = [int(m.group(1)) for m in _RE_ROW_PACKS.finditer(str(packs or ""))]
    return sum(vals) if vals else None


def packs_str(items: list[dict]) -> str:
    return ", ".join(
        f"{x['qty']} уп {detect_format(x.get('offer', ''), '') or x.get('offer', '')}"
        for x in items
    )


def diff_items(old_items: list[dict] | None, new_items: list[dict], old_total: int | None = None) -> dict:
    o: dict[str, int] = {}
    n: dict[str, int] = {}
    keys: list[str] = []
    for x in old_items or []:
        k = x["offer"]
        o[k] = o.get(k, 0) + int(x["qty"])
        if k not in keys:
            keys.append(k)
    for x in new_items:
        k = x["offer"]
        n[k] = n.get(k, 0) + int(x["qty"])
        if k not in keys:
            keys.append(k)
    frm = items_total(old_items) if old_items else (old_total or 0)
    to = items_total(new_items)
    d = to - frm
    parts = []
    for k in keys:
        if o.get(k, 0) != n.get(k, 0):
            if not o.get(k):
                parts.append(f"+{k} {n[k]} уп")
            elif not n.get(k):
                parts.append(f"убран {k}")
            else:
                parts.append(f"{k} {o[k]}→{n[k]} уп")
    multi = len(keys) > 1 or not old_items
    delta_str = f" ({'+' if d > 0 else ''}{d})" if d else ""
    return {
        "from": frm,
        "to": to,
        "delta": d,
        "head": f"было {frm} уп → стало {to} уп{delta_str}",
        "detail": "; ".join(parts) if (multi and parts) else "",
    }


def items_from_text(text: str) -> list[dict]:
    return [
        {"offer": m.group(2).upper(), "qty": int(m.group(1))}
        for m in _RE_ITEMS_TEXT.finditer(str(text or ""))
    ]


def same_items(a: list[dict], b: list[dict]) -> bool:
    def _k(lst):
        return "|".join(sorted(f"{str(x['offer']).upper()}:{int(x['qty'])}" for x in lst))

    return bool(a) and _k(a) == _k(b)
