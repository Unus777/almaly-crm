"""Direct courier-to-courier handoff of an active trip. No manager approval."""

import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from api import exchange021 as exchange
from api import push, sources020
from api.rest import User
from scripts.access019 import DRIVER

LOG = logging.getLogger("courier_handoff")
router = APIRouter()
CLOSED = ("delivered", "cancelled", "returned", "partially_returned")
CLOSED_RU = ("доставлен", "отменён", "отменен", "возврат", "частичный возврат")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.courier_handoff (
        board_key text PRIMARY KEY,
        base_driver text NOT NULL,
        target_driver text NOT NULL,
        target_id uuid NOT NULL REFERENCES crm.staff,
        updated_at timestamptz NOT NULL DEFAULT now())""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.courier_handoff_log (
        id bigserial PRIMARY KEY,
        request_id uuid UNIQUE,
        board_key text NOT NULL,
        actor_id uuid NOT NULL REFERENCES crm.staff,
        from_id uuid NOT NULL REFERENCES crm.staff,
        to_id uuid NOT NULL REFERENCES crm.staff,
        from_driver text NOT NULL,
        to_driver text NOT NULL,
        reason text NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now())""")


def _ready(db):
    rec = db.execute("SELECT to_regclass('crm.courier_handoff') AS reg").fetchone()
    return bool(rec and rec["reg"])


def _exchange_ids(db):
    try:
        return {c["name"]: c["id"] for c in exchange._drivers(db)}
    except Exception:  # registry table may be absent in partial installs
        return {}


def apply_overrides(db, data):
    """Overlay direct handoffs onto board rows (in memory only).

    The override holds while the source still names the courier who was assigned
    when the handoff happened (base) or already names the receiver (target).
    Any other source assignment means a manager reassigned the trip: drop it.
    """
    if not isinstance(data, dict) or not _ready(db):
        return
    from api import courier_pool
    courier_pool.overlay(db, data)
    overrides = {
        r["board_key"]: r for r in db.execute("SELECT * FROM crm.courier_handoff")
    }
    if not overrides:
        return
    versions = data.get("exchange_versions") or {}
    ids = None
    for row in data.get("rows") or []:
        ov = overrides.get(row.get("id"))
        if not ov:
            continue
        current = row.get("driver") or ""
        if current not in (ov["base_driver"], ov["target_driver"]):
            continue
        target = ov["target_driver"]
        row["driver"] = target
        meta = versions.get(row.get("number"))
        if not isinstance(meta, dict):
            continue
        cid = str(meta.get("cid") or "")
        if row.get("nativeDelivery") or meta.get("native") or cid.startswith("native:"):
            meta["cid"] = "native:" + target
        else:
            if ids is None:
                ids = _exchange_ids(db)
            if target in ids:
                meta["cid"] = ids[target]


def _couriers(db):
    rows = db.execute(
        """SELECT s.id, s.identity_subject, s.login
             FROM staff s JOIN staff_roles t ON t.staff_id=s.id
            WHERE s.active AND t.role='courier' AND s.identity_subject=ANY(%s::text[])
            ORDER BY s.identity_subject""",
        (list(DRIVER),),
    ).fetchall()
    return [
        {
            "id": str(r["id"]),
            "login": r["login"] or r["identity_subject"],
            "name": DRIVER[r["identity_subject"]],
        }
        for r in rows
    ]


def _public(c):
    return {"id": c["id"], "login": c["login"], "name": c["name"]}


def _closed(row, state):
    status = str(row.get("status") or "").strip().lower()
    market = str(row.get("market") or "").strip().lower()
    return (
        not row.get("active")
        or status in CLOSED
        or status in CLOSED_RU
        or market in CLOSED
        or (state is not None and state["stage"] == "delivered")
        or bool((row.get("trip024") or {}).get("closedAt"))
    )


def _enabled():
    from api import courier026

    return courier026.enabled()


@router.get("/api/company/courier-peers")
def peers(s: User):
    profile = sources020.access_profile(s)
    if profile not in DRIVER:
        raise HTTPException(403, "courier_only")
    return {"couriers": [_public(c) for c in _couriers(s.db) if c["id"] != str(s.id)]}


class Handoff(BaseModel, extra="forbid"):
    to_id: UUID
    reason: str = Field(default="", max_length=300)
    request_id: UUID | None = None


@router.post("/api/company/courier/{key}/handoff")
def handoff(key: str, body: Handoff, s: User):
    db = s.db
    exchange._require(_enabled(), 503)
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    profile = sources020.access_profile(s)
    if profile not in DRIVER:
        raise HTTPException(403, "courier_only")
    initialize(db)
    if body.request_id:
        prev = db.execute(
            "SELECT actor_id, board_key, to_id FROM courier_handoff_log WHERE request_id=%s",
            (body.request_id,),
        ).fetchone()
        if prev:
            if (
                prev["actor_id"] != s.id
                or prev["board_key"] != key
                or prev["to_id"] != body.to_id
            ):
                raise HTTPException(409, "request_changed")
            name = next(
                (c["name"] for c in _couriers(db) if c["id"] == str(body.to_id)), ""
            )
            return {
                "ok": True,
                "replay": True,
                "to": {"id": str(body.to_id), "name": name},
                "message": "Заказ передан: " + name,
            }
    if body.to_id == s.id:
        raise HTTPException(422, "handoff_to_self")
    target = next((c for c in _couriers(db) if c["id"] == str(body.to_id)), None)
    if not target:
        raise HTTPException(422, "target_not_active_courier")

    record = db.execute(
        "SELECT data FROM company_sources020 WHERE singleton FOR SHARE"
    ).fetchone()
    data = record["data"] if record else {"rows": []}
    apply_overrides(db, data)
    raw = next((r for r in data.get("rows") or [] if r.get("id") == key), None)
    board = sources020.scoped(s, lock=True, courier=True)
    row = next((r for r in board["rows"] if r["id"] == key), None)
    if not raw or not row:
        raise HTTPException(404, "resource_not_found")
    me = DRIVER[profile]
    if raw.get("driver") != me or not raw.get("delivery") or raw.get("fbs"):
        raise HTTPException(403, "not_your_trip")
    state = db.execute(
        "SELECT * FROM courier_state026 WHERE board_key=%s FOR UPDATE", (key,)
    ).fetchone()
    if _closed(raw, state):
        raise HTTPException(409, "trip_closed")
    if state and str(state["owner_id"]) != str(s.id):
        raise HTTPException(403, "not_your_trip")
    if not state:
        raise HTTPException(409, "trip_unavailable")

    from api import courier_pool
    if courier_pool.managed(db, key):
        exchange._require(row.get("pool",{}).get("scope")=="mine" and not s.preview)
        fresh, pushed = courier_pool.assign(db,key,target,s.id)
        reason = body.reason.strip()
        db.execute("""INSERT INTO courier_handoff_log(request_id,board_key,actor_id,from_id,to_id,from_driver,to_driver,reason)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
            (body.request_id,key,s.id,s.id,body.to_id,me,target["name"],reason))
        db.execute("""INSERT INTO courier_events026(request_id,board_key,generation,actor_id,fingerprint,action,stage,note)
            VALUES(%s,%s,%s,%s,%s,'handoff',%s,%s)""",
            (body.request_id or uuid4(),key,fresh["generation"],s.id,
            exchange._digest([str(s.id),key,str(body.to_id),reason]),fresh["stage"],target["name"]+" "+reason))
        return {"ok":True,"to":{"id":target["id"],"name":target["name"]},
                "pushed":pushed,"message":"Заказ передан: "+target["name"]}

    existing = db.execute(
        "SELECT base_driver FROM courier_handoff WHERE board_key=%s", (key,)
    ).fetchone()
    base = existing["base_driver"] if existing else me
    if target["name"] == base:
        db.execute("DELETE FROM courier_handoff WHERE board_key=%s", (key,))
    else:
        db.execute(
            """INSERT INTO courier_handoff(board_key, base_driver, target_driver, target_id)
               VALUES(%s,%s,%s,%s)
               ON CONFLICT(board_key) DO UPDATE SET target_driver=excluded.target_driver,
                 target_id=excluded.target_id, updated_at=now()""",
            (key, base, target["name"], body.to_id),
        )
    reason = body.reason.strip()
    # Keep the stored snapshot consistent when an earlier writer saved an overlaid driver.
    stored = db.execute(
        "SELECT data FROM company_sources020 WHERE singleton FOR UPDATE"
    ).fetchone()
    if stored:
        changed = False
        for item in stored["data"].get("rows") or []:
            if item.get("id") == key and item.get("driver") not in (base, target["name"]):
                pass
            elif item.get("id") == key and item.get("driver") != target["name"]:
                item["driver"] = target["name"]
                changed = True
        if changed:
            db.execute(
                "UPDATE company_sources020 SET data=%s WHERE singleton",
                (Jsonb(stored["data"]),),
            )
    db.execute(
        """INSERT INTO courier_handoff_log(request_id, board_key, actor_id, from_id, to_id,
             from_driver, to_driver, reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        (body.request_id, key, s.id, s.id, body.to_id, me, target["name"], reason),
    )

    # Re-read with the override applied and let the courier state follow the new owner.
    record = db.execute("SELECT data FROM company_sources020 WHERE singleton").fetchone()
    fresh = record["data"]
    apply_overrides(db, fresh)
    from api import courier026

    courier026.refresh(db, fresh, initial=True)  # the handoff sends its own push
    new_state = db.execute(
        "SELECT generation, stage, owner_id FROM courier_state026 WHERE board_key=%s",
        (key,),
    ).fetchone()
    if not new_state or str(new_state["owner_id"]) != target["id"]:
        raise HTTPException(409, "handoff_not_applied")
    note = f"{me} передал рейс курьеру {target['name']}" + (
        f". Причина: {reason}" if reason else ""
    )
    db.execute(
        """INSERT INTO courier_events026(request_id, board_key, generation, actor_id,
             fingerprint, action, stage, note) VALUES(%s,%s,%s,%s,%s,'handoff',%s,%s)""",
        (
            body.request_id or uuid4(),
            key,
            new_state["generation"],
            s.id,
            exchange._digest([str(s.id), key, str(body.to_id), reason]),
            new_state["stage"],
            note[:400],
        ),
    )
    pushed = False
    if courier_pool.enabled() and raw.get("channel") in courier_pool.CHANNELS:
        pushed = courier_pool.ready(db,key,body.to_id)
        return {"ok":True,"to":{"id":target["id"],"name":target["name"]},
                "pushed":pushed,"message":"Заказ передан: "+target["name"]}
    try:
        with db.transaction():
            rows, _queued, _ = push.notify(
                db,
                "courier.assigned",
                f"Вам передан рейс от курьера {me}. Откройте «Мои рейсы».",
                "routes",
                UUID(key),
                recipient=body.to_id,
                queue_devices=True,
            )
            pushed = bool(rows)
    except Exception:
        LOG.warning("handoff push failed")
    return {
        "ok": True,
        "to": {"id": target["id"], "name": target["name"]},
        "pushed": pushed,
        "message": "Заказ передан: " + target["name"],
    }
