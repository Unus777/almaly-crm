"""One CRM assignment for a marketplace trip. No second shipment or legacy writes."""

import os
import re
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from api import courier026, courier_handoff, sources020
from api import exchange021 as exchange
from api.rest import User
from scripts.access019 import DRIVER

router = APIRouter()
OFFICE = ("director", "operations", "yunus")
CHANNELS = ("Ozon", "Яндекс Маркет")
PREVIEW = (
    "id",
    "channel",
    "number",
    "status",
    "cb",
    "active",
    "delivery",
    "day",
    "window",
    "weight",
    "pt",
    "lat",
    "lon",
    "lng",
    "m2",
    "sqm",
)
PHONE = re.compile(r"(?<!\d)(?:(?:\+?7|8)[ ()\-.]*)?(?:\d[ ()\-.]*){9}\d(?!\d)")


def enabled():
    return courier026.enabled() and os.getenv("CRM_COURIER_POOL") == "1"


def initialize(db):
    # The existing warehouse row is the unique order key and owns its queue lifetime.
    db.execute("""ALTER TABLE crm.marketplace_warehouse027
        ADD COLUMN IF NOT EXISTS pooled boolean NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS pool_owner uuid REFERENCES crm.staff,
        ADD COLUMN IF NOT EXISTS ready_owner uuid REFERENCES crm.staff,
        ADD COLUMN IF NOT EXISTS escalated boolean NOT NULL DEFAULT false""")


def native(row, meta):
    return (
        row.get("nativeDelivery")
        and meta.get("native")
        and not meta.get("blocked")
        and meta.get("cid") in (None, "", "native:")
    )


def active(row, meta):
    return (
        row.get("channel") in CHANNELS
        and not row.get("different")
        and not row.get("invoiceReview")
        and not courier_handoff._closed(row, None)
        and courier026._live(row, meta)
    )


def enroll(db, row, meta):
    """Only CRM-native deliveries can be free. Never take over a legacy assignment."""
    if not (native(row, meta) and not row.get("driver") and active(row, meta)):
        return
    db.execute(
        """UPDATE marketplace_warehouse027 m SET pooled=true,
        pool_owner=(SELECT a.courier_id FROM ozon_assign028 a JOIN staff s ON s.id=a.courier_id
          JOIN staff_roles t ON t.staff_id=s.id AND t.role='courier'
          WHERE a.board_key=m.board_key AND s.active)
      WHERE board_key=%s AND NOT pooled AND doc_sha<>''
        AND NOT EXISTS (SELECT FROM courier_state026 c WHERE c.board_key=m.board_key)
        AND NOT EXISTS (SELECT FROM courier_handoff h WHERE h.board_key=m.board_key)
        AND NOT EXISTS (SELECT FROM shipments t WHERE t.order_id=m.order_id)
        AND NOT EXISTS (SELECT FROM exchange_jobs021 e WHERE e.target=m.board_key AND e.state=ANY(%s))""",
        (row["id"], list(exchange.HELD)),
    )


def managed(db, key):
    return enabled() and bool(
        db.execute(
            "SELECT 1 FROM marketplace_warehouse027 WHERE board_key=%s AND pooled",
            (key,),
        ).fetchone()
    )


def overlay(db, data):
    if not enabled():
        return
    owners = {
        r["board_key"]: DRIVER.get(r["identity_subject"])
        for r in db.execute(
            """SELECT m.board_key,s.identity_subject FROM marketplace_warehouse027 m
           JOIN staff s ON s.id=m.pool_owner WHERE m.pooled"""
        )
    }
    for row in data.get("rows", []):
        name = owners.get(row["id"])
        meta = data.get("exchange_versions", {}).get(row["number"], {})
        if name and native(row, meta) and not row.get("driver"):
            row["driver"] = name
            meta["cid"] = "native:" + name


def ready(db, key, uid):
    """Deduplicate at the same commit as the packing/assignment transition."""
    sent = db.execute(
        """UPDATE marketplace_warehouse027 m SET ready_owner=%s
        FROM warehouse_jobs j WHERE j.id=m.job_id AND m.board_key=%s AND j.state='packed'
        AND m.ready_owner IS DISTINCT FROM %s AND (NOT m.pooled OR m.pool_owner=%s)
        RETURNING m.board_key""",
        (uid, key, uid, uid),
    ).fetchone()
    if sent:
        courier026._send(
            db, key, uid, "ready", "Заказ собран. Можно забирать со склада."
        )
    return bool(sent)


def withdraw_ready(db, key):
    # Cancel queued pushes if the document, assignment or warehouse status has changed.
    db.execute(
        """DELETE FROM web_push_deliveries q USING notifications n
        WHERE q.notification_id=n.id AND n.entity_id=%s AND n.kind='courier.ready'""",
        (UUID(key),),
    )
    db.execute(
        """UPDATE notifications SET read_at=now() WHERE entity_id=%s
        AND kind='courier.ready' AND read_at IS NULL""",
        (UUID(key),),
    )


