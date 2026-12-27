"""027: Automatic Balashikha warehouse dispatch for marketplace orders with CB + 1-step coordinator PDF task."""

import hashlib
import logging
import re
from datetime import date
from decimal import Decimal
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api import operations, packing022, push, rest, sources020
from api.access import LEADS, OFFICE
from scripts import pdf020
from scripts.access019 import DRIVER
from scripts.logistics024 import invoice, source_key

LOG = logging.getLogger("warehouse027")
router = APIRouter()
MARKETPLACES = ("Ozon", "Яндекс Маркет")
PRE_SHIP = ("new", "accepted", "picking", "packed", "issue")


def initialize(db):
    db.execute("""DO $upgrade$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='crm' AND c.relname='warehouse_jobs') THEN
            ALTER TABLE crm.warehouse_jobs DROP CONSTRAINT IF EXISTS warehouse_jobs_state_check;
            ALTER TABLE crm.warehouse_jobs ADD CONSTRAINT warehouse_jobs_state_check
              CHECK (state IN ('new','accepted','picking','packed','shipped','issue','cancelled','returned'));
        END IF;
    END $upgrade$""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.user_notes (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        staff_id uuid NOT NULL REFERENCES crm.staff(id) ON DELETE CASCADE,
        title text NOT NULL DEFAULT '' CHECK (char_length(title) <= 200),
        body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 8000),
        pinned boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now())""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS user_notes_owner ON crm.user_notes(staff_id, pinned DESC, updated_at DESC, id DESC)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS crm.warehouse_boot027 (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton))""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.marketplace_warehouse027 (
        board_key text PRIMARY KEY,
        order_id uuid NOT NULL REFERENCES crm.orders(id),
        job_id uuid NOT NULL REFERENCES crm.warehouse_jobs(id),
        doc_sha text NOT NULL DEFAULT '',
        courier_notified_id uuid REFERENCES crm.staff(id),
        created_at timestamptz NOT NULL DEFAULT now())""")


    from api import courier_pool
    courier_pool.initialize(db)


