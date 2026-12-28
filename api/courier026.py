"""Courier milestones on an existing external delivery. No legacy write credentials."""

import copy
import logging
import os
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field, StrictBool

from api import exchange021 as exchange
from api import push, sources020
from api.access import LEADS
from api.rest import User
from scripts.access019 import DRIVER
from scripts.company_read import date as sheet_date, identifier
from scripts.logistics024 import invoice

router = APIRouter()
logger = logging.getLogger(__name__)
YUNUS_ID = UUID("a8d088eb-3efc-474a-afc9-6422ddd0f7f8")
STAGES = ("assigned", "accepted", "agreed", "departed", "arrived", "delivered")
NEXT = ("accept", "agree", "depart", "arrive", "deliver")
OPS = {
    "Ozon": ["yunus"],
    "Яндекс Маркет": ["yunus"],
    "Дилеры": ["office", "coordinator"],
}


def enabled():
    return os.environ.get("CRM_COURIER_026") == "1"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.courier_boot026(
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton))""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.courier_state026(
        board_key text PRIMARY KEY REFERENCES crm.logistics_orders024(board_key),
        cid text NOT NULL, owner_id uuid NOT NULL REFERENCES crm.staff,
        generation uuid NOT NULL DEFAULT gen_random_uuid(), seq integer NOT NULL DEFAULT 0,
        stage text NOT NULL CHECK(stage IN ('assigned','accepted','agreed','departed','arrived','delivered')),
        note text NOT NULL DEFAULT '', transfer text NOT NULL DEFAULT '',
        assigned_at timestamptz NOT NULL DEFAULT now(), remind boolean NOT NULL DEFAULT false)""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.courier_events026(
        request_id uuid PRIMARY KEY, board_key text NOT NULL REFERENCES crm.logistics_orders024(board_key),
        generation uuid NOT NULL, actor_id uuid NOT NULL REFERENCES crm.staff,
        fingerprint text NOT NULL, action text NOT NULL, stage text NOT NULL,
        note text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")
    from api import courier_handoff

    courier_handoff.initialize(db)


def _stage(row):
    info = row.get("trip024") or {}
    if info.get("onSite"):
        return "arrived"
    if info.get("travel"):
        return "departed"
    if info.get("agreed") or row["status"] == "Согласован":
        return "agreed"
    return "accepted" if info.get("ack") else "assigned"


def _live(row, meta):
    base = (
        row.get("active")
        and row.get("delivery")
        and not row.get("fbs")
        and row.get("status") in ("Новый", "Согласован")
        and row["id"] == identifier(row["channel"], row["number"])
    )
    if not base:
        return False
    if row.get("nativeDelivery") or meta.get("native"):
        return meta.get("blocked") is not True
    return (
        meta.get("blocked") is False
        and bool(meta.get("cid"))
        and str(meta.get("ver", "")).isdecimal()
    )


def _send(db, key, uid, kind, text):
    push.notify(
        db,
        "courier." + kind,
        text,
        "routes",
        UUID(key),
        recipient=uid,
        queue_devices=True,
    )



def notify_yunus_delivered(
    db,
    *,
    courier_name,
    cb_or_number,
    address,
    channel,
    entity_id,
    link_tab="delivery",
):
    """Guarantee in-app + Web Push notification to Yunus on courier delivery without breaking saves."""
    try:
        who = str(courier_name or "").strip() or "Курьер"
        label = str(cb_or_number or "").strip() or "заказ"
        addr = str(address or "").strip() or "адрес не указан"
        ch = str(channel or "").strip().lower()
        is_ozon = "ozon" in ch or "озон" in ch
        if is_ozon:
            text = f"Курьер {who} доставил {label} ({addr}). Отметьте доставку в Ozon."
        else:
            text = f"Курьер {who} доставил {label} ({addr})."
        eid = UUID(str(entity_id)) if entity_id else None
        with db.transaction():
            return push.notify(
                db,
                "courier.delivered",
                text,
                link_tab,
                eid,
                recipient=YUNUS_ID,
                queue_devices=True,
            )
    except Exception:
        logger.exception("notify_yunus_delivered failed")
        return ([], 0, False)


def _managers(db, row, kind, text, *, exclude=()):
    for person in db.execute(
        """SELECT DISTINCT s.id FROM staff s JOIN staff_roles t ON t.staff_id=s.id
          WHERE s.active AND (t.role IN ('director','operations')
           OR (t.role='coordinator' AND s.identity_subject=ANY(%s::text[])))""",
        (OPS.get(row["channel"], []),),
    ):
        if person["id"] in exclude:
            continue
        _send(db, row["id"], person["id"], kind, text)


def refresh(db, data, *, initial=False):
    """Called under the snapshot lock. Only a new assignment starts a notification cycle."""
    from api import courier_handoff, courier_pool

    data = copy.deepcopy(data)  # handoff overlay must never leak into a saved snapshot
    courier_handoff.apply_overrides(db, data)
    sheets_fresh = exchange._fresh(data.get("sheetsAt"))
    has_native = any(r.get("nativeDelivery") for r in data.get("rows") or [])
    if not enabled() or (not sheets_fresh and not has_native):
        return
    courier_pool.remind(db, data)
    first = db.execute(
        "INSERT INTO courier_boot026 DEFAULT VALUES ON CONFLICT DO NOTHING RETURNING singleton"
    ).fetchone()
    initial = initial or bool(first)
    people = {
        DRIVER[r["identity_subject"]]: r["id"]
        for r in db.execute(
            """
        SELECT s.id,s.identity_subject FROM staff s JOIN staff_roles t ON s.id=t.staff_id
        WHERE s.active AND t.role='courier' AND s.identity_subject=ANY(%s::text[])""",
            (list(DRIVER),),
        )
    }
    old = {
        x["board_key"]: x
        for x in db.execute("SELECT * FROM courier_state026 FOR UPDATE")
    }
    now = datetime.now(UTC)
    for row in data["rows"]:
        key = row["id"]
        meta = data.get("exchange_versions", {}).get(row["number"], {})
        is_native = bool(row.get("nativeDelivery") or meta.get("native"))
        if not is_native and not sheets_fresh:
            old.pop(key, None)
            continue
        owner = people.get(row.get("driver"))
        if not owner or not _live(row, meta):
            continue
        hold_push = courier_pool.enabled() and row["channel"] in courier_pool.CHANNELS
        previous = old.pop(key, None)
        cid = meta.get("cid") or f"native:{row['driver']}"
        stage = _stage(row)
        if previous and previous["stage"] == "delivered":
            continue
        if not previous or (owner, cid) != (previous["owner_id"], previous["cid"]):
            if previous:
                _retire(db, previous)
                if hold_push:
                    courier_pool.ready(db,key,owner)
            notify = not initial and not hold_push and stage == "assigned"
            db.execute(
                """INSERT INTO courier_state026(board_key,cid,owner_id,stage,remind)
              VALUES(%s,%s,%s,%s,%s)""",
                (key, cid, owner, stage, notify),
            )
            if notify:
                _send(
                    db,
                    key,
                    owner,
                    "assigned",
                    "Вам назначен рейс. Откройте «Мои рейсы».",
                )
        elif STAGES.index(stage) > STAGES.index(previous["stage"]):
            db.execute(
                "UPDATE courier_state026 SET stage=%s,seq=seq+1,remind=false WHERE board_key=%s",
                (stage, key),
            )
        elif (
            not hold_push and previous["remind"]
            and previous["stage"] == "assigned"
            and now - previous["assigned_at"] >= timedelta(minutes=30)
        ):
            db.execute(
                "UPDATE courier_state026 SET remind=false WHERE board_key=%s", (key,)
            )
            _send(
                db, key, owner, "reminder", "Рейс ждёт принятия. Проверьте назначение."
            )
    for previous in old.values():
        if previous["stage"] != "delivered" and (sheets_fresh or previous["cid"].startswith("native:")):
            _retire(db, previous)


def _retire(db, previous):
    key = previous["board_key"]
    from api import courier_pool
    if courier_pool.enabled():
        courier_pool.withdraw_ready(db,key)
    db.execute("DELETE FROM courier_state026 WHERE board_key=%s", (key,))
    db.execute(
        """UPDATE notifications SET read_at=now() WHERE entity_id=%s AND read_at IS NULL
      AND kind LIKE 'courier.%%' AND kind<>'courier.cancelled'""",
        (UUID(key),),
    )


def _revision(state, row, meta):
    return exchange._digest(
        [
            state["generation"],
            state["seq"],
            meta,
            row["status"],
            row.get("day"),
            row.get("address"),
            row.get("doc"),
        ]
    )


def _options(db, state, row, data, profile, drivers, held):
    meta = data.get("exchange_versions", {}).get(row["number"], {})
    is_native = bool(row.get("nativeDelivery") or meta.get("native"))
    expected_cid = meta.get("cid") or (f"native:{row.get('driver')}" if is_native else None)
    if not _live(row, meta) or state["cid"] != expected_cid:
        return None
    stage = state["stage"]
    result = {k: state[k] for k in ("stage", "note", "transfer")}
    result.update(actions=[], revision=_revision(state, row, meta))
    if stage == "delivered":
        return result
    key = row["id"]
    driver_ok = (
        row.get("driver") in DRIVER.values()
        if is_native
        else any(c["name"] == row["driver"] and c["id"] == meta["cid"] for c in drivers)
    )
    if (
        key in held
        or (not is_native and not exchange._fresh(data.get("sheetsAt")))
        or row.get("different")
        or not driver_ok
        or row.get("market") in ("cancelled", "returned", "partially_returned")
    ):
        result["hint"] = "Сверьте назначение и статус. Дождитесь обновления доставки."
        return result
    if profile in DRIVER:
        if state["transfer"]:
            return result
        action = NEXT[STAGES.index(stage)]
        result["actions"] = ["note", "transfer"]
        if action == "depart" and (
            row.get("invoiceReview")
            or not row.get("address")
            or (row["channel"] == "Дилеры" and not exchange.has_document(db, row))
            or db.execute(
                """SELECT 1 FROM logistics_orders024 x JOIN order_links l USING(source,account_key,external_id)
                JOIN orders o ON o.id=l.order_id
                WHERE x.board_key=%s AND (o.state<>'open' OR EXISTS (
                  SELECT 1 FROM warehouse_jobs w WHERE w.order_id=o.id AND w.state<>'shipped'))""",
                (key,),
            ).fetchone()
            or any(
                t["state"] != "in_transit" or t["order_state"] != "open"
                for t in exchange._linked(db, row["number"])
                if "-" in t["target"]
            )
        ):
            result["hint"] = (
                "Перед выездом уточните адрес, накладную и отгрузку у менеджера."
            )
        else:
            result["actions"].insert(0, action)
        if "deliver" not in result["actions"]:
            result["actions"].append("deliver")
    elif state["transfer"] and (
        profile in LEADS or profile in OPS.get(row["channel"], [])
    ):
        result["actions"] = ["decline"]
    return result


def _assembly_marks(data):
    """Display only. A journal entry cannot authorize departure or change a trip."""
    # The legacy order column also contains literal 1C invoice references.
    # Require a single record across the whole board, not just this driver's rows.
    owners = defaultdict(set)
    for r in data["rows"]:
        owners[str(r["number"]).strip()].add(r["id"])
        cb = str(r.get("cb") or "").strip()
        if invoice(cb):
            owners[cb].add(r["id"])
    marks = {}
    for row in data.get("warehouse") or []:
        if not isinstance(row, list) or len(row) != 4:
            continue
        number = str(row[1] or "").strip()
        if not number or len(owners.get(number, ())) != 1:
            continue
        key = next(iter(owners[number]))
        if key in marks:
            marks[key] = None  # Split or repeated entries are ambiguous.
        elif sheet_date(row[3]):
            marks[key] = "shipped"
        elif sheet_date(row[2]):
            marks[key] = "packed"
        else:
            marks[key] = None
    return marks


def decorate(s, board, data, profile):
    if not enabled() or profile not in (*DRIVER, *LEADS, *exchange.SOURCES):
        return
    states = {
        item["board_key"]: item
        for item in s.db.execute("SELECT * FROM courier_state026")
    }
    delivered_at = {
        item["board_key"]: item["at"]
        for item in s.db.execute(
            """SELECT board_key, max(created_at) AS at FROM courier_events026
               WHERE action='deliver' AND stage='delivered' GROUP BY board_key"""
        )
    }
    held = {
        item["target"]
        for item in s.db.execute(
            "SELECT target FROM exchange_jobs021 WHERE state=ANY(%s)",
            (list(exchange.HELD),),
        )
    }
    drivers = exchange._drivers(s.db)
    source = {r["id"]: r for r in data["rows"]}
    marks = _assembly_marks(data) if profile in DRIVER else {}
    wh_states = {
        item["board_key"]: item["state"]
        for item in s.db.execute(
            """SELECT x.board_key, w.state
               FROM logistics_orders024 x
               JOIN order_links l USING(source, account_key, external_id)
               JOIN LATERAL (
                   SELECT wj.state FROM warehouse_jobs wj
                   JOIN document_versions dv ON dv.id = wj.document_version_id
                   WHERE wj.order_id = l.order_id
                   ORDER BY dv.created_at DESC, wj.id DESC LIMIT 1
               ) w ON true"""
        )
    }
    for r in board["rows"]:
        if r["id"] in wh_states:
            r["warehouseState"] = wh_states[r["id"]]
        record = states.get(r["id"])
        if not record or (profile in DRIVER and record["owner_id"] != s.id):
            continue
        control = _options(s.db, record, source[r["id"]], data, profile, drivers, held)
        # Курьер отметил «вручено»: рейс закрыт для курьера, даже если строка доставки
        # ещё «Новый» или Ozon ещё «в пути» (как в прежней программе доставки).
        if not control and record["stage"] == "delivered":
            control = {k: record[k] for k in ("stage", "note", "transfer")}
            control.update(actions=[])
        if control and record["stage"] == "delivered":
            at = delivered_at.get(r["id"])
            if at:
                control["deliveredAt"] = at.astimezone(MSK).strftime("%d.%m.%Y %H:%M")
            r["courierDelivered"] = True
        if control:
            if marks.get(r["id"]) and not source[r["id"]].get("invoiceReview"):
                control["assembly"] = marks[r["id"]]
            if r["id"] in wh_states:
                control["warehouseState"] = wh_states[r["id"]]
            r["courier026"] = control
    from api import courier_pool
    courier_pool.decorate(s, board, data, profile, states, held)
    board["courierVersion"] = exchange._digest(
        [(r["id"],r.get("courier026"),r.get("pool"),r.get("warehouseState")) for r in board["rows"]]
    )


class Command(BaseModel, extra="forbid"):
    request_id: UUID
    revision: str = Field(pattern="^[a-f0-9]{64}$")
    action: Literal[
        "accept", "agree", "depart", "arrive", "deliver", "note", "transfer", "decline"
    ]
    text: str = Field(default="", max_length=400)
    confirmed: StrictBool = False


@router.post("/api/company/courier/{key}")
def act(key: str, body: Command, s: User):
    db = s.db
    exchange._require(enabled(), 503)
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    profile = sources020.access_profile(s)
    board = sources020.scoped(s, lock=True, courier=True)
    row = next((r for r in board["rows"] if r["id"] == key), None)
    exchange._require(row, 404)
    exchange._require((profile in DRIVER) == (body.action != "decline"), 403)
    fingerprint = exchange._digest([s.id, key, body.model_dump(mode="json")])
    prev = db.execute(
        "SELECT fingerprint,stage FROM courier_events026 WHERE request_id=%s",
        (body.request_id,),
    ).fetchone()
    if prev:
        exchange._require(prev["fingerprint"] == fingerprint)
        return {"stage": prev["stage"]}
    control = row.get("courier026")
    action = body.action
    exchange._require(
        control
        and control["revision"] == body.revision
        and action in control["actions"]
    )
    text = body.text.strip()
    exchange._require(
        bool(text) == (action in ("transfer", "note"))
        and body.confirmed == (action == "deliver"),
        422,
    )
    stage = control["stage"] if action not in NEXT else STAGES[NEXT.index(action) + 1]
    transfer = (
        text
        if action == "transfer"
        else ""
        if action == "decline"
        else control["transfer"]
    )
    state = db.execute(
        """UPDATE courier_state026 SET seq=seq+1,stage=%s,transfer=%s,note=%s,
        remind=remind AND %s='assigned' AND %s=''
        WHERE board_key=%s RETURNING generation,owner_id""",
        (
            stage,
            transfer,
            text if action == "note" else control["note"],
            stage,
            transfer,
            key,
        ),
    ).fetchone()
    db.execute(
        """INSERT INTO courier_events026(request_id,board_key,generation,actor_id,fingerprint,action,stage,note)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            body.request_id,
            key,
            state["generation"],
            s.id,
            fingerprint,
            action,
            stage,
            text,
        ),
    )
    if action == "transfer":
        _managers(
            db,
            row,
            "transfer",
            "Курьер просит передать рейс. Проверьте причину в карточке.",
        )
    elif action == "deliver":
        actor_row = db.execute("SELECT display_name FROM staff WHERE id=%s", (s.id,)).fetchone()
        courier_name = (actor_row["display_name"] if actor_row else None) or row.get("driver") or "Курьер"
        cb_label = row.get("cb") or row.get("number") or key
        notify_yunus_delivered(
            db,
            courier_name=courier_name,
            cb_or_number=cb_label,
            address=row.get("address") or "",
            channel=row.get("channel") or "",
            entity_id=key,
            link_tab="delivery",
        )
        _managers(
            db,
            row,
            "delivered",
            f"Курьер {courier_name} доставил {cb_label} ({row.get('address') or 'адрес не указан'}).",
            exclude=(YUNUS_ID,),
        )
    elif action == "decline":
        _send(
            db,
            key,
            state["owner_id"],
            "declined",
            "Передача отклонена. Рейс остаётся за вами.",
        )
    if action == "accept":
        db.execute(
            """UPDATE notifications SET read_at=now() WHERE staff_id=%s AND entity_id=%s
         AND kind IN ('courier.assigned','courier.reminder') AND read_at IS NULL""",
            (s.id, UUID(key)),
        )
    return {"stage": stage}
