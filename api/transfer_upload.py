"""Packing-list file upload and auto-parsing for inter-warehouse transfers."""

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
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from api import access, operations, packing022, push, rest
from api.access import OFFICE

LOG = logging.getLogger("transfer_upload")
MSK = ZoneInfo("Europe/Moscow")

MAX_FILES = 12
MAX_TOTAL_FILES_PER_TRANSFER = 24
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
_RE_DOC_NUM = re.compile(
    r"(?:Перемещение|Накладная|Упаковочный\s+лист)\s*№\s*([А-ЯA-Z0-9\-–—/]{3,32})",
    re.IGNORECASE,
)
_RE_FORMAT = re.compile(r"\b(30|45|60|80|120)\s*[xх×*]\s*(45|60|80|120|160)\b", re.IGNORECASE)
_RE_SKU = re.compile(r"\b(V[A-Z]{1,4}\d{4,7}[A-Z]?|[A-Z]{2,6}\d{5,8}[A-Z]?)\b")
_RE_PACKS = re.compile(r"(\d{1,5})\s*(?:уп\.?|упак(?:ов(?:ок|ки|ка))?)\b", re.IGNORECASE)
_RE_M2 = re.compile(r"(\d[\d\s]{0,8}(?:[.,]\d{1,3})?)\s*м\s*[²2]\b", re.IGNORECASE)
_RE_KG = re.compile(r"(\d[\d\s]{0,8}(?:[.,]\d{1,3})?)\s*кг\b", re.IGNORECASE)
_RE_TOTAL_1C = re.compile(
    r"Всего\s+наименований\s+(\d+).*?упаковок\s+(\d+).*?вес\s+([\d\s]+(?:[.,]\d+)?)\s*кг",
    re.IGNORECASE | re.DOTALL,
)

router = APIRouter(tags=["transfer_upload"])


