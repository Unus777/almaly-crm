"""018. Read shipments and fetch individual attachments. No CRM DB."""

import json
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parent
DELIVERY = ROOT / "ozon-unit-calc"
PRIVATE = PROJECT / ".local/company-read"
CLIENT = "4749692"
OZON = "https://api-seller.ozon.ru/v4/posting/fbs/list"
OZON_GET = "https://api-seller.ozon.ru/v3/posting/fbs/get"
DETAIL_LIMIT = 16
DETAIL_SECONDS = 15
MOSCOW = timezone(timedelta(hours=3))
ACTIVE = {
    "awaiting_registration",
    "acceptance_in_progress",
    "awaiting_approve",
    "awaiting_packaging",
    "awaiting_deliver",
    "not_accepted",
    "delivering",
    "driver_pickup",
    "sent_by_seller",
}


def value(path, key):
    text = path.read_text()
    m = re.search(
        r"(?m)^\s*(?:(?:const|var)\s+)?" + key + r"\s*=\s*['\"]?([^'\"\s;]+)", text
    )
    if not m:
        raise ValueError("config")
    return m[1]


def request(url, body, headers):
    from scripts.logistics024 import PRICES

    marketplace = url in (OZON, OZON_GET, PRICES)
    if not marketplace and (
        not re.fullmatch(r"https://script.google.com/macros/s/[\w-]+/exec", url)
        or body.get("action") != "get_doc"
        or set(body) != {"action", "key", "posting"}
    ):
        raise ValueError("request")
    timeout = 5 if url in (OZON_GET, PRICES) else 35
    with httpx.Client(
        timeout=timeout, trust_env=False, follow_redirects=False
    ) as client:
        response = client.post(url, content=json.dumps(body).encode(), headers=headers)
        if not marketplace and response.status_code in (302, 303):
            target = response.headers["location"]
            dest = urlparse(target)
            if (dest.scheme, dest.netloc, dest.path) != (
                "https",
                "script.googleusercontent.com",
                "/macros/echo",
            ):
                raise ValueError("redirect")
            response = client.get(target)
        response.raise_for_status()
        return response.json()


def script(url, body):
    data = request(url, body, {"Content-Type": "text/plain;charset=utf-8"})
    if data.get("ok") is not True:
        raise ValueError("access")
    return data


def document(posting):
    url = value(DELIVERY / "pages/config.js", "SCRIPT_URL")
    key = value(DELIVERY / ".env", "DELIVERY_ADMIN_KEY")
    body = {"action": "get_doc", "key": key, "posting": posting}
    return script(url, body)["result"]


def _headers(config):
    if config is None:
        env = ROOT / "almaly-control-center/.env"
        config = {k: value(env, k) for k in ("OZON_CLIENT_ID", "OZON_API_KEY")}
    if config["OZON_CLIENT_ID"] != CLIENT or not config["OZON_API_KEY"]:
        raise ValueError("account")
    return {
        "Client-Id": CLIENT,
        "Api-Key": config["OZON_API_KEY"],
        "Content-Type": "application/json",
    }


def ozon(config=None, *, since=None, to=None):
    """Read one bounded window for the selected seller, newest first."""
    if since is None and to is None:
        to = datetime.now(UTC).replace(microsecond=0)
        since = to - timedelta(days=90)
    if not all(
        isinstance(d, datetime) and d.utcoffset() is not None for d in (since, to)
    ):
        raise ValueError("ozon_window")
    since, to = since.astimezone(UTC), to.astimezone(UTC)
    if not timedelta() < to - since <= timedelta(days=90):
        raise ValueError("ozon_window")
    headers = _headers(config)
    body = {
        "filter": {"since": since.isoformat(), "to": to.isoformat()},
        "limit": 100,
        "sort_dir": "DESC",
    }
    result, cursors = [], set()
    for _ in range(100):
        page = request(OZON, body, headers)
        if not isinstance(page["postings"], list):
            raise TypeError("schema")
        result.extend(page["postings"])
        if not page.get("has_next"):
            return result
        cursor = page.get("cursor")
        if not cursor or cursor in cursors:
            raise ValueError("cursor")
        cursors.add(cursor)
        body["cursor"] = cursor
    raise ValueError("limit")


def save_private(path, data):
    import os
    from tempfile import NamedTemporaryFile

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(data, ensure_ascii=False).encode())
    os.replace(f.name, path)


