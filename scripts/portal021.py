"""Restricted adapter for the existing dealer portal.

The portal has no conditional update. A concurrent change between list and
status can still be overwritten. Never retry a write on an ambiguous result.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urlsplit

import httpx

from scripts.company_read import date, identifier

_NEXT = {"new": "work", "work": "done"}
_MOSCOW = timezone(timedelta(hours=3))


class Conflict(Exception):
    """The snapshot or requested transition was rejected before writing."""


class Uncertain(Exception):
    """The portal could not be read reliably or the write is unconfirmed."""


def _call(config, action, number=None, target=None):
    try:
        url, code = config["url"], config["code"]
        if not re.fullmatch(
            r"https://script\.google\.com/macros/s/[a-zA-Z0-9_-]+/exec", url
        ):
            raise ValueError()
        if not isinstance(code, str) or not code.strip():
            raise ValueError()
        if action == "list":
            body = {"action": "list", "code": code}
        elif action == "track" and number:
            body = {"action": "track", "nos": [number]}
        elif action == "status" and number and target in _NEXT.values():
            body = {"action": "status", "code": code, "no": number, "status": target}
        else:
            raise ValueError()
        with httpx.Client(
            timeout=20, trust_env=False, follow_redirects=False
        ) as client:
            response = client.post(
                url,
                content=json.dumps(body).encode(),
                headers={"Content-Type": "text/plain;charset=utf-8"},
            )
            if response.status_code in (302, 303):
                location = response.headers["location"]
                dest = urlsplit(location)
                if (dest.scheme, dest.netloc, dest.path) != (
                    "https",
                    "script.googleusercontent.com",
                    "/macros/echo",
                ):
                    raise ValueError()
                response = client.get(location)
            response.raise_for_status()
            result = response.json()
            if result.get("ok") is not True:
                raise ValueError()
            return result
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        RecursionError,
        httpx.HTTPError,
        httpx.InvalidURL,
    ):
        # HTTP exceptions may include private URLs, payloads or remote error text.
        raise Uncertain("portal_response") from None


def _orders(config):
    orders = _call(config, "list").get("orders")
    if not isinstance(orders, list) or not all(
        isinstance(o, dict) and type(o.get("no")) in (str, int) and str(o["no"]).strip()
        for o in orders
    ):
        raise Uncertain("portal_list")
    return orders


def check(config) -> dict:
    orders = _orders(config)
    numbers = {str(o["no"]).strip() for o in orders}
    return {"count": len(orders), "unique": len(numbers) == len(orders)}


def _text(value):
    if type(value) not in (str, int, float):
        raise ValueError()
    return str(value).strip().replace("\u00a0", " ").replace("\u202f", " ")


def _day(value):
    # Sheets sends a displayed local date. Apps Script returns received as UTC
    # and preserves an optional leading apostrophe on text dates.
    raw = _text(value).strip("' ")
    if not raw:
        return ""
    if "T" in raw:
        stamp = datetime.fromisoformat(raw)
        if stamp.tzinfo is None:
            raise ValueError()
        return stamp.astimezone(_MOSCOW).date().isoformat()
    day = date(raw)
    if not day:
        raise ValueError()
    return day


def _decimal(value):
    raw = _text(value).replace(",", ".")
    if len(raw) > 24 or not re.fullmatch(
        r"(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:\.[0-9]+)?", raw
    ):
        raise ValueError()
    return Decimal(raw.replace(" ", ""))


def _items(items):
    if not isinstance(items, list) or not items:
        raise ValueError()
    result = []
    for item in items:
        packs, sqm = _decimal(item["packs"]), _decimal(item["sqm"])
        if packs <= 0 or packs != int(packs) or sqm <= 0:
            raise ValueError()
        kg = None if item.get("kg") in (None, "") else _decimal(item["kg"])
        result.append(
            (
                packs,
                sqm,
                kg,
                *(
                    _text(item[k]) if item.get(k) is not None else ""
                    for k in ("art", "name", "format", "wh")
                ),
            )
        )
    return result


def _matches(row, live):
    # Mirror company_sheets.requests_data and company_read.compile_view.
    fields = {
        "name": live["customer"],
        "person": live["person"],
        "address": live["address"] or live["city"],
        "method": live["delivery"],
        "payment": live["payment"],
    }
    if any(_text(row[k]) != _text(v) for k, v in fields.items()):
        return False
    if not _text(row["name"]) or not _text(row["phone"]):
        return False
    if _text(row["phone"]).removeprefix("'") != _text(live["phone"]).removeprefix("'"):
        return False
    if row["created"] != (_day(live["received"]) or _day(live["date"])):
        return False
    if row["day"] != _day(live["ship"]):
        return False
    lines = _items(live["items"])
    if lines != _items(row["items"]):
        return False
    # list omits the two total columns. Recompute them from the order lines.
    packs, area = row["packs"].split(" уп. · ")
    total = sum(p * sqm for p, sqm, *_ in lines)
    return (
        area.endswith(" м²")
        and _decimal(packs) == sum(line[0] for line in lines)
        and _decimal(area[:-3])
        == total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )


def inspect_order(config, *, row) -> str:
    """Read the live status independently of the snapshot's status for reconciliation."""
    try:
        number = row["number"]
        if (
            row["channel"] != "Заявки"
            or row.get("delivery")
            or not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9-]{1,64}", number)
            or row["id"] != identifier("Заявки", number)
        ):
            raise Conflict("portal_identity")
        matches = [o for o in _orders(config) if str(o["no"]).strip() == number]
        if len(matches) != 1 or str(matches[0]["no"]) != number:
            raise Conflict("portal_number")
        live = matches[0]
        if live["status"] not in ("new", "work", "done", "cancel") or not _matches(
            row, live
        ):
            raise Conflict("portal_changed")
        return live["status"]
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
        raise Conflict("portal_fields") from None


def set_status(config, *, row, target) -> str:
    if (
        not isinstance(row, dict)
        or not isinstance(row.get("status"), str)
        or target not in ("work", "done")
        or _NEXT.get(row["status"]) != target
    ):
        raise Conflict("portal_transition")
    if inspect_order(config, row=row) != row["status"]:
        raise Conflict("portal_stale")
    number = row["number"]
    _call(config, "status", number, target)
    statuses = _call(config, "track", number).get("statuses")
    if statuses != {number: target}:
        raise Uncertain("portal_unconfirmed")
    return target