def _balashikha(db):
    row = db.execute(
        "SELECT id FROM warehouses WHERE code='balashikha' LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def _warehouse_workers(db, warehouse_id):
    return [
        r["id"]
        for r in db.execute(
            """SELECT DISTINCT s.id FROM staff s
               JOIN staff_roles r ON r.staff_id=s.id AND r.role='warehouse'
               JOIN warehouse_staff w ON w.staff_id=s.id AND w.warehouse_id=%s
               WHERE s.active""",
            (warehouse_id,),
        )
    ]


def _default_coordinator(db, channel):
    preferred = ["yunus"] if channel in MARKETPLACES else ["coordinator", "office"]
    row = db.execute(
        """SELECT s.id FROM staff s JOIN staff_roles r ON r.staff_id=s.id
           WHERE s.active AND s.identity_subject = ANY(%s::text[])
           ORDER BY array_position(%s::text[], s.identity_subject) LIMIT 1""",
        (preferred, preferred),
    ).fetchone()
    if row:
        return row["id"]
    fallback = db.execute(
        """SELECT s.id FROM staff s JOIN staff_roles r ON r.staff_id=s.id
           WHERE s.active AND r.role IN ('director','operations','coordinator')
           ORDER BY CASE r.role WHEN 'coordinator' THEN 0 WHEN 'operations' THEN 1 ELSE 2 END LIMIT 1"""
    ).fetchone()
    return fallback["id"] if fallback else None


def _courier_by_name(db, driver_name):
    if not driver_name:
        return None
    subjects = [k for k, v in DRIVER.items() if v == driver_name]
    if not subjects:
        return None
    row = db.execute(
        """SELECT s.id FROM staff s JOIN staff_roles r ON r.staff_id=s.id
           WHERE s.active AND r.role='courier' AND s.identity_subject = ANY(%s::text[])
           LIMIT 1""",
        (subjects,),
    ).fetchone()
    return row["id"] if row else None


def _pdf_blob(db, row):
    if row.get("doc"):
        try:
            blob = pdf020.read(db, row)
            if blob and blob.startswith(b"%PDF-"):
                return blob, hashlib.sha256(blob).hexdigest()
        except Exception:
            pass
    if db.execute("SELECT to_regclass('crm.max_bot_pdfs') AS reg").fetchone()["reg"]:
        mb = db.execute(
            "SELECT data, sha256 FROM crm.max_bot_pdfs WHERE channel=%s AND number=%s",
            (row["channel"], row["number"]),
        ).fetchone()
        if mb and mb["data"]:
            return bytes(mb["data"]), mb["sha256"]
    return None, None


def _row_cb(row):
    for cand in (row.get("cb"), row.get("inferredCb")):
        val = str(cand or "").strip()
        if val and invoice(val):
            return val
    return ""


def _parse_ship_date(raw):
    text = str(raw or "").strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    if len(text) == 10 and text[2] == "." and text[5] == ".":
        try:
            return date.fromisoformat(f"{text[6:10]}-{text[3:5]}-{text[0:2]}")
        except ValueError:
            pass
    return date.today()


def _ensure_order_for_row(db, row, coordinator_id):
    identity = source_key(row)
    db.execute("SELECT board_key FROM logistics_orders024 WHERE board_key=%s FOR UPDATE",(row["id"],))
    link = db.execute(
        "SELECT order_id FROM order_links WHERE (source,account_key,external_id)=(%s,%s,%s)",
        identity,
    ).fetchone()
    if link:
        return link["order_id"]
    order = db.execute(
        """INSERT INTO orders (channel, coordinator_id, state)
           VALUES (%s, %s, 'open') RETURNING id""",
        (row["channel"], coordinator_id),
    ).fetchone()
    oid = order["id"]
    items = row.get("items") or []
    inserted = 0
    for it in items:
        qty = it.get("qty") or it.get("quantity") or 1
        try:
            q = Decimal(str(qty))
            if q <= 0:
                q = Decimal("1")
        except Exception:
            q = Decimal("1")
        sku = str(it.get("offer") or it.get("art") or row["number"]).strip()[:200] or row["number"]
        name = str(it.get("name") or sku).strip()[:500] or sku
        db.execute(
            """INSERT INTO order_items (order_id, sku, name, unit, quantity, unit_price)
               VALUES (%s, %s, %s, 'уп.', %s, NULL)""",
            (oid, sku, name, q),
        )
        inserted += 1
    if not inserted:
        db.execute(
            """INSERT INTO order_items (order_id, sku, name, unit, quantity, unit_price)
               VALUES (%s, %s, %s, 'уп.', 1, NULL)""",
            (oid, row["number"], str(row.get("desc") or row["number"])[:500]),
        )
    db.execute(
        "INSERT INTO order_links (source, account_key, external_id, order_id) VALUES (%s, %s, %s, %s)",
        (*identity, oid),
    )
    return oid


def _safe_weight(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float, Decimal)):
        d = Decimal(str(raw))
        return d if d >= 0 else None
    text = str(raw).replace(",", ".").strip()
    m = re.search(r"\d+(?:\.\d+)?", text)
    if not m:
        return None
    try:
        d = Decimal(m.group(0))
        return d if d >= 0 else None
    except Exception:
        return None


def _create_packing_doc(db, order_id, cb, blob, sha, author_id, packs_text=None, weight_kg=None):
    effective_sha = sha or hashlib.sha256(f"cb:{order_id}:{cb}".encode()).hexdigest()
    clean_weight = _safe_weight(weight_kg)
    clean_packs = str(packs_text).strip()[:200] if packs_text not in (None, "") else None
    ver_row = db.execute(
        """SELECT coalesce(max(version), 0) + 1 AS v
           FROM document_versions WHERE order_id=%s AND document_key=%s""",
        (order_id, cb),
    ).fetchone()
    existing_same = db.execute(
        """SELECT id FROM document_versions
           WHERE order_id=%s AND document_key=%s AND sha256=%s LIMIT 1""",
        (order_id, cb, effective_sha),
    ).fetchone()
    if existing_same:
        doc_id = existing_same["id"]
    else:
        doc_row = db.execute(
            """INSERT INTO document_versions
               (order_id, document_key, version, kind, number_1c, sha256, storage_key, packs_text, weight_kg)
               VALUES (%s, %s, %s, 'packing', %s, %s, %s, %s, %s)
               RETURNING id""",
            (
                order_id,
                cb,
                ver_row["v"],
                cb,
                effective_sha,
                f"docs/{order_id}/{cb}-v{ver_row['v']}.pdf",
                clean_packs,
                clean_weight,
            ),
        ).fetchone()
        doc_id = doc_row["id"]
    if blob:
        has_file = db.execute(
            "SELECT 1 FROM work_files WHERE document_id=%s LIMIT 1",
            (doc_id,),
        ).fetchone()
        if not has_file:
            db.execute(
                """INSERT INTO work_files (document_id, author_id, mime, content)
                   VALUES (%s, %s, 'application/pdf', %s)""",
                (doc_id, author_id, blob),
            )
    return doc_id


