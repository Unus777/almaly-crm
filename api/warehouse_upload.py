"""Fast file-upload warehouse assembly orders + post-packing handoff to courier."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import os
import re
from datetime import date, datetime
from decimal import Decimal
from email.parser import BytesParser
from email.policy import default as email_policy
from urllib.parse import quote, unquote
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from api import operations, packing022, push, rest
from api.access import OFFICE

LOG = logging.getLogger("warehouse_upload")
MSK = ZoneInfo("Europe/Moscow")

MAX_FILES = 12
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 48 * 1024 * 1024
MAX_WORK_FILE_BYTES = 8 * 1024 * 1024

# Tile format -> (m2 per pack, approx kg per pack)
FORMAT_SPECS: dict[str, tuple[float, float]] = {
    "60×60": (1.44, 36.0),
    "60×120": (1.44, 36.0),
    "80×80": (1.92, 48.0),
    "30×60": (1.44, 28.0),
    "80×160": (2.56, 62.0),
    "120×120": (2.88, 70.0),
    "45×45": (1.42, 26.0),
}

_RE_UU_CB = re.compile(r"(?:УУ\s*ЦБ|UUCB)\s*[-–—‑№]?\s*(\d{3,10})", re.IGNORECASE)
_RE_CB = re.compile(r"(?<![УA-ZА-Яа-я])(?:ЦБ|CB)\s*[-–—‑№]?\s*(\d{3,10})", re.IGNORECASE)
_RE_FORMAT = re.compile(r"\b(30|45|60|80|120)\s*[xх×*]\s*(45|60|80|120|160)(?!\d)", re.IGNORECASE)
_RE_SKU = re.compile(r"\b(V[A-Z]{1,4}\d{4,7}[A-Z]?|[A-Z]{2,6}\d{5,8}[A-Z]?)\b")
_RE_PACKS = re.compile(r"(?<![\w.,])(\d{1,6})(?:[.,]0{1,3})?\s*(?:уп|упак(?:ов(?:ок|ки|ка))?)\b", re.IGNORECASE)
_MEASURE = r"(?<![\w.,])(\d{1,7}(?:[ \xa0]\d{3})?(?:[.,]\d{1,3})?)[ \xa0]*"
_RE_M2 = re.compile(_MEASURE + r"м\s*[²2]\b", re.IGNORECASE)
_RE_KG = re.compile(_MEASURE + r"кг\b", re.IGNORECASE)
_RE_TOTAL_1C = re.compile(
    r"Всего\s+(?:наименований|позиций)\s+(\d+).*?упаковок\s+(\d+).*?вес\s+([\d\s]+(?:[.,]\d+)?)\s*кг",
    re.IGNORECASE | re.DOTALL,
)
_RE_CUSTOMER = re.compile(
    r"(?:Покупатель|Грузополучатель|Получатель|Клиент|Контрагент)\s*[:\-]\s*([^\n]{2,180})",
    re.IGNORECASE,
)

router = APIRouter(tags=["warehouse_upload"])


def initialize(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.warehouse_upload_meta (
            job_id uuid PRIMARY KEY REFERENCES crm.warehouse_jobs(id) ON DELETE CASCADE,
            order_id uuid NOT NULL REFERENCES crm.orders(id) ON DELETE CASCADE,
            created_by uuid NOT NULL REFERENCES crm.staff(id),
            created_by_name text NOT NULL DEFAULT '',
            cb_number text NOT NULL DEFAULT '',
            customer text NOT NULL DEFAULT '',
            comment text NOT NULL DEFAULT '',
            parsed_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
            handoff_shipment_id uuid REFERENCES crm.shipments(id) ON DELETE SET NULL,
            handoff_courier_id uuid REFERENCES crm.staff(id) ON DELETE SET NULL,
            handoff_courier_name text NOT NULL DEFAULT '',
            handoff_address text NOT NULL DEFAULT '',
            handoff_unloading boolean,
            handoff_price_rub numeric(14,2),
            handoff_phone text NOT NULL DEFAULT '',
            handoff_recipient text NOT NULL DEFAULT '',
            handoff_comment text NOT NULL DEFAULT '',
            handoff_at timestamptz,
            handoff_by uuid REFERENCES crm.staff(id),
            created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.warehouse_upload_files (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            job_id uuid NOT NULL REFERENCES crm.warehouse_jobs(id) ON DELETE CASCADE,
            filename text NOT NULL,
            mime text NOT NULL,
            size_bytes integer NOT NULL CHECK (size_bytes BETWEEN 1 AND 16777216),
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            parsed jsonb NOT NULL DEFAULT '{}'::jsonb,
            content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 16777216),
            created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS warehouse_upload_files_job_idx ON crm.warehouse_upload_files(job_id, created_at)"
    )
    for col, decl in (
        ("updated_at", "timestamptz"),
        ("updated_by", "uuid REFERENCES crm.staff(id)"),
        ("updated_by_name", "text NOT NULL DEFAULT ''"),
        ("last_change", "text NOT NULL DEFAULT ''"),
        ("edit_log", "jsonb NOT NULL DEFAULT '[]'::jsonb"),
    ):
        db.execute(f"ALTER TABLE crm.warehouse_upload_meta ADD COLUMN IF NOT EXISTS {col} {decl}")


def _ensure_tables(db, *, read_only=False):
    ready = db.execute(
        """SELECT 1 FROM information_schema.columns
           WHERE table_schema='crm' AND table_name='warehouse_upload_meta' AND column_name='updated_at'
             AND to_regclass('crm.warehouse_upload_files') IS NOT NULL"""
    ).fetchone()
    if not ready:
        if read_only:
            return False
        initialize(db)
    return True


def _today_msk() -> date:
    return datetime.now(MSK).date()


def _num(raw: str | float | int | None) -> float:
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float, Decimal)):
        return float(raw)
    cleaned = re.sub(r"\s+", "", str(raw)).replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _detect_format(text: str, sku: str = "") -> str:
    m = _RE_FORMAT.search(text or "")
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        return f"{a}×{b}"
    up = (sku or "").upper()
    if re.match(r"^VH[FP]60", up):
        return "60×60"
    if re.match(r"^VH[FP]12", up):
        return "60×120"
    if re.match(r"^VH[FP]80", up):
        return "80×80"
    return ""


def _cb_from_string(text: str) -> str:
    if not text:
        return ""
    m = _RE_UU_CB.search(text)
    if m:
        return f"УУЦБ-{m.group(1)}"
    m = _RE_CB.search(text)
    if m:
        return f"ЦБ-{m.group(1)}"
    return ""


def _extract_pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts = []
        for page in reader.pages[:20]:
            t = page.extract_text() or ""
            if t:
                parts.append(t)
        return "\n".join(parts)
    except Exception:
        return ""


def _extract_customer(text: str) -> str:
    if not text:
        return ""
    m = _RE_CUSTOMER.search(text)
    if not m:
        return ""
    val = re.sub(r"\s+", " ", m.group(1)).strip(" ,;:-")
    val = re.split(r"\b(?:ИНН|КПП|тел\.?|адрес)\b", val, maxsplit=1, flags=re.IGNORECASE)[0].strip(" ,;:-")
    return val[:160]


def _extract_fallback_items(text: str) -> tuple[list[dict], int, float, float]:
    items: list[dict] = []
    for raw_line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line or len(line) < 4:
            continue
        sku_m = _RE_SKU.search(line)
        quantities = _RE_SKU.sub(" | ", _RE_FORMAT.sub(" | ", line))
        packs_m = _RE_PACKS.search(quantities)
        if not sku_m and not packs_m:
            continue
        if re.search(r"^(?:всего|итого)\b", line, re.IGNORECASE):
            continue
        sku = sku_m.group(1).upper() if sku_m else ""
        packs = int(packs_m.group(1)) if packs_m else 0
        pieces = re.search(r"(?<![\w.,])(\d+)\s*шт\b", quantities, re.IGNORECASE)
        pallets = re.search(r"(?<![\w.,])(\d+)\s*палл(?:ет[аы]?)?\b", quantities, re.IGNORECASE)
        m2_m = _RE_M2.search(quantities)
        kg_m = _RE_KG.search(quantities)
        m2 = _num(m2_m.group(1)) if m2_m else 0.0
        kg = _num(kg_m.group(1)) if kg_m else 0.0
        fmt = _detect_format(line, sku)
        if fmt in FORMAT_SPECS:
            m2_per, kg_per = FORMAT_SPECS[fmt]
            if not m2 and packs:
                m2 = round(packs * m2_per, 2)
            if not kg and packs:
                kg = round(packs * kg_per, 2)
        if not sku and not packs:
            continue
        items.append(
            {
                "sku": sku or "ПОЗИЦИЯ",
                "name": line[:180],
                "format": fmt,
                "packs": packs,
                "pieces": int(pieces[1]) if pieces else 0,
                "pallets": int(pallets[1]) if pallets else 0,
                "estimated": [key for key, value in (("m2", m2_m), ("weight_kg", kg_m)) if packs and not value],
                "m2": m2,
                "weight_kg": kg,
            }
        )
        if len(items) > 500:
            raise HTTPException(422, "invalid_items")

    total_packs = sum(i["packs"] for i in items)
    total_m2 = round(sum(i["m2"] for i in items), 3)
    total_kg = round(sum(i["weight_kg"] for i in items), 3)

    text = _RE_SKU.sub(" | ", _RE_FORMAT.sub(" | ", text or ""))
    tot_1c = _RE_TOTAL_1C.search(text)
    if tot_1c:
        total_packs = int(tot_1c.group(2))
        total_kg = _num(tot_1c.group(3))
    else:
        if not total_packs:
            pm = _RE_PACKS.findall(text or "")
            if pm:
                total_packs = max(int(x) for x in pm)
        if not total_m2:
            mm = _RE_M2.findall(text or "")
            if mm:
                total_m2 = max(_num(x) for x in mm)
        if not total_kg:
            km = _RE_KG.findall(text or "")
            if km:
                total_kg = max(_num(x) for x in km)
    return items, total_packs, total_m2, total_kg


def parse_uploaded_file(filename: str, mime: str, data: bytes) -> dict:
    is_pdf = (
        mime == "application/pdf"
        or filename.lower().endswith(".pdf")
        or data[:5] == b"%PDF-"
    )
    cb_name = _cb_from_string(filename)
    if not is_pdf:
        return {
            "kind": "image" if mime.startswith("image/") else "file",
            "cb": cb_name,
            "customer": "",
            "items": [],
            "total_packs": 0,
            "total_m2": 0.0,
            "total_weight_kg": 0.0,
            "formats": [],
        }

    p022 = {}
    if len(data) <= MAX_WORK_FILE_BYTES:
        try:
            p022 = packing022.parse(data, warehouse=True) or {}
        except Exception:
            p022 = {}

    raw_text = _extract_pdf_text(data)
    cb = (p022.get("cb") or _cb_from_string(raw_text) or cb_name).strip()
    customer = _extract_customer(raw_text)
    items: list[dict] = []

    if p022.get("items"):
        for it in p022["items"]:
            name = str(it.get("name") or "").strip()
            sku_m = _RE_SKU.search(name)
            sku = sku_m.group(1).upper() if sku_m else name.split(" ")[0][:40]
            packs = int(it.get("packs") or 0)
            kg = _num(it.get("kg"))
            fmt = _detect_format(name, sku)
            m2 = _num(it.get("m2"))
            items.append(
                {
                    "sku": sku or "ПОЗИЦИЯ",
                    "name": name[:180],
                    "format": fmt,
                    "packs": packs,
                    "pieces": int(it.get("pieces") or 0),
                    "pallets": int(it.get("pallets") or 0),
                    "m2": m2,
                    "weight_kg": kg,
                }
            )
        total_packs = int(p022.get("count") or sum(i["packs"] for i in items))
        total_kg = _num(p022.get("kg")) or round(sum(i["weight_kg"] for i in items), 3)
        total_m2 = round(sum(i["m2"] for i in items), 3)
    else:
        items, total_packs, total_m2, total_kg = _extract_fallback_items(raw_text)

    # Some 1C layouts print "позиций" instead of "наименований". A complete
    # single-line footer is unambiguous. Never distribute totals across SKUs.
    footer = _RE_TOTAL_1C.search(raw_text)
    if footer and len(items) == 1 and int(footer.group(1)) == 1:
        line = items[0]
        if not p022.get("items") and not line["packs"]:
            line.update(packs=total_packs, weight_kg=total_kg)
            for key, label in (("pieces", "штук"), ("pallets", "паллет")):
                unit = re.search(rf"{label}\s+(\d+)", footer.group(), re.IGNORECASE)
                if unit:
                    line[key] = int(unit.group(1))
    totals = re.findall(r"^[ \t]*ИТОГО\s*:\s*(\d+[.,]\d{3})\s+(\d[\d., ]*)", raw_text, re.IGNORECASE | re.MULTILINE)
    review = ""
    if footer:
        if len(items) != int(footer[1]):
            review = "Число позиций не совпадает с итогом листа."
        if len(totals) == 1 and _num(totals[0][1].split()[-1]) == total_kg:
            printed_m2 = _num(totals[0][0])
            if p022.get("items") and total_m2 and printed_m2 != total_m2:
                review = "Площадь по позициям не совпадает с итогом листа."
            total_m2 = printed_m2
            if len(items) == 1:
                items[0].update(m2=total_m2, weight_kg=total_kg, estimated=[])
    is_sheet = bool(p022.get("items") or footer or re.search(r"упаковочн\w*\s+лист", raw_text, re.IGNORECASE))
    if not is_sheet and not re.search(r"накладн\w*", raw_text, re.IGNORECASE):
        is_sheet = bool(re.search(r"упаковочн\w*[\s_-]+лист", filename, re.IGNORECASE))
    if not is_sheet and re.search(r"накладн\w*", raw_text or filename, re.IGNORECASE):
        # The receipt may carry an area without packaging columns.
        area = re.search(r"(?im)^[ \t]*итого\s*:[ \t]*(\d+[.,]\d{3})[ \t]*(?:м[²2])?[ \t]*$", raw_text)
        if area:
            total_m2 = _num(area[1])
            if len(items) == 1:
                items[0]["m2"] = total_m2
                items[0]["estimated"] = [k for k in items[0].get("estimated", []) if k != "m2"]
    formats = sorted({i["format"] for i in items if i.get("format")})
    return {
        "kind": "pdf",
        "sheet": is_sheet,
        "review": review,
        "cb": cb,
        "customer": customer,
        "items": items,
        "total_packs": total_packs,
        "total_m2": total_m2,
        "total_weight_kg": total_kg,
        "formats": formats,
    }


def _per_sku(items, key):
    result = {}
    for it in items:
        sku = it.get("sku") or ""
        if _RE_SKU.fullmatch(sku):
            result[sku] = round(result.get(sku, 0) + (it.get(key) or 0), 3)
    return result


def _compare_documents(sheet, other):
    if other.get("review"):
        return other["review"]
    lines = other.get("items") or []
    if not lines and not any(other.get(k) for k in ("total_packs", "total_weight_kg", "total_m2")):
        return "Не удалось сверить один из PDF. Проверьте оригиналы."
    if not other.get("cb") and not other.get("total_m2") and not other.get("total_packs"):
        return "Не удалось связать документы. Проверьте артикулы и количество."
    if sheet.get("sheet") and other.get("sheet") and len(sheet["items"]) != len(lines):
        return "В упаковочных листах разное число позиций. Оставьте актуальный лист."
    for key, label in (("packs", "упаковки"), ("m2", "площадь"), ("weight_kg", "вес"),
                       ("pieces", "штуки"), ("pallets", "паллеты")):
        a, b = _per_sku(sheet["items"], key), _per_sku(lines, key)
        if a and b and a.keys() != b.keys():
            return "В документах разные артикулы. Сверьте состав."
        uncertain = {i["sku"] for i in lines if key in i.get("estimated", [])}
        x, y = sheet.get("total_" + key), other.get("total_" + key)
        if (not uncertain and x and y and x != y) or (a and b and any(
                k not in uncertain and v and v != a[k] for k, v in b.items())):
            return f"В документах расходятся данные ({label}). Сверьте оригиналы."
    return ""


def merge_parsed_files(file_records: list[dict]) -> dict:
    # One task represents one shipment. The receipt and the packing list describe
    # the same goods. Keep both originals and never sum two document totals.
    pdfs = {r["sha256"]: r["parsed"] for r in file_records if r["parsed"].get("kind") == "pdf"}
    cbs = sorted({p["cb"] for p in pdfs.values() if p.get("cb")})
    if len(cbs) > 1:
        raise HTTPException(422, "warehouse_documents_mismatch")
    if not cbs:
        cbs = list(dict.fromkeys(r["parsed"]["cb"] for r in file_records if r["parsed"].get("cb")))

    def rank(sha):
        p = pdfs[sha]
        return (bool(p.get("sheet")), bool(p.get("items")), bool(p.get("total_packs")),
                bool(p.get("total_weight_kg")), bool(p.get("total_m2")), sha)

    primary = max(pdfs, key=rank, default=None)
    p = pdfs.get(primary, {})
    items = list(p.get("items") or [])
    total_packs = p.get("total_packs") or 0
    total_m2 = p.get("total_m2") or 0
    total_kg = p.get("total_weight_kg") or 0
    review = p.get("review") or ""
    for sha, other in pdfs.items():
        if sha == primary:
            continue
        review = review or _compare_documents(p, other)
        if not p.get("sheet") and not cbs and not other.get("total_m2") and not other.get("total_packs"):
            # Preserve unresolved lines in the office review form only.
            items[:0] = [i for i in other.get("items", []) if not any(i.get(k) for k, _ in _UNITS)]
    if not review and any(i.get("estimated") for i in items):
        review = "Площадь или вес рассчитаны по формату. Сверьте с оригиналом."
    if pdfs and not items:
        review = "Не удалось прочитать позиции. Замените файл на исходный PDF упаковочного листа из 1С."
    elif not review and total_packs and (not total_m2 or not total_kg):
        review = "Неполные данные. Сверьте состав, площадь и вес."
    return {
        "cb_number": cbs[0] if cbs else "",
        "cb_numbers": cbs,
        "primary_pdf": primary,
        "review": review,
        "unreadable_pdf": bool(pdfs) and not (items or total_packs),
        "customer": next((r["parsed"]["customer"] for r in file_records if r["parsed"].get("customer")), ""),
        "items": items,
        "total_packs": total_packs,
        "total_m2": total_m2,
        "total_weight_kg": total_kg,
        "formats": p.get("formats") or [],
        "packs_text": _packs_text(items, total_packs, total_m2, total_kg),
    }


def _clean_filename(raw: str, idx: int, mime: str) -> str:
    name = os.path.basename((raw or "").replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f\x7f]+", "", name)
    if not name:
        ext = mimetypes.guess_extension(mime) or ".bin"
        name = f"file-{idx + 1}{ext}"
    return name[:180]


async def _parse_multipart(
    request: Request, *, require_files: bool = True
) -> tuple[dict[str, str], list[tuple[str, str, bytes]]]:
    ctype = request.headers.get("content-type") or ""
    if "multipart/form-data" not in ctype.lower():
        raise HTTPException(415, "multipart_required")
    body = await request.body()
    if not body:
        raise HTTPException(422, "empty_body")
    if len(body) > MAX_TOTAL_BYTES:
        raise HTTPException(413, "payload_too_large")

    raw_msg = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    msg = BytesParser(policy=email_policy).parsebytes(raw_msg)
    if not msg.is_multipart():
        raise HTTPException(422, "invalid_multipart")

    fields: dict[str, str] = {}
    files: list[tuple[str, str, bytes]] = []
    for part in msg.iter_parts():
        disp_name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            if not payload:
                continue
            if len(payload) > MAX_FILE_BYTES:
                raise HTTPException(413, "file_too_large")
            part_mime = (part.get_content_type() or "").lower()
            if not part_mime or part_mime == "application/octet-stream":
                guessed, _ = mimetypes.guess_type(filename)
                part_mime = guessed or ("application/pdf" if payload[:5] == b"%PDF-" else "application/octet-stream")
            if payload[:5] == b"%PDF-":
                part_mime = "application/pdf"
            files.append((_clean_filename(unquote(filename), len(files), part_mime), part_mime, payload))
            if len(files) > MAX_FILES:
                raise HTTPException(422, "too_many_files")
        elif disp_name:
            fields[disp_name] = payload.decode("utf-8", errors="replace").strip()

    if require_files and not files:
        raise HTTPException(422, "files_required")
    return fields, files


def _warehouse_workers(db, warehouse_id) -> list[UUID]:
    return [
        r["staff_id"]
        for r in db.execute(
            """SELECT DISTINCT ws.staff_id
               FROM warehouse_staff ws
               JOIN staff s ON s.id = ws.staff_id AND s.active
               JOIN staff_roles sr ON sr.staff_id = s.id AND sr.role = 'warehouse'
               WHERE ws.warehouse_id = %s""",
            (warehouse_id,),
        )
    ]


def _default_warehouse_id(db) -> UUID:
    row = db.execute("SELECT id FROM warehouses WHERE code='balashikha' LIMIT 1").fetchone()
    if not row:
        row = db.execute("SELECT id FROM warehouses ORDER BY name LIMIT 1").fetchone()
    if not row:
        raise HTTPException(422, "warehouse_missing")
    return row["id"]


_UNITS = (("pallets", "палл."), ("packs", "уп"), ("pieces", "шт"))


def _packs_review(parsed, actual=None):
    """Old uploads can have phantom packs even when the file summary is correct."""
    if parsed.get("review"):
        return parsed["review"]
    items = parsed.get("items") or []
    declared = parsed.get("total_packs") or 0
    counted = sum(line.get("packs") or 0 for line in items)
    if actual is not None and actual != declared and (items or declared):
        return f"В заказе {float(actual):g} уп., по листу {declared:g} уп."
    if items and counted != declared:
        return f"По позициям {counted:g} уп., в итоге {declared:g} уп."
    if any(not any(line.get(k) for k, _ in _UNITS) for line in items):
        return "Не распознано количество по части позиций."
    if not items and not declared and parsed.get("unreadable_pdf"):
        return "В накладной не распознано количество."
    return ""


_PACK_COUNT = """(SELECT coalesce(sum(i.quantity),0) FROM crm.order_items i
                  WHERE i.order_id=m.order_id AND i.unit='уп') AS actual_packs"""


def require_verified_packs(db, job_id):
    # The upload module is optional outside the unified company installation.
    if not db.execute("SELECT to_regclass('crm.warehouse_upload_meta') AS meta").fetchone()["meta"]:
        return
    row = db.execute(
        f"SELECT m.parsed_summary, {_PACK_COUNT} FROM crm.warehouse_upload_meta m WHERE m.job_id=%s",
        (job_id,),
    ).fetchone()
    if row and _packs_review(row["parsed_summary"] or {}, row["actual_packs"]):
        raise HTTPException(409, "warehouse_packs_review")


def _insert_items(db, order_id, merged, file_count):
    # Unknown quantities stay in the document for review, never as an invented package.
    inserted = []
    items = merged.get("items") or []
    if not items:
        items = [{"sku": merged.get("cb_number"), "name": f"Сборка по файлам ({file_count} шт.)",
                  "packs": merged.get("total_packs") or 0}]
        if not merged.get("total_packs") and not merged.get("unreadable_pdf"):
            # A photo-only task is one whole order, never one package.
            return [db.execute(
                """INSERT INTO order_items(order_id, sku, name, quantity, unit)
                   VALUES (%s, %s, %s, 1, 'заказ') RETURNING id, quantity""",
                (order_id, merged.get("cb_number") or "PHOTO", items[0]["name"]),
            ).fetchone()]
    for index, item in enumerate(items):
        sku = (item.get("sku") or f"ITEM-{index + 1}")[:64]
        name = (item.get("name") or sku)[:240]
        for key, unit in _UNITS:
            qty = item.get(key) or 0
            if qty > 0:
                inserted.append(db.execute(
                    """INSERT INTO order_items(order_id, sku, name, quantity, unit)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id, quantity""",
                    (order_id, sku, name, qty, unit),
                ).fetchone())
    return inserted


def _serialize_meta(row: dict, files: list[dict]) -> dict:
    return {
        "job_id": str(row["job_id"]),
        "order_id": str(row["order_id"]),
        "created_by": str(row["created_by"]),
        "created_by_name": row["created_by_name"],
        "cb_number": row["cb_number"],
        "customer": row["customer"],
        "comment": row["comment"],
        "parsed": row["parsed_summary"] or {},
        "packs_review": _packs_review(row["parsed_summary"] or {}, row.get("actual_packs")),
        "handoff": (
            {
                "shipment_id": str(row["handoff_shipment_id"]),
                "courier_id": str(row["handoff_courier_id"]) if row["handoff_courier_id"] else None,
                "courier_name": row["handoff_courier_name"],
                "address": row["handoff_address"],
                "unloading": row["handoff_unloading"],
                "price_rub": float(row["handoff_price_rub"]) if row["handoff_price_rub"] is not None else 0.0,
                "phone": row["handoff_phone"],
                "recipient": row["handoff_recipient"],
                "comment": row["handoff_comment"],
                "at": row["handoff_at"].isoformat() if row["handoff_at"] else None,
            }
            if row["handoff_shipment_id"]
            else None
        ),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
        "updated_by_name": row.get("updated_by_name") or "",
        "last_change": row.get("last_change") or "",
        "files": [
            {
                "id": str(f["id"]),
                "filename": f["filename"],
                "mime": f["mime"],
                "size_bytes": f["size_bytes"],
                "created_at": f["created_at"].isoformat() if f["created_at"] else None,
            }
            for f in files
        ],
    }


def _geocode_best_effort(address: str) -> tuple[float | None, float | None]:
    if os.getenv("CRM_DISABLE_GEOCODE") == "1" or not address or len(address.strip()) < 5:
        return None, None
    try:
        resp = httpx.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1, "countrycodes": "ru"},
            headers={"User-Agent": "AlmalyCRM/1.0 (+https://almaly-crm.ru)"},
            timeout=3.0,
        )
        if resp.status_code == 200:
            arr = resp.json()
            if arr and isinstance(arr, list):
                lat = float(arr[0]["lat"])
                lon = float(arr[0]["lon"])
                if -90 <= lat <= 90 and -180 <= lon <= 180:
                    return lat, lon
    except Exception:
        pass
    return None, None


def _new_files(raw_files, existing=()):
    seen = set(existing)
    records = []
    for name, mime, content in raw_files:
        digest = hashlib.sha256(content).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        records.append({
            "filename": name, "mime": mime, "size_bytes": len(content), "sha256": digest,
            "parsed": parse_uploaded_file(name, mime, content), "content": content,
        })
    return records


def _guard_duplicate(db, warehouse_id, cb, records, job_id=None):
    """Serialize simultaneous form submissions, including requests from two managers."""
    hashes = sorted({r["sha256"] for r in records if r["mime"] == "application/pdf"})
    if not hashes:
        return
    number = _cb_from_string(cb)
    for key in sorted(hashes + ([number] if number else [])):
        locked = db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                            (f"assembly:{warehouse_id}:{key}",)).fetchone()
        if not locked["ok"]:
            raise HTTPException(409, "warehouse_upload_exists")
    if db.execute(
        """SELECT 1 FROM warehouse_upload_meta m JOIN warehouse_jobs j ON j.id=m.job_id
           JOIN warehouse_upload_files f ON f.job_id=j.id AND f.mime='application/pdf'
           WHERE j.warehouse_id=%s AND j.id IS DISTINCT FROM %s::uuid
             AND j.state IN ('new','accepted','picking','packed','issue')
             AND ((%s<>'' AND m.cb_number=%s) OR f.sha256=ANY(%s)) LIMIT 1""",
        (warehouse_id, job_id, number, number, hashes),
    ).fetchone():
        raise HTTPException(409, "warehouse_upload_exists")


def _store_document(s, order_id, merged, records, previous=None):
    primary = next((r for r in records if r["sha256"] == merged["primary_pdf"]), records[0])
    key = f"upload-{uuid4().hex[:10]}"
    version = 1
    if previous:
        key = s.db.execute("SELECT document_key FROM document_versions WHERE id=%s", (previous,)).fetchone()["document_key"]
        versions = s.db.execute(
            "SELECT id,version,sha256 FROM document_versions WHERE order_id=%s AND document_key=%s ORDER BY version DESC",
            (order_id, key),
        ).fetchall()
        for row in versions:
            if row["sha256"] == primary["sha256"]:
                return row["id"]
        version = versions[0]["version"] + 1
    doc = s.db.execute(
        """INSERT INTO document_versions
           (order_id, document_key, version, kind, number_1c, storage_key, sha256, packs_text, weight_kg, parsed_lines)
           VALUES (%s, %s, %s, 'packing', %s, %s, %s, %s, %s, %s::jsonb) RETURNING id""",
        (order_id, key, version, merged["cb_number"][:64], f"upload/{order_id}/{primary['sha256'][:16]}",
         primary["sha256"], merged["packs_text"] or None, merged["total_weight_kg"] or None,
         json.dumps(merged["items"], ensure_ascii=False)),
    ).fetchone()
    if primary["mime"] == "application/pdf" and primary["size_bytes"] <= MAX_WORK_FILE_BYTES:
        s.db.execute(
            """INSERT INTO work_files(document_id, author_id, mime, content)
               VALUES (%s, %s, 'application/pdf', %s)""",
            (doc["id"], s.id, primary["content"]),
        )
    return doc["id"]


@router.post("/api/company/warehouse/upload-orders", status_code=201)
async def create_upload_order(request: Request, s: rest.User):
    """Office creates a warehouse assembly order by uploading 1+ (typically 2+) files."""
    s.require(*OFFICE)
    _ensure_tables(s.db)

    fields, raw_files = await _parse_multipart(request)

    wh_raw = fields.get("warehouse_id", "").strip()
    if wh_raw:
        try:
            warehouse_id = UUID(wh_raw)
        except ValueError:
            raise HTTPException(422, "invalid_warehouse") from None
        if not s.db.execute("SELECT 1 FROM warehouses WHERE id=%s", (warehouse_id,)).fetchone():
            raise HTTPException(404, "warehouse_not_found")
    else:
        warehouse_id = _default_warehouse_id(s.db)

    ship_raw = fields.get("ship_on", "").strip()
    if ship_raw:
        try:
            ship_on = date.fromisoformat(ship_raw)
        except ValueError:
            raise HTTPException(422, "invalid_ship_on") from None
    else:
        ship_on = _today_msk()

    comment = (fields.get("comment") or "")[:2000]

    file_records = _new_files(raw_files)
    merged = merge_parsed_files(file_records)
    _guard_duplicate(s.db, warehouse_id, merged["cb_number"], file_records)
    me_row = s.db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
    author_name = (me_row["display_name"] if me_row else "") or "Офис"

    order = s.db.execute(
        """INSERT INTO orders(coordinator_id, channel, payment_state, state)
           VALUES (%s, %s, 'unknown', 'open') RETURNING *""",
        (s.id, "Сборка"),
    ).fetchone()
    order_id = order["id"]

    cb_label = merged["cb_number"] or f"Сборка #{order['number']}"
    merged["cb_number"] = cb_label

    inserted_items = _insert_items(s.db, order_id, merged, len(file_records))

    doc_id = _store_document(s, order_id, merged, file_records)

    job = s.db.execute(
        """INSERT INTO warehouse_jobs
           (order_id, warehouse_id, document_version_id, ship_on, state, instructions)
           VALUES (%s, %s, %s, %s, 'new', %s) RETURNING *""",
        (order_id, warehouse_id, doc_id, ship_on, comment or None),
    ).fetchone()
    job_id = job["id"]

    for it in inserted_items:
        s.db.execute(
            """INSERT INTO warehouse_job_items(job_id, order_id, item_id, planned)
               VALUES (%s, %s, %s, %s)""",
            (job_id, order_id, it["id"], it["quantity"]),
        )

    meta_row = s.db.execute(
        """INSERT INTO crm.warehouse_upload_meta
           (job_id, order_id, created_by, created_by_name, cb_number, customer, comment, parsed_summary)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
           RETURNING *""",
        (
            job_id,
            order_id,
            s.id,
            author_name,
            cb_label,
            merged["customer"],
            comment,
            json.dumps(merged, ensure_ascii=False),
        ),
    ).fetchone()

    saved_files = []
    for rec in file_records:
        frow = s.db.execute(
            """INSERT INTO crm.warehouse_upload_files
               (job_id, filename, mime, size_bytes, sha256, parsed, content)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
               RETURNING id, filename, mime, size_bytes, created_at""",
            (
                job_id,
                rec["filename"],
                rec["mime"],
                rec["size_bytes"],
                rec["sha256"],
                json.dumps(rec["parsed"], ensure_ascii=False),
                rec["content"],
            ),
        ).fetchone()
        saved_files.append(frow)

    operations.log(s, "job_id", job_id, "new", comment or f"Загрузка файлов ({len(saved_files)} шт.)")
    rest.event(s, "order_id", order_id, "warehouse.created")

    for uid in _warehouse_workers(s.db, warehouse_id):
        try:
            push.notify(
                s.db,
                "warehouse.created",
                f"Новый заказ на сборку: {cb_label} ({len(saved_files)} файл.)",
                "warehouse",
                job_id,
                recipient=uid,
                queue_devices=True,
            )
        except Exception:
            LOG.warning("push notify warehouse failed for %s", uid, exc_info=True)

    return {
        "job": rest.details(s, "warehouse_jobs", job),
        "meta": _serialize_meta(meta_row, saved_files),
        "parsed": merged,
    }


@router.get("/api/company/warehouse/upload-orders")
def list_upload_orders(s: rest.User):
    s.require(*OFFICE, "warehouse")
    if not _ensure_tables(s.db, read_only=s.preview):
        return {"items": {}}

    if s.roles.intersection(OFFICE):
        meta_rows = s.db.execute(
            f"SELECT m.*, {_PACK_COUNT} FROM crm.warehouse_upload_meta m ORDER BY m.created_at DESC LIMIT 500"
        ).fetchall()
    else:
        if not s.warehouses:
            return {"items": {}}
        meta_rows = s.db.execute(
            f"""SELECT m.*, {_PACK_COUNT} FROM crm.warehouse_upload_meta m
               JOIN crm.warehouse_jobs j ON j.id = m.job_id
               WHERE j.warehouse_id = ANY(%s::uuid[])
               ORDER BY m.created_at DESC LIMIT 500""",
            (s.warehouses,),
        ).fetchall()

    if not meta_rows:
        return {"items": {}}

    job_ids = [r["job_id"] for r in meta_rows]
    files_by_job: dict[UUID, list[dict]] = {jid: [] for jid in job_ids}
    for f in s.db.execute(
        """SELECT id, job_id, filename, mime, size_bytes, created_at
           FROM crm.warehouse_upload_files
           WHERE job_id = ANY(%s::uuid[])
           ORDER BY created_at ASC, id ASC""",
        (job_ids,),
    ):
        files_by_job[f["job_id"]].append(f)

    return {
        "items": {
            str(r["job_id"]): _serialize_meta(r, files_by_job.get(r["job_id"], []))
            for r in meta_rows
        }
    }


@router.get("/api/company/warehouse/upload-files/{file_id}")
def get_upload_file(file_id: UUID, s: rest.User, download: bool = False):
    s.require(*OFFICE, "warehouse", "courier")
    if not _ensure_tables(s.db, read_only=s.preview):
        raise HTTPException(404, "file_not_found")

    row = s.db.execute(
        """SELECT f.id, f.job_id, f.filename, f.mime, f.content,
                  j.warehouse_id, j.order_id
           FROM crm.warehouse_upload_files f
           JOIN crm.warehouse_jobs j ON j.id = f.job_id
           WHERE f.id = %s""",
        (file_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "file_not_found")

    if not s.roles.intersection(OFFICE):
        allowed = False
        if "warehouse" in s.roles and row["warehouse_id"] in s.warehouses:
            allowed = True
        if "courier" in s.roles and s.db.execute(
            "SELECT 1 FROM shipments WHERE order_id=%s AND courier_id=%s LIMIT 1",
            (row["order_id"], s.id),
        ).fetchone():
            allowed = True
        if not allowed:
            raise HTTPException(403, "file_forbidden")

    disp = "attachment" if download else "inline"
    encoded_name = quote(row["filename"], safe="")
    headers = {
        "Content-Disposition": f"{disp}; filename*=UTF-8''{encoded_name}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    return Response(content=bytes(row["content"]), media_type=row["mime"], headers=headers)


@router.get("/api/company/warehouse/couriers")
def list_couriers(s: rest.User):
    s.require(*OFFICE)
    rows = s.db.execute(
        """SELECT s.id, s.display_name, s.identity_subject
           FROM staff s
           JOIN staff_roles r ON r.staff_id = s.id AND r.role = 'courier'
           WHERE s.active
           ORDER BY s.display_name ASC"""
    ).fetchall()
    return {
        "couriers": [
            {"id": str(r["id"]), "name": r["display_name"], "login": r["identity_subject"]}
            for r in rows
        ]
    }


class HandoffCourierInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    address: str = Field(min_length=3, max_length=500)
    unloading: bool = False
    price_rub: Decimal = Field(ge=0, le=10000000)
    courier_id: UUID
    phone: str = Field(default="", max_length=60)
    recipient: str = Field(default="", max_length=200)
    comment: str = Field(default="", max_length=1000)
    scheduled_on: date | None = None


@router.post("/api/company/warehouse/upload-orders/{job_id}/handoff-courier", status_code=201)
def handoff_to_courier(job_id: UUID, body: HandoffCourierInput, s: rest.User):
    """Office hands off a packed warehouse order to a selected courier."""
    s.require(*OFFICE)
    _ensure_tables(s.db)

    job = s.db.execute("SELECT * FROM warehouse_jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "job_not_found")
    from api import courier_pool
    courier_pool.prevent_duplicate(s.db,job["order_id"])
    if job["state"] not in ("packed", "shipped"):
        raise HTTPException(409, "job_not_packed")
    require_verified_packs(s.db, job_id)

    courier = s.db.execute(
        """SELECT s.id, s.display_name
           FROM staff s
           JOIN staff_roles r ON r.staff_id = s.id AND r.role = 'courier'
           WHERE s.id = %s AND s.active""",
        (body.courier_id,),
    ).fetchone()
    if not courier:
        raise HTTPException(422, "invalid_courier")

    meta = s.db.execute(
        "SELECT * FROM crm.warehouse_upload_meta WHERE job_id=%s FOR UPDATE", (job_id,)
    ).fetchone()
    doc = s.db.execute(
        "SELECT number_1c, packs_text, weight_kg FROM document_versions WHERE id=%s",
        (job["document_version_id"],),
    ).fetchone()

    parsed = (meta["parsed_summary"] if meta else None) or {}
    cb_number = (meta["cb_number"] if meta else "") or (doc["number_1c"] if doc else "") or ""
    packs_text = parsed.get("packs_text") or (doc["packs_text"] if doc else None)
    total_m2 = Decimal(str(parsed["total_m2"])) if parsed.get("total_m2") else None
    total_kg = (
        Decimal(str(parsed["total_weight_kg"]))
        if parsed.get("total_weight_kg")
        else (doc["weight_kg"] if doc else None)
    )
    recipient = body.recipient or (meta["customer"] if meta else "") or ""
    unload_label = "С разгрузкой" if body.unloading else "Без разгрузки"
    full_comment = f"{unload_label} · {body.comment}" if body.comment else unload_label
    sched = body.scheduled_on or job["ship_on"] or _today_msk()

    lat, lng = _geocode_best_effort(body.address)

    shipment = None
    if meta and meta["handoff_shipment_id"]:
        existing = s.db.execute(
            "SELECT * FROM shipments WHERE id=%s FOR UPDATE", (meta["handoff_shipment_id"],)
        ).fetchone()
        if existing and existing["state"] == "planned":
            shipment = s.db.execute(
                """UPDATE shipments
                   SET courier_id=%s, courier_locked=true, scheduled_on=%s, address=%s,
                       recipient=%s, phone=%s, cost_rub=%s, base_rub=%s,
                       lat=%s, lng=%s, comment=%s, number_1c=%s, packs_text=%s,
                       m2=%s, weight_kg=%s
                   WHERE id=%s RETURNING *""",
                (
                    courier["id"],
                    sched,
                    body.address,
                    recipient or None,
                    body.phone or None,
                    body.price_rub,
                    body.price_rub,
                    lat,
                    lng,
                    full_comment,
                    cb_number or None,
                    packs_text,
                    total_m2,
                    total_kg,
                    existing["id"],
                ),
            ).fetchone()

        if not shipment:
            raise HTTPException(409, "handoff_already_started")

    if not shipment:
        if not s.db.execute("SELECT 1 FROM order_items WHERE order_id=%s LIMIT 1", (job["order_id"],)).fetchone():
            raise HTTPException(409, "warehouse_packs_review")
        shipment = s.db.execute(
            """INSERT INTO shipments
               (order_id, method, warehouse_id, courier_id, courier_locked, scheduled_on,
                address, recipient, phone, cost_rub, base_rub, state, lat, lng,
                number_1c, packs_text, m2, weight_kg, comment)
               VALUES (%s, 'courier', %s, %s, true, %s,
                       %s, %s, %s, %s, %s, 'planned', %s, %s,
                       %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                job["order_id"],
                job["warehouse_id"],
                courier["id"],
                sched,
                body.address,
                recipient or None,
                body.phone or None,
                body.price_rub,
                body.price_rub,
                lat,
                lng,
                cb_number or None,
                packs_text,
                total_m2,
                total_kg,
                full_comment,
            ),
        ).fetchone()
        for it in s.db.execute("SELECT id, quantity FROM order_items WHERE order_id=%s", (job["order_id"],)):
            s.db.execute(
                """INSERT INTO shipment_items(shipment_id, order_id, item_id, planned)
                   VALUES (%s, %s, %s, %s)""",
                (shipment["id"], job["order_id"], it["id"], it["quantity"]),
            )

    if meta:
        meta_row = s.db.execute(
            """UPDATE crm.warehouse_upload_meta
               SET handoff_shipment_id=%s, handoff_courier_id=%s, handoff_courier_name=%s,
                   handoff_address=%s, handoff_unloading=%s, handoff_price_rub=%s,
                   handoff_phone=%s, handoff_recipient=%s, handoff_comment=%s,
                   handoff_at=now(), handoff_by=%s
               WHERE job_id=%s RETURNING *""",
            (
                shipment["id"],
                courier["id"],
                courier["display_name"],
                body.address,
                body.unloading,
                body.price_rub,
                body.phone,
                recipient,
                body.comment,
                s.id,
                job_id,
            ),
        ).fetchone()
    else:
        me_row = s.db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
        meta_row = s.db.execute(
            """INSERT INTO crm.warehouse_upload_meta
               (job_id, order_id, created_by, created_by_name, cb_number,
                handoff_shipment_id, handoff_courier_id, handoff_courier_name,
                handoff_address, handoff_unloading, handoff_price_rub,
                handoff_phone, handoff_recipient, handoff_comment, handoff_at, handoff_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s)
               RETURNING *""",
            (
                job_id,
                job["order_id"],
                s.id,
                (me_row["display_name"] if me_row else "") or "Офис",
                cb_number,
                shipment["id"],
                courier["id"],
                courier["display_name"],
                body.address,
                body.unloading,
                body.price_rub,
                body.phone,
                recipient,
                body.comment,
                s.id,
            ),
        ).fetchone()

    files = s.db.execute(
        """SELECT id, filename, mime, size_bytes, created_at
           FROM crm.warehouse_upload_files WHERE job_id=%s ORDER BY created_at ASC""",
        (job_id,),
    ).fetchall()

    operations.log(
        s,
        "job_id",
        job_id,
        "handoff_courier",
        f"Передан курьеру {courier['display_name']} · {body.address} · {unload_label} · {body.price_rub} ₽",
    )
    rest.event(s, "order_id", job["order_id"], "shipment.created")

    try:
        push.notify(
            s.db,
            "courier.assigned",
            f"Новый рейс{f' {cb_number}' if cb_number else ''}: {body.address} ({unload_label}, {body.price_rub} ₽)",
            "courier",
            shipment["id"],
            recipient=courier["id"],
            queue_devices=True,
        )
    except Exception:
        LOG.warning("push notify courier failed for %s", courier["id"], exc_info=True)

    return {
        "shipment": rest.details(s, "shipments", shipment),
        "meta": _serialize_meta(meta_row, files),
        "geocoded": bool(lat is not None and lng is not None),
    }