def initialize(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.transfer_upload_meta (
            transfer_id uuid PRIMARY KEY REFERENCES crm.transfers(id) ON DELETE CASCADE,
            created_by uuid NOT NULL REFERENCES crm.staff(id),
            created_by_name text NOT NULL DEFAULT '',
            cb_number text NOT NULL DEFAULT '',
            comment text NOT NULL DEFAULT '',
            parsed_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.transfer_upload_files (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            transfer_id uuid NOT NULL REFERENCES crm.transfers(id) ON DELETE CASCADE,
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
        """CREATE INDEX IF NOT EXISTS transfer_upload_files_transfer_idx
           ON crm.transfer_upload_files(transfer_id, created_at)"""
    )


def _tables_ready(db):
    return db.execute(
        """SELECT to_regclass('crm.transfer_upload_meta') IS NOT NULL
              AND to_regclass('crm.transfer_upload_files') IS NOT NULL AS ok"""
    ).fetchone()["ok"]


def _ensure_tables(db):
    if not _tables_ready(db):
        initialize(db)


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
    if re.match(r"^VH[FPJ]60", up):
        return "60×60"
    if re.match(r"^VH[FPJ](?:612|12)", up):
        return "60×120"
    if re.match(r"^VH[FPJ]80", up):
        return "80×80"
    return ""


def _cb_from_string(text: str) -> str:
    if not text:
        return ""
    m = _RE_UU_CB.search(text)
    if m:
        return f"УУ ЦБ-{m.group(1)}"
    m = _RE_CB.search(text)
    if m:
        return f"ЦБ-{m.group(1)}"
    m = _RE_DOC_NUM.search(text)
    if m:
        return m.group(1).strip()
    return ""


def _extract_pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts = []
        for page in reader.pages[:8]:
            txt = page.extract_text() or ""
            if txt:
                parts.append(txt)
        return "\n".join(parts)
    except Exception:
        return ""


def _extract_fallback_items(text: str) -> tuple[list[dict], int, float, float]:
    items: list[dict] = []
    seen_skus: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = " ".join(raw_line.split())
        if len(line) < 4:
            continue
        sku_m = _RE_SKU.search(line)
        fmt = _detect_format(line, sku_m.group(1) if sku_m else "")
        packs_m = _RE_PACKS.search(line)
        m2_m = _RE_M2.search(line)
        kg_m = _RE_KG.search(line)
        if not (sku_m or (fmt and (packs_m or m2_m))):
            continue
        sku = sku_m.group(1).upper() if sku_m else f"TILE-{len(items) + 1}"
        if sku in seen_skus and not packs_m:
            continue
        seen_skus.add(sku)
        packs = int(packs_m.group(1)) if packs_m else 0
        m2 = round(_num(m2_m.group(1)), 2) if m2_m else 0.0
        kg = round(_num(kg_m.group(1)), 2) if kg_m else 0.0
        if fmt in FORMAT_SPECS:
            per_m2, per_kg = FORMAT_SPECS[fmt]
            if not m2 and packs:
                m2 = round(packs * per_m2, 2)
            if not kg and packs:
                kg = round(packs * per_kg, 2)
            if not packs and m2:
                packs = max(1, round(m2 / per_m2))
        items.append(
            {
                "sku": sku,
                "name": line[:160],
                "format": fmt,
                "packs": packs,
                "m2": m2,
                "weight_kg": kg,
            }
        )
        if len(items) >= 40:
            break

    total_packs = sum(i["packs"] for i in items)
    total_m2 = round(sum(i["m2"] for i in items), 2)
    total_kg = round(sum(i["weight_kg"] for i in items), 2)

    tot_1c = _RE_TOTAL_1C.search(text or "")
    if tot_1c:
        if not total_packs:
            total_packs = int(tot_1c.group(2))
        if not total_kg:
            total_kg = round(_num(tot_1c.group(3)), 2)
    else:
        if not total_packs:
            pm = _RE_PACKS.findall(text or "")
            if pm:
                total_packs = max(int(x) for x in pm)
        if not total_m2:
            mm = _RE_M2.findall(text or "")
            if mm:
                total_m2 = round(max(_num(x) for x in mm), 2)
        if not total_kg:
            km = _RE_KG.findall(text or "")
            if km:
                total_kg = round(max(_num(x) for x in km), 2)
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
            "items": [],
            "total_packs": 0,
            "total_m2": 0.0,
            "total_weight_kg": 0.0,
            "formats": [],
        }

    p022 = {}
    if len(data) <= MAX_WORK_FILE_BYTES:
        try:
            p022 = packing022.parse(data) or {}
        except Exception:
            p022 = {}

    raw_text = _extract_pdf_text(data)
    cb = (p022.get("cb") or _cb_from_string(raw_text) or cb_name).strip()
    items: list[dict] = []

    if p022.get("items"):
        for it in p022["items"]:
            name = str(it.get("name") or "").strip()
            sku_m = _RE_SKU.search(name)
            sku = sku_m.group(1).upper() if sku_m else name.split(" ")[0][:40]
            packs = int(it.get("packs") or 0)
            kg = round(_num(it.get("kg")), 2)
            fmt = _detect_format(name, sku)
            m2 = 0.0
            if fmt in FORMAT_SPECS and packs:
                m2 = round(packs * FORMAT_SPECS[fmt][0], 2)
            items.append(
                {
                    "sku": sku or "ПОЗИЦИЯ",
                    "name": name[:180],
                    "format": fmt,
                    "packs": packs,
                    "m2": m2,
                    "weight_kg": kg,
                }
            )
        total_packs = int(p022.get("count") or sum(i["packs"] for i in items))
        total_kg = round(_num(p022.get("kg")) or sum(i["weight_kg"] for i in items), 2)
        total_m2 = round(sum(i["m2"] for i in items), 2)
    else:
        items, total_packs, total_m2, total_kg = _extract_fallback_items(raw_text)

    formats = sorted({i["format"] for i in items if i.get("format")})
    return {
        "kind": "pdf",
        "cb": cb,
        "items": items,
        "total_packs": total_packs,
        "total_m2": total_m2,
        "total_weight_kg": total_kg,
        "formats": formats,
    }


def merge_parsed_files(file_records: list[dict]) -> dict:
    cbs: list[str] = []
    items: list[dict] = []
    total_packs = 0
    total_m2 = 0.0
    total_kg = 0.0
    formats: set[str] = set()
    seen_sha: set[str] = set()

    for rec in file_records:
        p = rec.get("parsed") or {}
        if p.get("cb") and p["cb"] not in cbs:
            cbs.append(p["cb"])
        sha = rec.get("sha256") or ""
        if sha and sha in seen_sha:
            continue
        if sha:
            seen_sha.add(sha)
        items.extend(p.get("items") or [])
        total_packs += int(p.get("total_packs") or 0)
        total_m2 = round(total_m2 + float(p.get("total_m2") or 0.0), 2)
        total_kg = round(total_kg + float(p.get("total_weight_kg") or 0.0), 2)
        for f in p.get("formats") or []:
            formats.add(f)

    packs_parts = []
    for it in items[:8]:
        qty = f"{it['packs']} уп" if it.get("packs") else ""
        fmt = f" ({it['format']})" if it.get("format") else ""
        label = it.get("sku") or it.get("name") or "Позиция"
        packs_parts.append(" · ".join(x for x in (qty, f"{label}{fmt}") if x))
    if len(items) > 8:
        packs_parts.append(f"+ ещё {len(items) - 8}")
    totals_parts = []
    if total_packs:
        totals_parts.append(f"Всего: {total_packs} уп")
    if total_m2:
        totals_parts.append(f"{total_m2:g} м²")
    if total_kg:
        totals_parts.append(f"{total_kg:g} кг")
    packs_text = "; ".join(packs_parts)
    if totals_parts:
        packs_text = (
            f"{packs_text} | {' · '.join(totals_parts)}"
            if packs_text
            else " · ".join(totals_parts)
        )

    return {
        "cb_number": cbs[0] if cbs else "",
        "cb_numbers": cbs,
        "items": items,
        "total_packs": total_packs,
        "total_m2": total_m2,
        "total_weight_kg": total_kg,
        "formats": sorted(formats),
        "packs_text": packs_text[:1000],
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
            guessed, _ = mimetypes.guess_type(filename)
            if payload[:5] == b"%PDF-":
                part_mime = "application/pdf"
            elif payload[:8] == b"\x89PNG\r\n\x1a\n":
                part_mime = "image/png"
            elif payload[:3] == b"\xff\xd8\xff":
                part_mime = "image/jpeg"
            elif not part_mime or part_mime == "application/octet-stream":
                part_mime = guessed or "application/octet-stream"
            clean = _clean_filename(filename, len(files), part_mime)
            files.append((clean, part_mime, payload))
        elif disp_name:
            fields[disp_name] = payload.decode("utf-8", errors="replace").strip()

    if require_files and not files:
        raise HTTPException(422, "files_required")
    if len(files) > MAX_FILES:
        raise HTTPException(422, "too_many_files")
    return fields, files


def _resolve_warehouse(db, raw: str, field_name: str) -> dict:
    val = (raw or "").strip()
    if not val:
        raise HTTPException(422, f"{field_name}_required")
    try:
        wh_id = UUID(val)
        row = db.execute("SELECT id, code, name FROM warehouses WHERE id=%s", (wh_id,)).fetchone()
    except ValueError:
        row = db.execute(
            "SELECT id, code, name FROM warehouses WHERE lower(code)=lower(%s) OR lower(name)=lower(%s) LIMIT 1",
            (val, val),
        ).fetchone()
    if not row:
        raise HTTPException(404, f"{field_name}_not_found")
    return row


def _warehouse_workers(db, warehouse_id) -> list[UUID]:
    rows = db.execute(
        """SELECT w.staff_id FROM warehouse_staff w
           JOIN staff_roles r USING(staff_id)
           JOIN staff a ON a.id=w.staff_id
           WHERE w.warehouse_id=%s AND r.role='warehouse' AND a.active
           ORDER BY a.display_name, w.staff_id""",
        (warehouse_id,),
    ).fetchall()
    return [r["staff_id"] for r in rows]


def _resolve_owner(db, raw: str, warehouse_id: UUID) -> UUID | None:
    workers = _warehouse_workers(db, warehouse_id)
    val = (raw or "").strip()
    if not val:
        return workers[0] if workers else None
    try:
        uid = UUID(val)
    except ValueError:
        raise HTTPException(422, "invalid_warehouse_assignment") from None
    if uid not in workers:
        raise HTTPException(422, "invalid_warehouse_assignment")
    return uid


def _serialize_meta(row: dict, files: list[dict]) -> dict:
    summary = row.get("parsed_summary") or {}
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except Exception:
            summary = {}
    return {
        "transfer_id": str(row["transfer_id"]),
        "created_by": str(row["created_by"]),
        "created_by_name": row.get("created_by_name") or "",
        "cb_number": row.get("cb_number") or summary.get("cb_number") or "",
        "comment": row.get("comment") or "",
        "parsed": {
            "cb_number": summary.get("cb_number") or row.get("cb_number") or "",
            "cb_numbers": summary.get("cb_numbers") or [],
            "items": summary.get("items") or [],
            "total_packs": int(summary.get("total_packs") or 0),
            "total_m2": float(summary.get("total_m2") or 0.0),
            "total_weight_kg": float(summary.get("total_weight_kg") or 0.0),
            "formats": summary.get("formats") or [],
            "packs_text": summary.get("packs_text") or "",
        },
        "files": [
            {
                "id": str(f["id"]),
                "filename": f["filename"],
                "mime": f["mime"],
                "size_bytes": int(f["size_bytes"]),
                "url": f"/api/company/transfers/upload-files/{f['id']}",
                "download_url": f"/api/company/transfers/upload-files/{f['id']}?download=1",
                "created_at": f["created_at"].isoformat() if f.get("created_at") else None,
            }
            for f in files
        ],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


def _save_work_file_best_effort(db, transfer_id: UUID, author_id: UUID, file_records: list[dict]):
    """Mirror primary PDF or image into crm.work_files so native file lists also show it."""
    allowed = ("application/pdf", "image/jpeg", "image/png")
    candidate = next(
        (f for f in file_records if f["mime"] == "application/pdf" and f["size_bytes"] <= MAX_WORK_FILE_BYTES),
        None,
    ) or next(
        (f for f in file_records if f["mime"] in allowed and f["size_bytes"] <= MAX_WORK_FILE_BYTES),
        None,
    )
    if not candidate:
        return
    try:
        db.execute(
            """INSERT INTO work_files(transfer_id, author_id, mime, content)
               VALUES (%s, %s, %s, %s)""",
            (transfer_id, author_id, candidate["mime"], candidate["content"]),
        )
    except Exception:
        LOG.warning("transfer_upload: work_files mirror skipped", exc_info=True)


def _notify_transfer_best_effort(
    db, transfer_id: UUID, origin: dict, dest: dict, cb_label: str, actor_id: UUID
):
    try:
        recipients: set[UUID] = set(_warehouse_workers(db, origin["id"])) | set(
            _warehouse_workers(db, dest["id"])
        )
        recipients.add(actor_id)
        for r in db.execute(
            "SELECT staff_id FROM staff_roles WHERE role IN ('director','operations')"
        ):
            recipients.add(r["staff_id"])
        title = f"Новое перемещение: {origin['name']} → {dest['name']}"
        if cb_label:
            title = f"{title} · {cb_label}"
        for uid in recipients:
            push.notify(
                db,
                "transfer.planned",
                title[:140],
                "moves",
                transfer_id,
                recipient=uid,
            )
    except Exception:
        LOG.warning("transfer_upload: push notify failed", exc_info=True)


@router.post("/api/company/transfers/upload", status_code=201)
async def create_transfer_from_upload(request: Request, s: rest.User):
    """Office creates an inter-warehouse transfer by uploading 1+ packing-list files."""
    s.require(*OFFICE)
    _ensure_tables(s.db)

    fields, raw_files = await _parse_multipart(request, require_files=True)

    origin = _resolve_warehouse(
        s.db, fields.get("from_warehouse") or fields.get("origin_id") or "", "from_warehouse"
    )
    dest = _resolve_warehouse(
        s.db, fields.get("to_warehouse") or fields.get("destination_id") or "", "to_warehouse"
    )
    if origin["id"] == dest["id"]:
        raise HTTPException(422, "same_warehouse")

    origin_owner = _resolve_owner(s.db, fields.get("origin_owner") or "", origin["id"])
    dest_owner = _resolve_owner(s.db, fields.get("destination_owner") or "", dest["id"])

    sched_raw = (fields.get("scheduled_on") or "").strip()
    if sched_raw:
        try:
            scheduled_on = date.fromisoformat(sched_raw)
        except ValueError:
            raise HTTPException(422, "invalid_scheduled_on") from None
    else:
        scheduled_on = _today_msk()

    comment = (fields.get("comment") or "")[:2000]
    custom_ref = (fields.get("document_ref") or "").strip()[:120]

    file_records = []
    for fname, fmime, fbytes in raw_files:
        sha = hashlib.sha256(fbytes).hexdigest()
        parsed = parse_uploaded_file(fname, fmime, fbytes)
        file_records.append(
            {
                "filename": fname,
                "mime": fmime,
                "size_bytes": len(fbytes),
                "sha256": sha,
                "parsed": parsed,
                "content": fbytes,
            }
        )

    merged = merge_parsed_files(file_records)
    me_row = s.db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
    author_name = (me_row["display_name"] if me_row else "") or "Офис"

    cb_label = custom_ref or merged["cb_number"] or f"Перемещение {scheduled_on.strftime('%d.%m.%Y')}"
    if not merged["cb_number"] and custom_ref:
        merged["cb_number"] = custom_ref

    transfer = s.db.execute(
        """INSERT INTO transfers
           (origin_id, destination_id, origin_owner, destination_owner, scheduled_on, document_ref, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           RETURNING *""",
        (
            origin["id"],
            dest["id"],
            origin_owner,
            dest_owner,
            scheduled_on,
            cb_label[:120],
            s.id,
        ),
    ).fetchone()
    transfer_id = transfer["id"]

    if merged["items"]:
        for idx, it in enumerate(merged["items"]):
            qty = Decimal(str(it["packs"])) if it.get("packs") and it["packs"] > 0 else Decimal("1")
            sku = (it.get("sku") or f"ITEM-{idx + 1}")[:64]
            name = (it.get("name") or sku)[:240]
            s.db.execute(
                """INSERT INTO transfer_items(transfer_id, sku, name, unit, quantity)
                   VALUES (%s, %s, %s, 'уп', %s)""",
                (transfer_id, sku, name, qty),
            )
    else:
        qty = Decimal(str(merged["total_packs"])) if merged["total_packs"] > 0 else Decimal("1")
        s.db.execute(
            """INSERT INTO transfer_items(transfer_id, sku, name, unit, quantity)
               VALUES (%s, %s, %s, 'уп', %s)""",
            (
                transfer_id,
                cb_label[:64],
                f"Перемещение по накладным ({len(file_records)} шт.)",
                qty,
            ),
        )

    meta_row = s.db.execute(
        """INSERT INTO crm.transfer_upload_meta
           (transfer_id, created_by, created_by_name, cb_number, comment, parsed_summary)
           VALUES (%s, %s, %s, %s, %s, %s::jsonb)
           RETURNING *""",
        (
            transfer_id,
            s.id,
            author_name,
            merged["cb_number"][:80],
            comment,
            json.dumps(merged, ensure_ascii=False),
        ),
    ).fetchone()

    saved_files = []
    for rec in file_records:
        frow = s.db.execute(
            """INSERT INTO crm.transfer_upload_files
               (transfer_id, filename, mime, size_bytes, sha256, parsed, content)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
               RETURNING id, transfer_id, filename, mime, size_bytes, sha256, parsed, created_at""",
            (
                transfer_id,
                rec["filename"],
                rec["mime"],
                rec["size_bytes"],
                rec["sha256"],
                json.dumps(rec["parsed"], ensure_ascii=False),
                rec["content"],
            ),
        ).fetchone()
        saved_files.append(frow)

    _save_work_file_best_effort(s.db, transfer_id, s.id, file_records)
    operations.log(s, "transfer_id", transfer_id, "planned", comment or None)
    access.event(s, "transfer_id", transfer_id, "transfer.planned")
    _notify_transfer_best_effort(s.db, transfer_id, origin, dest, cb_label, s.id)

    movement = operations.movement(s, transfer)
    return {
        "transfer": operations.Movement.model_validate(movement).model_dump(mode="json"),
        "meta": _serialize_meta(meta_row, saved_files),
    }


@router.post("/api/company/transfers/{transfer_id}/files", status_code=201)
async def attach_transfer_files(transfer_id: UUID, request: Request, s: rest.User):
    """Attach additional packing-list files to an existing transfer."""
    s.require(*OFFICE, "warehouse")
    _ensure_tables(s.db)

    transfer = access.get(s, "transfers", transfer_id)
    _, raw_files = await _parse_multipart(request, require_files=True)

    existing_cnt = s.db.execute(
        "SELECT count(*) AS cnt FROM crm.transfer_upload_files WHERE transfer_id=%s",
        (transfer_id,),
    ).fetchone()["cnt"]
    if existing_cnt + len(raw_files) > MAX_TOTAL_FILES_PER_TRANSFER:
        raise HTTPException(422, "too_many_files")

    new_records = []
    for fname, fmime, fbytes in raw_files:
        sha = hashlib.sha256(fbytes).hexdigest()
        parsed = parse_uploaded_file(fname, fmime, fbytes)
        new_records.append(
            {
                "filename": fname,
                "mime": fmime,
                "size_bytes": len(fbytes),
                "sha256": sha,
                "parsed": parsed,
                "content": fbytes,
            }
        )
        s.db.execute(
            """INSERT INTO crm.transfer_upload_files
               (transfer_id, filename, mime, size_bytes, sha256, parsed, content)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)""",
            (
                transfer_id,
                fname,
                fmime,
                len(fbytes),
                sha,
                json.dumps(parsed, ensure_ascii=False),
                fbytes,
            ),
        )

    _save_work_file_best_effort(s.db, transfer_id, s.id, new_records)

    all_files = s.db.execute(
        """SELECT id, transfer_id, filename, mime, size_bytes, sha256, parsed, created_at
           FROM crm.transfer_upload_files
           WHERE transfer_id=%s
           ORDER BY created_at, id""",
        (transfer_id,),
    ).fetchall()

    merged = merge_parsed_files(all_files)
    me_row = s.db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
    author_name = (me_row["display_name"] if me_row else "") or "Сотрудник"

    existing_meta = s.db.execute(
        "SELECT * FROM crm.transfer_upload_meta WHERE transfer_id=%s", (transfer_id,)
    ).fetchone()
    cb_val = (
        merged["cb_number"]
        or (existing_meta["cb_number"] if existing_meta else "")
        or (transfer.get("document_ref") or "")
    )

    if existing_meta:
        meta_row = s.db.execute(
            """UPDATE crm.transfer_upload_meta
               SET cb_number=%s, parsed_summary=%s::jsonb
               WHERE transfer_id=%s
               RETURNING *""",
            (cb_val[:80], json.dumps(merged, ensure_ascii=False), transfer_id),
        ).fetchone()
    else:
        meta_row = s.db.execute(
            """INSERT INTO crm.transfer_upload_meta
               (transfer_id, created_by, created_by_name, cb_number, comment, parsed_summary)
               VALUES (%s, %s, %s, %s, '', %s::jsonb)
               RETURNING *""",
            (transfer_id, s.id, author_name, cb_val[:80], json.dumps(merged, ensure_ascii=False)),
        ).fetchone()

    operations.log(
        s, "transfer_id", transfer_id, "files_added", f"Добавлено файлов: {len(new_records)}"
    )
    return {
        "transfer_id": str(transfer_id),
        "meta": _serialize_meta(meta_row, all_files),
    }


@router.get("/api/company/transfers/upload-meta")
def list_transfer_upload_meta(s: rest.User):
    """Return parsed packing-list metadata & file lists for transfers visible to the caller."""
    s.require(*OFFICE, "warehouse")
    if not _tables_ready(s.db):
        return {"items": {}}

    where = access.scope("transfers", s)
    metas = s.db.execute(
        f"""SELECT m.*
            FROM crm.transfer_upload_meta m
            JOIN crm.transfers r ON r.id = m.transfer_id
            WHERE {where}
            ORDER BY m.created_at DESC
            LIMIT 250""",
        dict(me=s.id, warehouses=s.warehouses),
    ).fetchall()

    if not metas:
        return {"items": {}}

    tids = [m["transfer_id"] for m in metas]
    files = s.db.execute(
        """SELECT id, transfer_id, filename, mime, size_bytes, created_at
           FROM crm.transfer_upload_files
           WHERE transfer_id = ANY(%s)
           ORDER BY created_at, id""",
        (tids,),
    ).fetchall()
    by_tid: dict[UUID, list[dict]] = {}
    for f in files:
        by_tid.setdefault(f["transfer_id"], []).append(f)

    return {
        "items": {
            str(m["transfer_id"]): _serialize_meta(m, by_tid.get(m["transfer_id"], []))
            for m in metas
        }
    }


@router.get("/api/company/transfers/upload-files/{file_id}")
def get_transfer_upload_file(file_id: UUID, s: rest.User, download: bool = False):
    """Serve an uploaded transfer packing-list file inline or as a download."""
    s.require(*OFFICE, "warehouse")
    if not _tables_ready(s.db):
        raise HTTPException(404, "file_not_found")

    row = s.db.execute(
        """SELECT id, transfer_id, filename, mime, content
           FROM crm.transfer_upload_files
           WHERE id=%s""",
        (file_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "file_not_found")

    access.get(s, "transfers", row["transfer_id"])

    disp = "attachment" if download else "inline"
    safe_ascii = re.sub(r"[^A-Za-z0-9._-]+", "_", row["filename"]) or "file"
    encoded = quote(row["filename"], safe="")
    headers = {
        "Content-Disposition": f"{disp}; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}",
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=bytes(row["content"]), media_type=row["mime"], headers=headers)