def sync_marketplace_warehouse(db, data, *, initial=False):
    """Auto-dispatch Ozon/YM orders with a CB invoice to Balashikha and notify ONLY the assigned courier."""
    if not db.execute("SELECT to_regclass('crm.marketplace_warehouse027') AS reg").fetchone()["reg"]:
        return
    from api import courier_pool
    pool = courier_pool.enabled()
    balashikha_id = _balashikha(db)
    if not balashikha_id:
        return
    first = db.execute(
        "INSERT INTO crm.warehouse_boot027 DEFAULT VALUES ON CONFLICT DO NOTHING RETURNING singleton"
    ).fetchone()
    initial = initial or bool(first)
    workers = _warehouse_workers(db, balashikha_id)

    if pool:
        # Keep document swaps, claims, packing and ownership changes in the same lock order.
        db.execute("SELECT pg_advisory_xact_lock(27012102)")
        tracked_keys = {j["board_key"] for j in db.execute("SELECT board_key FROM marketplace_warehouse027")}
    for row in data.get("rows") or []:
        if row.get("channel") not in MARKETPLACES or row.get("fbs"):
            continue
        cb = _row_cb(row)
        key = row["id"]
        meta = data.get("exchange_versions", {}).get(row["number"], {})
        if pool:
            if key not in tracked_keys and (not row.get("active") or not cb or not row.get("doc")):
                continue
        elif not cb:
            continue
        tracked = db.execute(
            "SELECT * FROM crm.marketplace_warehouse027 WHERE board_key=%s FOR UPDATE",
            (key,),
        ).fetchone()
        market_state = row.get("market") or ""
        if pool and market_state not in ("cancelled","returned","partially_returned"):
            if (not cb or not row.get("doc") or row.get("invoiceReview") or row.get("different")
                    or meta.get("blocked") or row.get("source") == "ozon_remi"):
                continue
            if not tracked and (not row.get("delivery") or row.get("status") not in ("Новый","Согласован")
                    or market_state == "delivered" or (row.get("trip024") or {}).get("closedAt")):
                continue
            try:
                blob = pdf020.read(db, row)
            except (TypeError, KeyError, ValueError):
                continue  # private PDF worker may not have copied this version yet
            if not blob.startswith(b"%PDF-"):
                continue
            sha = hashlib.sha256(blob).hexdigest()
        elif pool:
            blob, sha = None, None
        else:
            blob, sha = _pdf_blob(db, row)

        if not tracked:
            if not row.get("active") or market_state in ("cancelled", "returned", "partially_returned"):
                continue
            coord_id = _default_coordinator(db, row["channel"])
            if not coord_id:
                continue
            order_id = _ensure_order_for_row(db, row, coord_id)
            if pool:
                db.execute("SELECT id FROM orders WHERE id=%s FOR UPDATE",(order_id,))
            if pool and db.execute("""SELECT 1 FROM orders o WHERE o.id=%s AND
                    (o.state<>'open' OR EXISTS (SELECT FROM warehouse_jobs j WHERE j.order_id=o.id
                       AND (j.warehouse_id<>%s OR j.state IN ('cancelled','returned','shipped'))))""",
                    (order_id,balashikha_id)).fetchone():
                continue
            existing_job = db.execute(
                """SELECT wj.id, wj.document_version_id
                   FROM warehouse_jobs wj
                   JOIN document_versions dv ON dv.id = wj.document_version_id
                   WHERE wj.order_id=%s AND wj.warehouse_id=%s AND wj.state <> 'cancelled'
                   ORDER BY dv.created_at DESC, wj.id DESC LIMIT 1""",
                (order_id, balashikha_id),
            ).fetchone()
            if existing_job:
                job_id = existing_job["id"]
                if blob and sha:
                    doc_id = _create_packing_doc(
                        db, order_id, cb, blob, sha, coord_id,
                        packs_text=row.get("packs"), weight_kg=row.get("weight"),
                    )
                    db.execute(
                        "UPDATE warehouse_jobs SET document_version_id=%s WHERE id=%s",
                        (doc_id, job_id),
                    )
            else:
                doc_id = _create_packing_doc(
                    db, order_id, cb, blob, sha, coord_id,
                    packs_text=row.get("packs"), weight_kg=row.get("weight"),
                )
                ship_on = _parse_ship_date(row.get("day"))
                instr = f"{row['channel']} № {row['number']}"
                job_row = db.execute(
                    """INSERT INTO warehouse_jobs
                       (order_id, warehouse_id, document_version_id, ship_on, state, instructions)
                       VALUES (%s, %s, %s, %s, 'new', %s) RETURNING id""",
                    (order_id, balashikha_id, doc_id, ship_on, instr),
                ).fetchone()
                job_id = job_row["id"]
                for item in db.execute(
                    "SELECT id, quantity FROM order_items WHERE order_id=%s", (order_id,)
                ):
                    db.execute(
                        """INSERT INTO warehouse_job_items (job_id, order_id, item_id, planned)
                           VALUES (%s, %s, %s, %s)""",
                        (job_id, order_id, item["id"], item["quantity"]),
                    )
                db.execute(
                    "INSERT INTO work_log (job_id, actor_id, action, comment) VALUES (%s, %s, 'new', %s)",
                    (job_id, coord_id, f"Автозадача по {cb}"),
                )
                if not initial:
                    for uid in workers:
                        push.notify(
                            db,
                            "warehouse.created",
                            f"Новый заказ {row['channel']} на сборку ({cb})",
                            "warehouse",
                            job_id,
                            recipient=uid,
                            queue_devices=True,
                        )
            db.execute(
                """INSERT INTO crm.marketplace_warehouse027 (board_key, order_id, job_id, doc_sha)
                   VALUES (%s, %s, %s, %s) ON CONFLICT (board_key) DO NOTHING""",
                (key, order_id, job_id, sha or ""),
            )
            tracked = db.execute(
                "SELECT * FROM crm.marketplace_warehouse027 WHERE board_key=%s", (key,)
            ).fetchone()
        else:
            job_id = tracked["job_id"]
            order_id = tracked["order_id"]
            if pool and db.execute("SELECT 1 FROM warehouse_jobs WHERE id=%s AND state IN ('shipped','cancelled','returned')",(job_id,)).fetchone():
                blob = None
            if blob and sha and sha != tracked["doc_sha"]:
                coord_id = _default_coordinator(db, row["channel"])
                if coord_id:
                    doc_id = _create_packing_doc(
                        db, order_id, cb, blob, sha, coord_id,
                        packs_text=row.get("packs"), weight_kg=row.get("weight"),
                    )
                    db.execute(
                        "UPDATE warehouse_jobs SET document_version_id=%s WHERE id=%s",
                        (doc_id, job_id),
                    )
                    db.execute(
                        "UPDATE crm.marketplace_warehouse027 SET doc_sha=%s,ready_owner=NULL WHERE board_key=%s",
                        (sha, key),
                    )
                    if pool:
                        # The previous packing confirmation does not apply to a different PDF.
                        db.execute("UPDATE warehouse_jobs SET state='accepted' WHERE id=%s AND state='packed'",(job_id,))
                        db.execute("UPDATE warehouse_job_items SET picked=0 WHERE job_id=%s",(job_id,))
                        db.execute("INSERT INTO work_log (job_id,actor_id,action,comment) SELECT id,%s,state,%s FROM warehouse_jobs WHERE id=%s",
                                   (coord_id,"Изменена накладная. Сверьте сборку заново.",job_id))
                        for uid in workers:
                            push.notify(db,"warehouse.revised",f"Обновлена накладная {cb}. Проверьте сборку.",
                                        "warehouse",job_id,recipient=uid,queue_devices=True)
                        courier_pool.withdraw_ready(db,key)

        # Sync marketplace cancel / return onto warehouse job
        job_row = db.execute(
            "SELECT id, state, order_id FROM warehouse_jobs WHERE id=%s", (tracked["job_id"],)
        ).fetchone()
        if not job_row:
            continue
        if pool:
            courier_pool.enroll(db, row, meta)
        courier_uid = tracked.get("pool_owner") or _courier_by_name(db, row.get("driver"))
        if market_state == "cancelled" and job_row["state"] in PRE_SHIP:
            db.execute("UPDATE warehouse_jobs SET state='cancelled' WHERE id=%s", (job_row["id"],))
            coord_id = _default_coordinator(db, row["channel"])
            if coord_id:
                db.execute(
                    "INSERT INTO work_log (job_id, actor_id, action, comment) VALUES (%s, %s, 'cancelled', %s)",
                    (job_row["id"], coord_id, "Отменено на маркетплейсе"),
                )
            if not initial:
                for uid in workers:
                    push.notify(
                        db, "warehouse.cancelled", f"Заказ {cb} отменён на площадке",
                        "warehouse", job_row["id"], recipient=uid, queue_devices=True,
                    )
                if courier_uid:
                    push.notify(
                        db, "courier.cancelled", f"Заказ {cb} отменён — сборка остановлена",
                        "routes", UUID(key), recipient=courier_uid, queue_devices=True,
                    )
            continue
        if market_state == "partially_returned" and job_row["state"] == "shipped":
            coord_id = _default_coordinator(db, row["channel"])
            if coord_id and db.execute(
                """INSERT INTO work_log (job_id, actor_id, action, comment)
                   SELECT %s,%s,'partially_returned','Частичный возврат. Проверьте состав.'
                   WHERE NOT EXISTS (SELECT 1 FROM work_log WHERE job_id=%s AND action='partially_returned')
                   RETURNING id""", (job_row["id"],coord_id,job_row["id"]),
            ).fetchone() and not initial:
                push.notify(db, "warehouse.partial_return", f"Частичный возврат по заказу {cb}. Проверьте состав.",
                            "warehouse",job_row["id"],recipient=coord_id,queue_devices=True)
            continue
        if market_state == "returned" and job_row["state"] == "shipped":
            db.execute("UPDATE warehouse_jobs SET state='returned' WHERE id=%s", (job_row["id"],))
            coord_id = _default_coordinator(db, row["channel"])
            if coord_id:
                db.execute(
                    "INSERT INTO work_log (job_id, actor_id, action, comment) VALUES (%s, %s, 'returned', %s)",
                    (job_row["id"], coord_id, "Возврат с маркетплейса"),
                )
            if not initial:
                for uid in workers:
                    push.notify(
                        db, "warehouse.returned", f"Возврат по заказу {cb}",
                        "warehouse", job_row["id"], recipient=uid, queue_devices=True,
                    )
            continue

        # Notify ONLY the assigned courier that the order awaits packing at Balashikha
        if (
            not pool and courier_uid
            and job_row["state"] in PRE_SHIP
            and tracked["courier_notified_id"] != courier_uid
        ):
            db.execute(
                "UPDATE crm.marketplace_warehouse027 SET courier_notified_id=%s WHERE board_key=%s",
                (courier_uid, key),
            )
            if not initial:
                push.notify(
                    db,
                    "courier.awaiting_packing",
                    f"Новый заказ {cb} ожидает сборки на складе Балашиха",
                    "routes",
                    UUID(key),
                    recipient=courier_uid,
                    queue_devices=True,
                )


class DispatchMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    order_id: UUID | None = None
    board_key: str | None = Field(default=None, max_length=64)
    warehouse_id: UUID
    ship_on: date
    number_1c: str | None = Field(default=None, max_length=64)
    assignee_id: UUID | None = None
    instructions: str | None = Field(default=None, max_length=2048)
    document_version_id: UUID | None = None


def _parse_meta(request: Request) -> DispatchMeta:
    parts = request.headers.getlist("X-CRM-Warehouse")
    if len(parts) == 1 and len(parts[0]) <= 8192:
        try:
            meta = DispatchMeta.model_validate_json(unquote(parts[0], errors="strict"))
            if bool(meta.order_id) ^ bool(meta.board_key):
                return meta
        except (ValidationError, UnicodeError):
            pass
    raise HTTPException(422, "invalid_warehouse_dispatch")


def _can_dispatch_channel(s, channel):
    if s.roles.intersection(LEADS):
        return True
    if "coordinator" not in s.roles:
        return False
    profile = sources020.access_profile(s)
    allowed = sources020.CHANNELS.get(profile, [])
    if not allowed:
        return True
    ch = str(channel or "").strip()
    if ch in allowed:
        return True
    if ch == "Дилеры" and "Дилер" in allowed:
        return True
    return False


@router.post("/api/company/warehouse/dispatch-pdf", status_code=201)
async def dispatch_with_pdf(request: Request, s: rest.User):
    """1-step warehouse task creation with PDF upload for coordinators & full-access roles."""
    s.require(*OFFICE)
    meta = _parse_meta(request)

    blob = None
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype == "application/pdf":
        _, blob = await operations.upload(request)
    elif not meta.document_version_id:
        raise HTTPException(422, "packing_document_required")

    # Resolve target order (either direct CRM order or unified board row)
    board_row = None
    if meta.order_id:
        order = s.db.execute("SELECT * FROM orders WHERE id=%s", (meta.order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "not_found")
        if not s.roles.intersection(LEADS) and order["coordinator_id"] != s.id and not _can_dispatch_channel(s, order["channel"]):
            raise HTTPException(403, "coordinator_required")
        order_id = order["id"]
    else:
        board = sources020.scoped(s, lock=True)
        board_row = next((r for r in board["rows"] if r["id"] == meta.board_key), None)
        if not board_row:
            raise HTTPException(404, "posting_missing")
        if not _can_dispatch_channel(s, board_row["channel"]):
            raise HTTPException(403, "channel_forbidden")
        coord_id = s.id if "coordinator" in s.roles else (_default_coordinator(s.db, board_row["channel"]) or s.id)
        order_id = _ensure_order_for_row(s.db, board_row, coord_id)

    from api import courier_pool
    courier_pool.prevent_duplicate(s.db,order_id)
    recipients = _warehouse_workers(s.db, meta.warehouse_id)
    if meta.assignee_id and meta.assignee_id not in recipients:
        raise HTTPException(422, "invalid_assignee")

    if blob:
        sha = hashlib.sha256(blob).hexdigest()
        parsed = {}
        try:
            parsed = packing022.parse(blob) or {}
        except Exception:
            parsed = {}
        cb = (meta.number_1c or parsed.get("cb") or (board_row and _row_cb(board_row)) or f"PDF-{sha[:8]}").strip()
        doc_id = _create_packing_doc(
            s.db, order_id, cb, blob, sha, s.id,
            packs_text=parsed.get("packs") or (board_row.get("packs") if board_row else None),
            weight_kg=board_row.get("weight") if board_row else None,
        )
    else:
        doc = s.db.execute(
            "SELECT * FROM document_versions WHERE id=%s AND order_id=%s AND kind='packing'",
            (meta.document_version_id, order_id),
        ).fetchone()
        if not doc:
            raise HTTPException(422, "packing_document_required")
        doc_id = doc["id"]
        cb = doc.get("number_1c") or doc.get("document_key") or ""

    items = s.db.execute("SELECT id, quantity FROM order_items WHERE order_id=%s", (order_id,)).fetchall()
    if not items:
        raise HTTPException(422, "order_items_required")

    job = s.db.execute(
        """INSERT INTO warehouse_jobs
           (order_id, warehouse_id, document_version_id, ship_on, state, assignee_id, instructions)
           VALUES (%s, %s, %s, %s, 'new', %s, %s) RETURNING *""",
        (order_id, meta.warehouse_id, doc_id, meta.ship_on, meta.assignee_id, meta.instructions),
    ).fetchone()
    for it in items:
        s.db.execute(
            """INSERT INTO warehouse_job_items (job_id, order_id, item_id, planned)
               VALUES (%s, %s, %s, %s)""",
            (job["id"], order_id, it["id"], it["quantity"]),
        )
    operations.log(s, "job_id", job["id"], "new", meta.instructions)
    rest.event(s, "order_id", order_id, "warehouse.created")

    for uid in recipients:
        push.notify(
            s.db,
            "warehouse.created",
            f"Новое задание на сборку{f' ({cb})' if cb else ''}",
            "warehouse",
            job["id"],
            recipient=uid,
            queue_devices=True,
        )

    # Notify ONLY assigned courier (native shipment or external board driver)
    notified = set()
    for sh in s.db.execute(
        "SELECT id, courier_id FROM shipments WHERE order_id=%s AND courier_id IS NOT NULL AND state IN ('planned','in_transit')",
        (order_id,),
    ):
        if sh["courier_id"] not in notified:
            notified.add(sh["courier_id"])
            push.notify(
                s.db,
                "courier.awaiting_packing",
                f"Новый заказ{f' {cb}' if cb else ''} ожидает сборки на складе",
                "courier",
                sh["id"],
                recipient=sh["courier_id"],
                queue_devices=True,
            )
    if board_row:
        cuid = _courier_by_name(s.db, board_row.get("driver"))
        if cuid and cuid not in notified:
            push.notify(
                s.db,
                "courier.awaiting_packing",
                f"Новый заказ{f' {cb}' if cb else ''} ожидает сборки на складе",
                "routes",
                UUID(board_row["id"]),
                recipient=cuid,
                queue_devices=True,
            )

    return rest.details(s, "warehouse_jobs", job)