def remind(db, data):
    if not enabled():
        return
    current = {
        r["id"]: r
        for r in data["rows"]
        if r.get("active")
        and not r.get("driver")
        and active(r, data.get("exchange_versions", {}).get(r["number"], {}))
    }
    if not current:
        return
    for hit in db.execute(
        """UPDATE marketplace_warehouse027 m SET escalated=true
           FROM warehouse_jobs j WHERE m.pooled AND m.job_id=j.id AND m.pool_owner IS NULL
           AND j.state IN ('new','accepted','picking','packed') AND NOT m.escalated
           AND m.created_at<=now()-interval '30 minutes' AND m.board_key=ANY(%s)
           RETURNING m.board_key""",
        (list(current),),
    ):
        courier026._managers(
            db,
            current[hit["board_key"]],
            "unclaimed",
            "Заказ уже 30 минут без курьера. Назначьте ответственного.",
        )


def decorate(s, board, data, profile, states, held):
    if not enabled() or profile not in (*DRIVER, *OFFICE):
        return
    board["courierPoolEnabled"] = True
    is_courier = profile in DRIVER
    rows = {r["id"]: r for r in board["rows"]}
    jobs = {
        m["board_key"]: m
        for m in s.db.execute(
            """SELECT m.*,j.state, m.created_at<=now()-interval '30 minutes' AS overdue,
                  EXISTS(SELECT FROM shipments t WHERE t.order_id=m.order_id) AS linked
           FROM marketplace_warehouse027 m JOIN warehouse_jobs j ON j.id=m.job_id
           JOIN orders o ON o.id=m.order_id
           WHERE o.state='open' AND j.state NOT IN ('cancelled','returned') AND m.doc_sha<>''"""
        )
    }
    for r in data["rows"]:
        key = r["id"]
        job = jobs.get(key)
        if not job or (not is_courier and not job["pooled"]):
            continue
        meta = data.get("exchange_versions", {}).get(r["number"], {})
        state = states.get(key)
        if not active(r, meta) or courier_handoff._closed(r, state) or not r.get("doc"):
            continue
        owner = r.get("driver") or None
        if not job["pooled"] and owner not in DRIVER.values():
            continue
        if job["pooled"] and (
            not meta.get("native")
            or not r.get("nativeDelivery")
            or bool(owner) != bool(job["pool_owner"])
        ):
            continue
        mine = is_courier and owner == DRIVER[profile]
        status = job["state"]
        row = rows.get(key)
        if is_courier and not mine:
            # This projection is for map/list only, never for document/command authorization.
            row = {field: r[field] for field in PREVIEW if field in r}
            row.update(
                address=PHONE.sub("", str(r.get("address") or "")).strip(" ,;"),
                driver=owner or "",
            )
            board["rows"].append(row)
        if not row:
            continue
        can_take = (
            job["pooled"]
            and not job["linked"]
            and key not in held
            and status in ("new", "accepted", "picking", "packed")
            and bool(str(r.get("address") or "").strip())
        )
        transfer = (
            state and state["transfer"] and state["owner_id"] == job["pool_owner"]
        )
        version = int(
            exchange._digest(
                [
                    key,
                    job["doc_sha"],
                    job["job_id"],
                    status,
                    meta,
                    r.get("address"),
                    r.get("day"),
                    r.get("window"),
                    owner,
                    state and (state["generation"], state["seq"]),
                ]
            )[:12],
            16,
        )
        row["warehouseState"] = status
        row["pool"] = {
            "scope": ("mine" if mine else "other") if owner else "free",
            "ownerName": owner,
            "version": version,
            "overdue": not owner and job["overdue"],
            "canClaim": bool(
                not s.preview and is_courier and can_take and not state and not owner
            ),
            "canAssign": bool(
                not s.preview
                and not is_courier
                and can_take
                and ((not state and not owner) or transfer)
            ),
        }


class Claim(BaseModel, extra="forbid"):
    request_id: UUID
    version: int = Field(strict=True, ge=0, lt=2**53)
    to_id: UUID | None = None


@router.get("/api/company/courier-pool/peers")
def peers(s: User):
    exchange._require(enabled(), 503)
    exchange._require(sources020.access_profile(s) in OFFICE, 403)
    return {
        "couriers": [
            {"id": c["id"], "name": c["name"]} for c in courier_handoff._couriers(s.db)
        ]
    }