EDITABLE_STATES = ("new", "accepted", "picking", "packed", "issue")


def _packs_text(items: list[dict], total_packs, total_m2, total_kg) -> str:
    packs_parts = []
    for it in items[:8]:
        qty = " + ".join(f"{it[k]} {unit}" for k, unit in _UNITS if it.get(k))
        fmt = f" ({it['format']})" if it.get("format") else ""
        label = it.get("sku") or it.get("name") or "Позиция"
        packs_parts.append(" · ".join(x for x in (qty, f"{label}{fmt}") if x))
    if len(items) > 8:
        packs_parts.append(f"+ ещё {len(items) - 8}")
    totals_parts = []
    if total_packs:
        totals_parts.append(f"Всего: {total_packs} уп")
    if total_m2:
        totals_parts.append(f"{float(total_m2):.12g} м²")
    if total_kg:
        totals_parts.append(f"{float(total_kg):.12g} кг")
    packs_text = "; ".join(packs_parts)
    if totals_parts:
        packs_text = f"{packs_text} | {' · '.join(totals_parts)}" if packs_text else " · ".join(totals_parts)
    return packs_text[:1000]


def _as_dict(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _parse_remove_ids(raw: str) -> list[UUID]:
    raw = (raw or "").strip()
    if not raw:
        return []
    parts: list[str]
    if raw.startswith("["):
        try:
            data = json.loads(raw)
        except ValueError:
            raise HTTPException(422, "invalid_remove_file_ids") from None
        if not isinstance(data, list):
            raise HTTPException(422, "invalid_remove_file_ids")
        parts = [str(x) for x in data]
    else:
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    out = []
    for p in parts:
        try:
            out.append(UUID(p))
        except ValueError:
            raise HTTPException(422, "invalid_remove_file_ids") from None
    return out


def _optional_number(raw: str | None, name: str):
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    try:
        value = float(text.replace(",", ".").replace(" ", ""))
    except ValueError:
        raise HTTPException(422, f"invalid_{name}") from None
    if not 0 <= value <= 10_000_000:
        raise HTTPException(422, f"invalid_{name}")
    return value


def _parse_items_field(raw: str | None, *, existing_count=0):
    if raw is None:
        return None
    text = raw.strip()
    if text == "":
        return None
    try:
        data = json.loads(text)
    except ValueError:
        raise HTTPException(422, "invalid_items") from None
    if not isinstance(data, list) or not data or len(data) > max(80, existing_count):
        raise HTTPException(422, "invalid_items")
    items = []
    for it in data:
        if not isinstance(it, dict):
            raise HTTPException(422, "invalid_items")
        sku = str(it.get("sku") or "").strip()[:64]
        name = str(it.get("name") or sku or "Позиция").strip()[:180]
        fmt = str(it.get("format") or "").strip()[:20]
        quantities = {}
        for key, _ in _UNITS:
            qty = _optional_number(it.get(key), key) or 0
            if qty != int(qty):
                raise HTTPException(422, "invalid_items")
            quantities[key] = int(qty)
        m2 = round(_optional_number(it.get("m2"), "m2") or 0, 3)
        kg = round(_optional_number(it.get("weight_kg"), "weight_kg") or 0, 3)
        if not sku and not name:
            continue
        items.append({"sku": sku or "ПОЗИЦИЯ", "name": name, "format": fmt, **quantities, "m2": m2, "weight_kg": kg})
    return items


async def _read_edit_payload(request: Request):
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype == "application/json":
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "invalid_json") from None
        if not isinstance(body, dict):
            raise HTTPException(422, "invalid_json")
        fields = {}
        for key, value in body.items():
            if key in ("remove_file_ids", "items") and not isinstance(value, str):
                fields[key] = json.dumps(value, ensure_ascii=False)
            elif value is None:
                fields[key] = ""
            else:
                fields[key] = str(value).strip()
        return fields, []
    return await _parse_multipart(request, require_files=False)


