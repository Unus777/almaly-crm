"""Delivering Ozon visibility: keep in-transit orders active, surface trips without a
delivery row as unassigned, CRM-only courier assignment, date/badge metadata. No external writes."""

import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from api import sources020
from api.rest import User
from scripts.access019 import DRIVER

router = APIRouter()
MSK = timezone(timedelta(hours=3))
ASSIGNERS = {"director", "operations", "yunus", "office", "coordinator"}
MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
DELIVERED = {"доставлен", "delivered", "done", "завершён", "завершен"}
MISMATCH_NOTE = "В пути на Ozon, в доставке Доставлен"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.ozon_assign028(
        board_key text PRIMARY KEY,
        courier text NOT NULL,
        courier_id uuid NOT NULL REFERENCES crm.staff,
        actor_id uuid NOT NULL REFERENCES crm.staff,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now())""")


def _ready(db):
    rec = db.execute("SELECT to_regclass('crm.ozon_assign028') AS reg").fetchone()
    return bool(rec and rec["reg"])


def _driver(value):
    name = str(value or "").strip()
    return "" if not name or re.fullmatch(r"(?i)не\s+назначен|без\s+курьера|[-–—]", name) else name


def apply_assignments(db, data):
    """Overlay CRM courier assignments onto Ozon rows that still have no courier in the source."""
    if not isinstance(data, dict) or not _ready(db):
        return
    saved = {r["board_key"]: r["courier"] for r in db.execute("SELECT board_key, courier FROM crm.ozon_assign028")}
    if not saved:
        return
    versions = data.get("exchange_versions")
    for row in data.get("rows") or []:
        target = saved.get(row.get("id"))
        if not target or row.get("channel") != "Ozon" or _driver(row.get("driver")):
            continue
        row["driver"] = target
        row["delivery"] = True
        row["crmAssigned"] = True
        if isinstance(versions, dict):
            meta = versions.get(row.get("number"))
            if not isinstance(meta, dict):
                meta = versions[row.get("number")] = {}
            meta["cid"] = "native:" + target
            meta.setdefault("blocked", False)
            meta["native"] = True


def _iso(day, month, year):
    try:
        return datetime(int(year), int(month), int(day)).date().isoformat()
    except ValueError:
        return ""


def _window(value):
    found = re.findall(r"(\d{2})\.(\d{2})\.(\d{4})", str(value or ""))
    days = [d for d in (_iso(*f) for f in found) if d]
    if not days:
        return "", ""
    return days[0], days[-1]


def _day(value):
    text = str(value or "").strip()
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else ""


def _has_cb(row):
    cb = str(row.get("cb") or "").strip()
    return bool(cb) and cb != str(row.get("number") or "") and bool(re.search(r"(?i)цб", cb))


def _label(iso):
    try:
        d = datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return ""
    return f"{d.day} {MONTHS[d.month - 1]}"


def _bucket(row, today):
    day = _day(row.get("day"))
    start, end = _window(row.get("window"))
    if day:
        date = day
        bucket = "today" if day == today else "overdue" if day < today else "other"
        return date, bucket
    if start:
        if start <= today <= (end or start):
            return today, "today"
        if (end or start) < today:
            return end or start, "overdue"
        return start, "other"
    return "", "none"


def _delivering(row):
    return (
        row.get("channel") == "Ozon"
        and str(row.get("market") or row.get("status") or "").lower() == "delivering"
        and not row.get("conditional")
    )


def decorate(result):
    today = datetime.now(MSK).date().isoformat()
    for row in result.get("rows") or []:
        if row.get("channel") == "Заявки":
            continue
        ozon_delivering = _delivering(row)
        status = str(row.get("status") or "").strip().lower()
        mismatch = bool(
            ozon_delivering
            and row.get("delivery")
            and not row.get("fbs")
            and status in DELIVERED
            and status not in ("отменён", "отменен", "cancelled")
        )
        if mismatch:
            row["deliveryStatus"] = row.get("status")
            row["active"] = True
            row["status"] = "В пути"
            row["ozon_status_mismatch"] = True
            row["status_mismatch"] = True
            row["mismatchNote"] = MISMATCH_NOTE
        if (
            ozon_delivering
            and row.get("active")
            and not row.get("delivery")
            and not row.get("fbs")
        ):
            # A delivering Ozon posting without a delivery-table row is an unassigned trip.
            row["delivery"] = True
            row["virtualTrip"] = True
            row.setdefault("driver", "")
        date, bucket = _bucket(row, today)
        row["delivery_date"] = date
        row["date_bucket"] = bucket
        row["date_label"] = _label(date)
        row["has_cb"] = _has_cb(row)
        row["has_courier"] = bool(_driver(row.get("driver")))
        row.setdefault("ozon_status_mismatch", False)
        row["today_msk"] = today
    return result


def _couriers(db):
    rows = db.execute(
        """SELECT s.id, s.identity_subject FROM staff s JOIN staff_roles t ON t.staff_id=s.id
            WHERE s.active AND t.role='courier' AND s.identity_subject=ANY(%s::text[])
            ORDER BY s.identity_subject""",
        (list(DRIVER),),
    ).fetchall()
    return [{"id": str(r["id"]), "name": DRIVER[r["identity_subject"]]} for r in rows]


@router.get("/api/company/ozon-couriers")
def couriers(s: User):
    if sources020.access_profile(s) not in ASSIGNERS:
        raise HTTPException(403, "forbidden")
    return {"couriers": _couriers(s.db)}


class Assign(BaseModel, extra="forbid"):
    courier: Literal["Рашад", "Михаил"]


@router.post("/api/company/ozon-assign/{key}")
def assign(key: str, body: Assign, s: User):
    profile = sources020.access_profile(s)
    if profile not in ASSIGNERS:
        raise HTTPException(403, "forbidden")
    db = s.db
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    from api import courier_pool
    if courier_pool.managed(db,key):
        raise HTTPException(409,"use_courier_pool")
    initialize(db)
    record = db.execute("SELECT data FROM company_sources020 WHERE singleton FOR SHARE").fetchone()
    data = record["data"] if record else {"rows": []}
    from api import courier_handoff

    courier_handoff.apply_overrides(db, data)
    apply_assignments(db, data)
    row = next((r for r in data.get("rows") or [] if r.get("id") == key), None)
    if not row or row.get("channel") != "Ozon":
        raise HTTPException(404, "resource_not_found")
    if row.get("fbs"):
        raise HTTPException(409, "fbs_order")
    if _driver(row.get("driver")) and not row.get("crmAssigned"):
        raise HTTPException(409, "courier_already_assigned")
    if not row.get("active") and not (
        row.get("market") == "delivering" and not row.get("conditional")
    ):
        raise HTTPException(409, "order_closed")
    target = next((c for c in _couriers(db) if c["name"] == body.courier), None)
    if not target:
        raise HTTPException(422, "target_not_active_courier")
    db.execute(
        """INSERT INTO crm.ozon_assign028(board_key, courier, courier_id, actor_id)
           VALUES(%s,%s,%s,%s)
           ON CONFLICT(board_key) DO UPDATE SET courier=excluded.courier,
             courier_id=excluded.courier_id, actor_id=excluded.actor_id, updated_at=now()""",
        (key, target["name"], UUID(target["id"]), s.id),
    )
    return {"ok": True, "courier": target["name"], "message": "Курьер назначен: " + target["name"]}
