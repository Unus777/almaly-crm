"""Яндекс Маркет, только чтение. Одна DBS-кампания действующей доставки.

POST getBusinessOrders — метод выборки заказов по датам и campaignIds.
https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders/getBusinessOrders
"""

import json
import os
import re
from datetime import UTC, datetime, timedelta, timezone

import httpx

from scripts import live_sources as source

HOST = "https://api.partner.market.yandex.ru"
BUSINESS = 216829992
CAMPAIGN = 149354524
SHOP = "Рэми Керамик"
CHANNEL = "Яндекс Маркет"
SOURCE = "ym_remi"
MOSCOW = timezone(timedelta(hours=3))


def _key(config=None):
    """The legacy default YM_CAMPAIGN_ID is obsolete. Never query it as a fallback."""
    if config is not None or "YM_TOKEN" in os.environ:
        cfg = os.environ if config is None else config
        if cfg.get("YM_CAMPAIGN_ID") != str(CAMPAIGN):
            raise ValueError("market_campaign")
    else:
        cfg = json.loads((source.ROOT / ".mcp.json").read_text())["mcpServers"][
            "yandex-almaly-keramik"
        ]["env"]
    if str(cfg["YM_BUSINESS_ID"]) != str(BUSINESS) or not cfg["YM_TOKEN"]:
        raise ValueError("market_account")
    return cfg["YM_TOKEN"]


def _check_campaign(client):
    res = client.get("/v2/campaigns", params={"businessId": BUSINESS, "limit": 100})
    res.raise_for_status()
    for c in res.json()["campaigns"]:
        if (
            c.get("id") == CAMPAIGN
            and c.get("business", {}).get("id") == BUSINESS
            and c.get("placementType") == "DBS"
            and c.get("apiAvailability") == "AVAILABLE"
        ):
            return
    raise ValueError("market_campaign")


def _pages(client, today):
    # Inclusive start, exclusive end. Exactly 90 calendar days in Moscow time.
    end = today + timedelta(days=1)
    for _ in range(3):
        start = end - timedelta(days=30)
        body = {
            "campaignIds": [CAMPAIGN],
            "fake": False,
            "dates": {
                "creationDateFrom": start.isoformat(),
                "creationDateTo": end.isoformat(),
            },
        }
        params = {"limit": 50}
        seen = set()
        for _page in range(100):
            res = client.post(
                f"/v1/businesses/{BUSINESS}/orders", json=body, params=params
            )
            res.raise_for_status()
            page = res.json()
            if not isinstance(page["orders"], list):
                raise TypeError("market_orders")
            for row in page["orders"]:
                if (
                    row["campaignId"] != CAMPAIGN
                    or row.get("programType", "DBS") != "DBS"
                ):
                    raise ValueError("market_source")
                if not row.get("fake"):
                    yield row
            token = (page.get("paging") or {}).get("nextPageToken")
            if not token:
                break
            if token in seen:
                raise ValueError("market_cursor")
            seen.add(token)
            params = {"limit": 50, "pageToken": token}
        else:
            raise ValueError("market_limit")
        end = start


def _status(row):
    state = row["status"]
    if not isinstance(state, str) or not state:
        raise ValueError("market_status")
    if state == "PROCESSING":
        return (
            "awaiting_deliver"
            if row.get("substatus") in ("READY_TO_SHIP", "SHIPPED")
            else "awaiting_packaging"
        )
    return {
        "DELIVERY": "delivering",
        "PICKUP": "delivering",
        "DELIVERED": "delivered",
        "CANCELLED": "cancelled",
        "RETURNED": "returned",
        "PARTIALLY_RETURNED": "partially_returned",
    }.get(state, state.lower())


def _buyer(client, order_id):
    # Optional enrichment for active orders. The read-only key may not include buyer access.
    try:
        res = client.get(f"/v2/campaigns/{CAMPAIGN}/orders/{order_id}/buyer")
        res.raise_for_status()
        result = res.json().get("result")
        if isinstance(result, dict):
            return result
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return {}


def _address(fields):
    pieces = [
        ("city", ""),
        ("street", ""),
        ("house", "д. "),
        ("block", "к. "),
        ("building", "стр. "),
        ("estate", "вл. "),
        ("apartment", "кв. "),
    ]
    return ", ".join(
        prefix + str(fields[key]) for key, prefix in pieces if fields.get(key)
    )


def _order(row, buyer):
    from scripts.company_read import coords

    delivery = row.get("delivery") or {}
    person = buyer or row.get("buyer") or {}
    location = delivery.get("courier") or delivery.get("pickup") or delivery
    address = location.get("address") or {}
    gps = address.get("gps") or {}
    dates = delivery.get("dates") or {}
    return {
        "number": f"YM-{row['orderId']}",
        "status": _status(row),
        "status_ym": row["status"],
        "route025": {
            "eligible": row["status"] in ("PROCESSING", "DELIVERY")
            and not delivery.get("pickup")
            and delivery.get("type") != "PICKUP",
            "eac_required": str(delivery.get("eacType", "")).upper()
            in ("COURIER_TO_MERCHANT", "CHECKING_BY_MERCHANT"),
        },
        "created": row.get("creationDate"),
        "name": " ".join(
            str(person[k]) for k in ("firstName", "lastName") if person.get(k)
        ),
        "phone": person.get("phone"),
        "address": _address(address),
        "pt": coords(gps.get("latitude"), gps.get("longitude")),
        "day": dates.get("fromDate"),
        "window": "–".join(
            str(dates[k])[:5] for k in ("fromTime", "toTime") if dates.get(k)
        ),
        "items": [
            {
                "name": item.get("offerName"),
                "offer": item.get("offerId"),
                "qty": item.get("count"),
            }
            for item in row.get("items") or []
        ],
    }