def _warehouse_name(db, warehouse_id) -> str:
    row = db.execute("SELECT name FROM warehouses WHERE id=%s", (warehouse_id,)).fetchone()
    return (row["name"] if row else "") or "склад"


def _sync_order_items(db, job, merged: dict, file_count: int):
    """Rewrite planned lines when no shipment references them yet."""
    if db.execute(
        "SELECT 1 FROM shipment_items WHERE order_id=%s LIMIT 1", (job["order_id"],)
    ).fetchone():
        raise HTTPException(409, "shipment_items_locked")
    db.execute("DELETE FROM warehouse_job_items WHERE job_id=%s", (job["id"],))
    db.execute("DELETE FROM order_items WHERE order_id=%s", (job["order_id"],))
    inserted = _insert_items(db, job["order_id"], merged, file_count)
    picked_done = job["state"] == "packed"
    for it in inserted:
        db.execute(
            """INSERT INTO warehouse_job_items(job_id, order_id, item_id, planned, picked)
               VALUES (%s, %s, %s, %s, %s)""",
            (job["id"], job["order_id"], it["id"], it["quantity"], it["quantity"] if picked_done else 0),
        )


async def _update_upload_order(job_id: UUID, request: Request, s):
    s.require(*OFFICE)
    _ensure_tables(s.db)
    fields, raw_files = await _read_edit_payload(request)

    job = s.db.execute("SELECT * FROM warehouse_jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "job_not_found")
    meta = s.db.execute(
        "SELECT * FROM crm.warehouse_upload_meta WHERE job_id=%s FOR UPDATE", (job_id,)
    ).fetchone()
    if not meta:
        raise HTTPException(404, "upload_order_not_found")
    if job["state"] not in EDITABLE_STATES:
        raise HTTPException(409, "job_not_editable")

    current_files = s.db.execute(
        """SELECT id, filename, mime, size_bytes, sha256, parsed
           FROM crm.warehouse_upload_files WHERE job_id=%s ORDER BY created_at ASC, id ASC""",
        (job_id,),
    ).fetchall()
    by_id = {f["id"]: f for f in current_files}

    remove_ids = _parse_remove_ids(fields.get("remove_file_ids", ""))
    for fid in remove_ids:
        if fid not in by_id:
            raise HTTPException(404, "file_not_found")

    remaining_sha = {f["sha256"] for f in current_files if f["id"] not in remove_ids}
    new_records = _new_files(raw_files, remaining_sha)

    remaining_count = len(current_files) - len(set(remove_ids)) + len(new_records)
    if remaining_count < 1:
        raise HTTPException(422, "files_required")
    if remaining_count > MAX_FILES:
        raise HTTPException(422, "too_many_files")

    changes: list[str] = []
    old_wh = job["warehouse_id"]
    new_wh = old_wh
    if "warehouse_id" in fields and fields.get("warehouse_id"):
        try:
            new_wh = UUID(fields["warehouse_id"])
        except ValueError:
            raise HTTPException(422, "invalid_warehouse") from None
        if not s.db.execute("SELECT 1 FROM warehouses WHERE id=%s", (new_wh,)).fetchone():
            raise HTTPException(404, "warehouse_not_found")
        if new_wh != old_wh:
            s.db.execute("UPDATE warehouse_jobs SET warehouse_id=%s WHERE id=%s", (new_wh, job_id))
            changes.append(f"склад: {_warehouse_name(s.db, new_wh)}")

    removed_names = []
    if remove_ids:
        for fid in dict.fromkeys(remove_ids):
            removed_names.append(by_id[fid]["filename"])
        s.db.execute(
            "DELETE FROM crm.warehouse_upload_files WHERE job_id=%s AND id = ANY(%s::uuid[])",
            (job_id, list(dict.fromkeys(remove_ids))),
        )
        changes.append("удалён файл " + ", ".join(removed_names) if len(removed_names) == 1 else "удалены файлы " + ", ".join(removed_names))

    added_names = []
    for rec in new_records:
        s.db.execute(
            """INSERT INTO crm.warehouse_upload_files
               (job_id, filename, mime, size_bytes, sha256, parsed, content)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)""",
            (
                job_id,
                rec["filename"],
                rec["mime"],
                rec["size_bytes"],
                rec["sha256"],
                json.dumps(rec["parsed"], ensure_ascii=False),
                rec["content"],
            ),
        )
        added_names.append(rec["filename"])
    if added_names:
        changes.append(
            ("добавлен файл " if len(added_names) == 1 else "добавлены файлы ") + ", ".join(added_names)
        )

    parsed = dict(_as_dict(meta["parsed_summary"]))
    # Photos are supporting evidence. They never supersede office corrections.
    pdf_changed = any(r["parsed"].get("kind") == "pdf" for r in new_records) or any(
        by_id[fid]["mime"] == "application/pdf" for fid in remove_ids
    )
    manual_items = _parse_items_field(fields.get("items"), existing_count=len(parsed.get("items") or []))
    manual_packs = _optional_number(fields.get("total_packs"), "total_packs") if "total_packs" in fields else None
    manual_m2 = _optional_number(fields.get("total_m2"), "total_m2") if "total_m2" in fields else None
    manual_kg = _optional_number(fields.get("total_weight_kg"), "total_weight_kg") if "total_weight_kg" in fields else None

    recomputed = None
    if pdf_changed:
        if any(v is not None for v in (manual_items, manual_packs, manual_m2, manual_kg)):
            raise HTTPException(422, "warehouse_totals_conflict")
        stored = s.db.execute(
            """SELECT filename, mime, size_bytes, sha256, parsed, content FROM crm.warehouse_upload_files
               WHERE job_id=%s ORDER BY created_at ASC, id ASC""", (job_id,),
        ).fetchall()
        for record in stored:
            if record["mime"] == "application/pdf" and "sheet" not in record["parsed"]:
                record["parsed"] = parse_uploaded_file(record["filename"], record["mime"], bytes(record["content"]))
        recomputed = merge_parsed_files(stored)

    composition_changed = False
    if manual_items is not None:
        parsed["items"] = manual_items
        parsed["total_packs"] = sum(i["packs"] for i in manual_items)
        parsed["total_m2"] = round(sum(i["m2"] for i in manual_items), 3)
        parsed["total_weight_kg"] = round(sum(i["weight_kg"] for i in manual_items), 3)
        parsed["formats"] = sorted({i["format"] for i in manual_items if i.get("format")})
        composition_changed = True
        parsed["review"] = ""
    elif recomputed is not None:
        parsed = recomputed
        composition_changed = True

    if manual_packs is not None:
        if not manual_packs.is_integer():
            raise HTTPException(422, "invalid_total_packs")
        parsed["total_packs"] = int(manual_packs)
        composition_changed = True
    if manual_m2 is not None:
        parsed["total_m2"] = round(manual_m2, 3)
        composition_changed = True
    if manual_kg is not None:
        parsed["total_weight_kg"] = round(manual_kg, 3)
        composition_changed = True

    if composition_changed:
        if len(parsed.get("items") or []) == 1:
            if manual_m2 is not None:
                parsed["items"][0]["m2"] = parsed["total_m2"]
            if manual_kg is not None:
                parsed["items"][0]["weight_kg"] = parsed["total_weight_kg"]
        parsed["packs_text"] = _packs_text(
            parsed.get("items") or [],
            parsed.get("total_packs") or 0,
            parsed.get("total_m2") or 0,
            parsed.get("total_weight_kg") or 0,
        )
        changes.append("изменён состав")
        if manual_items is not None or manual_packs is not None or recomputed is not None:
            _sync_order_items(s.db, job, parsed, remaining_count)

    new_cb = meta["cb_number"]
    if "cb_number" in fields:
        candidate = fields.get("cb_number", "").strip()[:64]
        if candidate and candidate != new_cb:
            new_cb = candidate
            changes.append(f"номер ЦБ: {new_cb}")
    elif recomputed and recomputed.get("cb_number") and any(
        (rec["parsed"] or {}).get("kind") == "pdf" and (rec["parsed"] or {}).get("cb") for rec in new_records
    ):
        candidate = recomputed["cb_number"]
        if candidate and candidate != new_cb:
            new_cb = candidate
            changes.append(f"номер ЦБ: {new_cb}")
    parsed["cb_number"] = new_cb
    if pdf_changed or new_wh != old_wh or new_cb != meta["cb_number"]:
        _guard_duplicate(s.db, new_wh, new_cb, stored if pdf_changed else current_files, job_id)
    if pdf_changed and parsed.get("primary_pdf"):
        version_id = _store_document(s, job["order_id"], parsed, stored, job["document_version_id"])
        if version_id != job["document_version_id"]:
            s.db.execute("UPDATE warehouse_jobs SET document_version_id=%s WHERE id=%s", (version_id, job_id))

    new_customer = meta["customer"]
    if "customer" in fields:
        candidate = fields.get("customer", "").strip()[:160]
        if candidate != new_customer:
            new_customer = candidate
            changes.append("изменён клиент")
    elif recomputed and recomputed.get("customer") and not new_customer:
        new_customer = recomputed["customer"]
        changes.append("изменён клиент")
    parsed["customer"] = new_customer

    new_comment = meta["comment"]
    if "comment" in fields:
        candidate = (fields.get("comment") or "")[:2000]
        if candidate != (meta["comment"] or ""):
            new_comment = candidate
            s.db.execute(
                "UPDATE warehouse_jobs SET instructions=%s WHERE id=%s",
                (new_comment or None, job_id),
            )
            changes.append("изменён комментарий")

    if not changes:
        files = s.db.execute(
            """SELECT id, filename, mime, size_bytes, created_at
               FROM crm.warehouse_upload_files WHERE job_id=%s ORDER BY created_at ASC, id ASC""",
            (job_id,),
        ).fetchall()
        job = s.db.execute("SELECT * FROM warehouse_jobs WHERE id=%s", (job_id,)).fetchone()
        return {"job": rest.details(s, "warehouse_jobs", job), "meta": _serialize_meta(meta, files), "changed": False}

    me_row = s.db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
    editor = (me_row["display_name"] if me_row else "") or "Офис"
    summary = ", ".join(changes)
    log = meta.get("edit_log") or []
    if isinstance(log, str):
        try:
            log = json.loads(log)
        except ValueError:
            log = []
    if not isinstance(log, list):
        log = []
    log.append({"by": editor, "changes": changes, "summary": summary})
    log = log[-30:]

    meta_row = s.db.execute(
        """UPDATE crm.warehouse_upload_meta
           SET cb_number=%s, customer=%s, comment=%s, parsed_summary=%s::jsonb,
               updated_at=now(), updated_by=%s, updated_by_name=%s, last_change=%s, edit_log=%s::jsonb
           WHERE job_id=%s RETURNING *""",
        (
            new_cb,
            new_customer,
            new_comment,
            json.dumps(parsed, ensure_ascii=False),
            s.id,
            editor,
            summary,
            json.dumps(log, ensure_ascii=False),
            job_id,
        ),
    ).fetchone()

    operations.log(s, "job_id", job_id, "edited", summary)
    rest.event(s, "order_id", job["order_id"], "warehouse.updated")

    recipients: set[UUID] = set(_warehouse_workers(s.db, new_wh))
    if new_wh != old_wh:
        recipients.update(_warehouse_workers(s.db, old_wh))
    message = f"Заказ {new_cb or 'на сборку'} изменён ({editor}): {summary}"
    for uid in recipients:
        try:
            push.notify(
                s.db,
                "warehouse.updated",
                message[:500],
                "warehouse",
                job_id,
                recipient=uid,
                queue_devices=True,
            )
        except Exception:
            LOG.warning("push notify warehouse edit failed for %s", uid, exc_info=True)

    files = s.db.execute(
        """SELECT id, filename, mime, size_bytes, created_at
           FROM crm.warehouse_upload_files WHERE job_id=%s ORDER BY created_at ASC, id ASC""",
        (job_id,),
    ).fetchall()
    job = s.db.execute("SELECT * FROM warehouse_jobs WHERE id=%s", (job_id,)).fetchone()
    return {
        "job": rest.details(s, "warehouse_jobs", job),
        "meta": _serialize_meta(meta_row, files),
        "changed": True,
        "changes": changes,
    }


@router.patch("/api/company/warehouse/upload-orders/{job_id}")
async def patch_upload_order(job_id: UUID, request: Request, s: rest.User):
    """Office edits a warehouse assembly order and notifies the warehouse."""
    return await _update_upload_order(job_id, request, s)


@router.post("/api/company/warehouse/upload-orders/{job_id}/update")
async def post_update_upload_order(job_id: UUID, request: Request, s: rest.User):
    """Same edit as PATCH, for clients that send multipart updates as POST."""
    return await _update_upload_order(job_id, request, s)
