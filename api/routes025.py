"""Manager actions on one external trip. All writes go through the 021 queue."""

import os
import re
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException

from scripts.live_sources import ACTIVE
from scripts.logistics024 import source_key

EDIT = {"auto", "reschedule", "tariff", "unassign"}
MARKETS = {"Ozon", "Яндекс Маркет"}
ROLES_MONEY = {"director", "operations", "yunus"}


def enabled():
    return os.getenv("CRM_ROUTES_025") == "1" and os.getenv("CRM_EXCHANGE_021") == "1"


def check(ok, code=409):
    if not ok:
        raise HTTPException(code, "route_changed" if code == 409 else "invalid_route")


def initialize(db):
    db.execute("""DO $upgrade$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='crm.exchange_jobs021'::regclass
            AND conname='exchange_action025') THEN
            ALTER TABLE crm.exchange_jobs021 DROP CONSTRAINT IF EXISTS exchange_action022;
            ALTER TABLE crm.exchange_jobs021 ADD CONSTRAINT exchange_action025
              CHECK(action IN ('take','ship','draft','assign','packing','dispatch','auto','reschedule','tariff','unassign','cancel'));
        END IF;
    END $upgrade$""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS route_once025 ON crm.exchange_jobs021
        ((payload->>'number')) WHERE action='dispatch' AND state NOT IN ('conflict','rejected')""")


def ready(db, row, meta, history):
    number = row["number"]
    pattern = (
        r"YM-[1-9][0-9]*"
        if row["channel"] == "Яндекс Маркет"
        else r"[0-9]+-[0-9]+-[0-9]+"
    )
    if (
        row.get("delivery")
        or row.get("doc")
        or meta
        or row.get("fbs")
        or row.get("different")
        or not row.get("active")
        or row.get("market") not in ACTIVE
        or not re.fullmatch(pattern, number)
        or row.get("status_ym") == "PICKUP"
        or not row.get("items")
        or not row.get("route025", {}).get("eligible")
        or any(
            h["action"] == "dispatch" and h["state"] not in ("conflict", "rejected")
            for h in history
        )
    ):
        return False
    if not row.get("address") or not re.fullmatch(
        r"[0-9]{10,15}", re.sub(r"[^0-9]", "", row.get("phone") or "")
    ):
        return False
    return bool(
        db.execute(
            """SELECT 1 FROM logistics_orders024 x
        WHERE (source,account_key,external_id,board_key)=(%s,%s,%s,%s)
          AND NOT EXISTS (SELECT 1 FROM order_links l JOIN orders o ON o.id=l.order_id
              WHERE (l.source,l.account_key,l.external_id)=(x.source,x.account_key,x.external_id)
                AND (o.state<>'open' OR EXISTS (SELECT FROM shipments t WHERE t.order_id=o.id)
                  OR EXISTS (SELECT FROM warehouse_jobs w WHERE w.order_id=o.id AND w.state<>'shipped')))
          AND NOT EXISTS (SELECT 1 FROM company_sources020 s,jsonb_array_elements(s.data->'rows') r
                        WHERE r->>'number'=x.external_id AND r->>'delivery'='true')""",
            (*source_key(row), row["id"]),
        ).fetchone()
    )


def add_options(state, row, meta, links, profile, guard, can_assign):
    if (
        not enabled()
        or guard is not None
        or not row.get("delivery")
        or any("-" in link["target"] for link in links)
    ):
        return
    actions = state["actions"]
    if can_assign:
        actions.append("auto")
    if meta.get("cid") or row["channel"] == "Дилеры":
        actions.append("reschedule")
        if profile in ROLES_MONEY:
            actions.append("tariff")
    if row["channel"] == "Дилеры" and meta.get("cid"):
        actions.append("unassign")
    actions.append("cancel")
    trip = row.get("trip024", {})
    state["route"] = {"day": row.get("day") or ""}
    if "tariff" in actions:
        state["route"].update(
            delivery_rub=trip.get("amount", ""), lift_rub=trip.get("lift", "")
        )


def day(value):
    check(value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), 422)
    try:
        scheduled = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "invalid_day") from None
    today = datetime.now(timezone(timedelta(hours=3))).date()
    check(today <= scheduled <= today + timedelta(days=365), 422)
    return value


def amounts(cmd):
    check(cmd.delivery_rub is not None and cmd.lift_rub is not None, 422)
    return {"delivery": cmd.delivery_rub, "lift": cmd.lift_rub}


def edit(body, ctx, extra):
    _, row, _, meta = ctx
    action = body.action
    allowed = {
        "auto": set(),
        "unassign": set(),
        "reschedule": {"day"},
        "tariff": {"delivery_rub", "lift_rub"},
        "cancel": {"reason"},
    }
    check(extra == allowed[action], 422)
    data = {
        "number": row["number"],
        "ver": meta["ver"],
        "cid": meta["cid"],
        "target": meta["cid"],
    }
    if action == "auto":
        data["target"] = "auto"
    if action == "unassign":
        check(row["channel"] == "Дилеры" and meta["cid"])
        data["target"] = ""
    if action == "reschedule":
        data["day"] = day(body.day)
        check(data["day"] != row.get("day"), 422)
    if action == "tariff":
        data.update(amounts(body))
        trip = row.get("trip024") or {}
        check(
            any(
                str(data[k]) != trip.get(field)
                for k, field in (("delivery", "amount"), ("lift", "lift"))
            ),
            422,
        )
    if action == "cancel":
        check(body.reason in {"client", "market", "mistake", "other"}, 422)
        data["reason"] = body.reason
    return data


def dispatch(cmd, state, row, invoice):
    check(
        cmd.model_fields_set
        == {
            "revision",
            "confirmed",
            "request_id",
            "sha256",
            "courier_id",
            "day",
            "delivery_rub",
            "lift_rub",
        },
        422,
    )
    check(
        cmd.courier_id == "auto"
        or any(c["id"] == cmd.courier_id for c in state["couriers"]),
        422,
    )
    return {
        "number": row["number"],
        "day": day(cmd.day),
        "target": cmd.courier_id,
        "invoice": invoice,
        "reference": f"CRM-021-{cmd.request_id}",
        **amounts(cmd),
    }


def confirmed(job, row, meta):
    data = job["payload"]
    action = job["action"]
    if action == "cancel":
        return row["status"] in ("Отменён", "Отменен") and row["id"] == job["target"]
    if (
        row["id"] != job["target"]
        or not meta.get("ver", "").isdecimal()
        or int(meta["ver"]) <= int(data.get("ver", 0))
        or meta.get("cid") != data.get("target")
    ):
        return False
    if action == "dispatch" and meta.get("ref") != data["reference"]:
        return False
    if "day" in data and row.get("day") != data["day"]:
        return False
    if "delivery" in data:
        trip = row.get("trip024") or {}
        if any(
            trip.get(field) != str(data[k])
            for k, field in (("delivery", "amount"), ("lift", "lift"))
        ):
            return False
    return True