def refresh_market(directory=None, config=None):
    """Publish a minimal private snapshot only after all pages pass validation."""
    orders = {}
    financial = {}
    remaining = 30
    today = datetime.now(MOSCOW).date()
    with httpx.Client(
        base_url=HOST,
        headers={"Api-Key": _key() if config is None else _key(config)},
        timeout=30,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        _check_campaign(client)
        for row in _pages(client, today):
            number = str(row["orderId"])
            if not re.fullmatch(r"[1-9][0-9]*", number):
                raise ValueError("market_number")
            if number in orders:
                continue
            buyer = {}
            if remaining and row["status"] in ("PROCESSING", "DELIVERY"):
                remaining -= 1
                buyer = _buyer(client, number)
            orders[number] = _order(row, buyer)
            if config is not None:
                financial[orders[number]["number"]] = row
        if financial:
            from scripts import economy036

            summary = economy036.refresh_market(client, financial)
    path = (directory or source.PRIVATE) / "market.json"
    if not orders and path.exists():
        # A transient empty listing must not erase known orders still in range.
        since = (today - timedelta(days=89)).isoformat()
        previous = json.loads(path.read_text())
        if any(
            not x.get("created") or x["created"][:10] >= since
            for x in previous["orders"]
        ):
            raise ValueError("market_empty")
    snapshot = {
        "asof": datetime.now(UTC).isoformat(),
        "source": SOURCE,
        "campaign": CAMPAIGN,
        "shop": SHOP,
        "orders": list(orders.values()),
    }
    if financial:
        snapshot.update(summary)
    source.save_private(path, snapshot)
    return len(orders)


def market_rows(sheets, market=None):
    """Match only this campaign and exact YM numbers. Return trips stay separate."""
    from scripts.company_read import FINAL, coords, date, identifier

    market = market or {}
    if (
        market.get("campaign", CAMPAIGN) != CAMPAIGN
        or market.get("source", SOURCE) != SOURCE
    ):
        raise ValueError("market_source")
    orders = {}
    for order in market.get("orders", []):
        key = order["number"]
        if not re.fullmatch(r"YM-[0-9]+", key) or key in orders:
            raise ValueError("market_number")
        orders[key] = order
    files = {
        str(n).strip(): {"name": name, "at": at} if mime == "application/pdf" else None
        for n, name, mime, at in sheets.get("docs", [])
    }
    trips = {}
    for r in sheets["delivery"]:
        key = str(r[2]).strip()
        if not re.fullmatch(r"YM-[0-9]+(?:-R)?", key) or r[12] not in (
            "",
            None,
            SOURCE,
        ):
            continue
        if key in trips:
            raise ValueError("market_duplicate")
        trips[key] = r
    result = []
    for number in dict.fromkeys([*trips, *orders]):
        api = orders.get(number, {})
        trip = trips.get(number)
        sent, cb, _, local, driver, day, addr, phone, packs, info, lat, lon, _ = (
            trip or [""] * 13
        )
        meta = {}
        window = ""
        for line in (info or "").splitlines():
            if line.startswith("Время доставки: "):
                window = line.split(": ", 1)[1]
            elif line.startswith("Ozon: "):
                try:
                    decoded = json.loads(line[6:])
                except ValueError:
                    continue
                if isinstance(decoded, dict) and decoded.get("src") in (
                    None,
                    "",
                    SOURCE,
                ):
                    meta = decoded
        market_state = api.get("status", "")
        status = local or market_state
        mismatch = bool(
            local
            and market_state
            and (
                (local == "Доставлен") != (market_state == "delivered")
                or (local in ("Отменён", "Отменен")) != (market_state == "cancelled")
            )
        )
        result.append(
            {
                "id": identifier(CHANNEL, number),
                "channel": CHANNEL,
                "source": SOURCE,
                "shop": SHOP,
                "number": number,
                "status": status,
                "market": market_state,
                "status_ym": api.get("status_ym"),
                "active": status.lower()
                not in FINAL | {"returned", "partially_returned"},
                "delivery": trip is not None,
                "different": mismatch,
                "created": date(sent) or date(api.get("created")),
                "day": date(day) or date(api.get("day")),
                "window": window or meta.get("window") or api.get("window"),
                "driver": driver,
                "cb": cb,
                "address": addr or api.get("address"),
                "name": meta.get("customer") or api.get("name"),
                "phone": phone or api.get("phone"),
                "pt": coords(lat, lon)
                or (
                    api.get("pt")
                    if not addr or addr.strip() == (api.get("address") or "").strip()
                    else None
                ),
                "packs": packs,
                "items": api.get("items") or meta.get("products") or [],
                "doc": files.get(number) if trip else None,
            }
        )
    return result