def _text(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if "*" in text or "•" in text or text.casefold() in {"скрыто", "скрыт", "-", "—"}:
        return ""
    return text


def _phone(value):
    raw = str(value or "").strip()
    if re.fullmatch(r"\+?[\d\s()\-]+", raw):
        digits = re.sub(r"\D", "", raw)
        if 10 <= len(digits) <= 15 and len(set(digits)) > 1:
            return "+" + digits
    return ""


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return stamp.astimezone(MOSCOW).strftime("%d.%m.%Y, %H:%M")
    except (TypeError, ValueError, OverflowError):
        return ""


def _obj(value):
    return value if isinstance(value, dict) else {}


def route025(row, detail=None):
    """Only delivery metadata from the same posting, never buyer credentials."""
    delivery = _obj(row.get("delivery_method"))
    extra = _obj(detail)
    # The Ozon list returns prr_option as a plain code ("none"/"lift"/"stairs");
    # only the posting detail returns the object with floor and price.
    listed = row.get("prr_option")
    unloading = _obj(listed) or _obj(extra.get("prr_option"))
    if not unloading and isinstance(listed, str) and listed.strip():
        unloading = {"code": listed.strip()}
    if not unloading and isinstance(extra.get("prr_option"), str) and extra["prr_option"].strip():
        unloading = {"code": extra["prr_option"].strip()}
    pin = str(
        _obj(row.get("addressee")).get("pin")
        or _obj(extra.get("addressee")).get("pin")
        or ""
    )
    integration = str(
        row.get("tpl_integration_type") or delivery.get("tpl_provider") or ""
    )
    result = {
        "eligible": integration.lower() not in ("ozon", "доставка ozon")
        and not str(delivery.get("warehouse", "")).startswith("FBS "),
        "ext": pin if re.fullmatch(r"[0-9]{1,12}", pin) else "",
        "warehouse_id": str(delivery.get("warehouse_id") or ""),
        "unload": {"lift": "Лифт", "stairs": "По лестнице"}.get(
            unloading.get("code"), ""
        )
        or ("Нет" if unloading.get("code") == "none" else ""),
    }
    if unloading.get("floor") and result["unload"] and unloading.get("code") in ("lift", "stairs"):
        result["unload"] += ", этаж " + str(unloading["floor"])[:6]
    for k, v in (
        ("delivery_rub", row.get("delivery_price") or extra.get("delivery_price")),
        ("lift_rub", unloading.get("price")),
    ):
        if re.fullmatch(r"[0-9]{1,6}(?:[.]0+)?", str(v)):
            result[k] = int(float(v))
    return result


def _destination(row, detail=None):
    from scripts.company_read import coords

    # Never carry buyer fields forward from a previous snapshot. Only the current
    # list response and an exact match from the same seller are eligible.
    customers = [_obj(o.get("customer")) for o in (row, detail or {})]
    people = customers + [_obj(o.get("addressee")) for o in (row, detail or {})]
    addresses = [_obj(c.get("address")) for c in customers]
    analytics = [_obj(o.get("analytics_data")) for o in (row, detail or {})]

    def first(records, key, convert=_text):
        return next((v for r in records if (v := convert(r.get(key)))), "")

    city = first(addresses + analytics, "city")
    street = first(addresses, "address_tail") or first(addresses, "address")
    if city and not re.search(
        r"(?<!\w)" + re.escape(city) + r"(?!\w)", street, re.IGNORECASE
    ):
        street = ", ".join(filter(None, (city, street)))
    point = next(
        (
            pt
            for a in addresses
            if (pt := coords(a.get("latitude"), a.get("longitude")))
        ),
        None,
    )
    dates = [
        first(analytics, "delivery_date_" + part, _stamp) for part in ("begin", "end")
    ]
    return {
        **({"route025": route025(row, detail)} if row.get("status") in ACTIVE else {}),
        "name": first(people, "name"),
        "phone": first(people, "phone", _phone),
        "address": street,
        "pt": point,
        "window": " — ".join(filter(None, dates)),
    }


def _enrich(orders, rows, config):
    pending = [
        number
        for number, order in orders.items()
        if order["status"] in ACTIVE
        and rows[number].get("substatus") != "posting_conditionally_delivered"
        and (
            not all(order[key] for key in ("address", "pt", "phone", "name", "window"))
            # Paid unloading: the detail carries the floor and the lift price.
            or (
                isinstance(rows[number].get("prr_option"), str)
                and rows[number]["prr_option"] in ("lift", "stairs")
            )
            or (
                isinstance(rows[number].get("prr_option"), dict)
                and rows[number]["prr_option"].get("code") in ("lift", "stairs")
                and not (order.get("route025") or {}).get("lift_rub")
            )
        )
    ]
    if not pending:
        return
    headers = _headers(config)
    deadline = time.monotonic() + DETAIL_SECONDS
    for number in pending[:DETAIL_LIMIT]:
        if time.monotonic() >= deadline:
            break
        try:
            response = request(
                OZON_GET,
                {"posting_number": number, "with": {"analytics_data": True}},
                headers,
            )
            detail = _obj(_obj(response).get("result"))
            if detail.get("posting_number") != number:
                continue
            if detail.get("status") and detail["status"] not in ACTIVE:
                continue
            orders[number].update(_destination(rows[number], detail))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403, 429):
                break
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
        ):
            continue


def price024(price):
    if isinstance(price, dict):
        if price.get("currency", "RUB") not in ("RUB", "RUR"):
            return {}
        price = price.get("amount")
    return (
        {"price": str(price)}
        if re.fullmatch(r"[0-9]{1,10}(?:[.][0-9]{1,6})?", str(price))
        else {}
    )


def order_ozon(row):
    """Project a single list response. No network calls or previous customer data."""
    from scripts.logistics024 import metadata

    code = str(row["posting_number"] or "").strip()
    if not code or not isinstance(row.get("status"), str) or not row["status"]:
        raise ValueError("schema")
    return {
        "number": code,
        **metadata(row),
        "status": "delivered"
        if row.get("substatus") == "posting_conditionally_delivered"
        else row["status"],
        "created": row.get("in_process_at"),
        **_destination(row),
        "items": [
            {
                "name": p.get("name"),
                "offer": p.get("offer_id"),
                "qty": p.get("quantity"),
                **price024(p.get("price")),
            }
            for p in row.get("products") or []
        ],
    }


def refresh_ozon(directory=None, config=None):
    result = {}
    rows = {}
    for row in ozon() if config is None else ozon(config):
        order = order_ozon(row)
        code = order["number"]
        if code in result:
            raise ValueError("duplicate")
        rows[code] = row
        result[code] = order
    if not result:
        raise ValueError("empty")
    _enrich(result, rows, config)
    snapshot = {"asof": datetime.now(UTC).isoformat(), "orders": list(result.values())}
    path = (directory or PRIVATE) / "ozon.json"
    if config is not None and any(r.get("order_number") for r in rows.values()):
        from scripts import economy036

        economy036.refresh_ozon(snapshot, rows, path, config)
    save_private(path, snapshot)
    return len(result)