def assign(db, key, target, previous=None):
    """Locks held by the caller. A handoff keeps the current step and rotates the revision."""
    uid = UUID(target["id"])
    cid = "native:" + target["name"]
    row = db.execute(
        """UPDATE marketplace_warehouse027 m SET pool_owner=%s
        FROM warehouse_jobs j WHERE m.board_key=%s AND m.pooled AND j.id=m.job_id
        AND j.state NOT IN ('returned','cancelled') AND m.pool_owner IS NOT DISTINCT FROM %s::uuid
        RETURNING m.job_id""",
        (uid, key, previous),
    ).fetchone()
    exchange._require(row and uid != previous)
    if previous:
        new = db.execute(
            """UPDATE courier_state026 SET owner_id=%s,cid=%s,seq=seq+1,
            generation=gen_random_uuid(),transfer='',remind=false,assigned_at=now()
            WHERE board_key=%s AND owner_id=%s AND stage<>'delivered' RETURNING generation,stage""",
            (uid, cid, key, previous),
        ).fetchone()
        withdraw_ready(db, key)
    else:
        new = db.execute(
            """INSERT INTO courier_state026(board_key,cid,owner_id,stage)
            VALUES(%s,%s,%s,'assigned') ON CONFLICT DO NOTHING RETURNING generation,stage""",
            (key, cid, uid),
        ).fetchone()
    exchange._require(new)
    return new, ready(db, key, uid)


@router.post("/api/company/courier/{key}/claim")
def claim(key: str, body: Claim, s: User):
    db = s.db
    exchange._require(enabled(), 503)
    profile = sources020.access_profile(s)
    manager = body.to_id is not None
    exchange._require(not s.preview and profile in (OFFICE if manager else DRIVER), 403)
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    fingerprint = exchange._digest(["claim", s.id, key, body.model_dump(mode="json")])
    prev = db.execute(
        "SELECT fingerprint FROM courier_events026 WHERE request_id=%s",
        (body.request_id,),
    ).fetchone()
    if prev:
        exchange._require(prev["fingerprint"] == fingerprint)
        return {"ok": True, "replay": True}
    uid = body.to_id or s.id
    target = next(
        (p for p in courier_handoff._couriers(db) if p["id"] == str(uid)), None
    )
    exchange._require(target, 422)
    board = sources020.scoped(s, lock=True, courier=True)
    row = next((r for r in board["rows"] if r["id"] == key), None)
    pool = (row or {}).get("pool", {})
    exchange._require(
        pool.get("version") == body.version
        and pool.get("canAssign" if manager else "canClaim")
    )
    old = db.execute(
        "SELECT owner_id FROM courier_state026 WHERE board_key=%s FOR UPDATE", (key,)
    ).fetchone()
    new, _ = assign(db, key, target, old and old["owner_id"])
    db.execute(
        """INSERT INTO courier_events026(request_id,board_key,generation,actor_id,
        fingerprint,action,stage,note) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            body.request_id,
            key,
            new["generation"],
            s.id,
            fingerprint,
            "assign" if manager else "claim",
            new["stage"],
            target["name"],
        ),
    )
    return {"ok": True, "to": {"name": target["name"]}}


def warehouse_board(s, board, profile):
    """Send only job identity and assignee to the warehouse authorized for that job."""
    warehouse = profile in ("warehouse", "warehouse2")
    if not enabled() or (not warehouse and profile not in OFFICE):
        return
    jobs = {}
    for job in s.db.execute(
        """SELECT m.job_id,m.pooled,o.channel,x.external_id,d.number_1c,j.state,
                  j.document_version_id,staff.identity_subject
           FROM marketplace_warehouse027 m JOIN orders o ON o.id=m.order_id
           JOIN warehouse_jobs j ON j.id=m.job_id
           JOIN logistics_orders024 x ON x.board_key=m.board_key
           JOIN document_versions d ON d.id=j.document_version_id
           LEFT JOIN courier_state026 c ON c.board_key=m.board_key
           LEFT JOIN staff ON staff.id=c.owner_id
           WHERE (%s OR j.warehouse_id=ANY(%s::uuid[]))
             AND (%s OR o.coordinator_id=%s) ORDER BY m.job_id""",
        (not warehouse, s.warehouses, profile != "yunus", s.id),
    ):
        jobs[str(job["job_id"])] = {
            "channel": job["channel"],
            "number": job["external_id"],
            "cb": job["number_1c"],
            "managed": job["pooled"],
            "ownerName": DRIVER.get(job["identity_subject"]),
            "state": job["state"],
            "documentVersion": str(job["document_version_id"]),
        }
    board["marketplaceJobs"] = jobs
    board["courierPoolVersion"] = exchange._digest(jobs)
    board["courierPoolEnabled"] = True


def prevent_duplicate(db, order_id):
    """The auto-created order already has a job and a trip on the unified board."""
    if not enabled():
        return
    db.execute("SELECT id FROM orders WHERE id=%s FOR UPDATE", (order_id,))
    if db.execute(
        "SELECT 1 FROM marketplace_warehouse027 WHERE order_id=%s", (order_id,)
    ).fetchone():
        from fastapi import HTTPException

        raise HTTPException(409, "marketplace_order_already_routed")
