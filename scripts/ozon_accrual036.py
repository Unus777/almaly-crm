"""Reconcile Ozon's posting-level accruals without affecting delivery sync."""

import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx


def _read(client, path, body, field):
    response = client.post("/v1/finance/accrual/" + path, json=body)
    response.raise_for_status()
    data = response.json()
    # These methods have no continuation parameter. Never treat a partial response as final.
    if not isinstance(data, dict) or any(
        data.get(k) for k in ("has_next", "next_cursor", "last_id")
    ):
        raise ValueError("incomplete response")
    rows = data.get(field)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("invalid accrual list")
    return rows


def _rub(value):
    text = str(value)
    if not re.fullmatch(r"-?(?:\d{1,13}(?:\.\d{1,6})?|\.\d{1,6})", text):
        raise ValueError("invalid amount")
    return Decimal(text)


def _quantity(qty):
    if not re.fullmatch(r"[1-9]\d{0,7}", str(qty)):
        raise ValueError("invalid quantity")
    return int(qty)


def _read_types(client):
    types = {}
    for item in _read(client, "types", {}, "accrual_types"):
        key = str(item["id"])
        name = item["name"].strip()
        label = (item.get("description") or name).strip()
        if key in types or not name or not label:
            raise ValueError("invalid accrual type")
        types[key] = (name.lower(), label)
    if not types:
        raise ValueError("empty accrual types")
    return types


def _reconcile(order, charges, types, *, daily=False):
    items = order["items"]
    if not items or not isinstance(charges, list):
        return None
    with_sku = any(p.get("sku") for p in items)
    expected = Counter()
    for item in items:
        qty, price = _quantity(item["qty"]), _rub(item["price"])
        if price <= 0 or (with_sku and not item.get("sku")):
            return None
        expected[(str(item["sku"]) if with_sku else "", qty, qty * price)] += 1

    sales = sum(qty * amount for (_, _, amount), qty in expected.items())
    amounts = Counter()
    delivery = None
    has_ads = False
    sold, commissioned, seen = Counter(), Counter(), set()
    acquiring = Counter()
    committed_skus = set()
    commission, service = Decimal(0), Decimal(0)
    extras = False
    for line in charges:
        type_id = str(line["type_id"])
        name, label = types[type_id]
        money = line["accrued"]
        if money.get("currency") not in ("RUB", "RUR"):
            return None
        amount = _rub(money["amount"])
        sku = str(line.get("sku") or "")
        identity = (
            type_id,
            sku,
            line.get("accrual_date"),
            amount,
            line.get("quantity"),
        )
        if identity in seen or re.search(
            "return|cancel|возврат|отмен", name + " " + label.lower()
        ):
            return None
        seen.add(identity)
        item = sku if with_sku else ""
        if name == "saleamount":
            qty = _quantity(line["quantity"])
            basis = qty * _rub(line["seller_price"]["amount"]) if daily else amount
            if amount <= 0:
                return None
            # /by-day can offset Ozon's discount against the signed commission.
            # Keep both actual lines, compare only the net with the seller basis.
            commission += basis - amount
            sold[(item, qty, basis)] += 1
        elif name == "salecommission":
            price = line["seller_price"]
            if amount >= 0 or price.get("currency") not in ("RUB", "RUR"):
                return None
            qty = _quantity(line["quantity"])
            commissioned[(item, qty, qty * _rub(price["amount"]))] += 1
            committed_skus.add(sku)
            commission -= amount
        elif name == "rfbsservicefee":
            if amount >= 0 or service:
                return None
            service -= amount
        elif (
            name in ("rfbsbuyerdelivery", "rfbsclientdeliverycharge")
            or label.lower() == "перечисление за доставку от покупателя"
        ):
            if amount <= 0 or delivery is not None:
                return None
            delivery = amount
            continue
        elif amount > 0 and not re.search("acquir|compens|payperclick|advertis", name):
            # Unknown credits could be delivery income and would inflate product proceeds.
            return None
        elif "acquir" in name or label.lower() == "эквайринг":
            acquiring[sku] += amount
        else:
            extras = True
        if re.search(
            "payperclick|payperorder|advertis|promotion|stencil|маркетинг|реклам|оплата за (клик|заказ)",
            name + " " + label.lower(),
        ):
            has_ads = True
        amounts[label] += amount

    if (
        commissioned != expected
        or (sold and sold != expected)
        or not 0 < commission < sales
    ):
        return None
    if not service and not order.get("fbs"):
        return None
    # Ozon normally returns only SaleCommission and RfbsServiceFee here.
    # Acquiring can instead be charged to the parent order in the daily report.
    if not sold or not acquiring:
        if acquiring or extras:
            return None
        return {
            "complete": False,
            "commission": float(commission),
            "service": float(service),
            "fees": float(commission + service),
            "sales": float(sales),
            "details": [],
        }
    if set(acquiring) != committed_skus or any(v >= 0 for v in acquiring.values()):
        return None
    return {
        "payout": float(sum(amounts.values())),
        "details": [
            {"label": label, "amount": float(value)} for label, value in amounts.items()
        ],
        "deliveryIncome": float(delivery) if delivery is not None else None,
        "hasAds": has_ads,
        "complete": True,
        "sales": float(sales),
        "commission": float(commission),
        "service": float(service),
    }


def _eligible(orders):
    numbers = Counter(o.get("number") for o in orders)
    return {
        o["number"]: o
        for o in orders
        if o.get("status") == "delivered"
        and not o.get("conditional")
        and re.fullmatch(r"[0-9]+-[0-9]+-[0-9]+", str(o.get("number")))
        and numbers[o["number"]] == 1
    }


def load(client, orders, *, types=None):
    """Only return confirmed postings. Missing entries remain estimates, never zero payouts."""
    eligible = _eligible(orders)
    if not eligible:
        return {}
    result = {}
    try:
        types = types if types is not None else _read_types(client)
        keys = list(eligible)
        for offset in range(0, len(keys), 200):
            batch = keys[offset : offset + 200]
            rows = _read(
                client, "postings", {"posting_numbers": batch}, "posting_accruals"
            )
            counts = Counter(r["posting_number"] for r in rows)
            for row in rows:
                number = row["posting_number"]
                if number not in batch or counts[number] != 1:
                    continue
                try:
                    settled = _reconcile(eligible[number], row["accruals"], types)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if settled:
                    result[number] = settled
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        # Stop on rate limits or unavailable finance access. Keep earlier verified batches.
        pass
    return result


_MSK = timezone(timedelta(hours=3))
_INVALID = (ValueError, KeyError, TypeError, AttributeError, ArithmeticError)


def _money(value):
    if value["currency"] not in ("RUB", "RUR"):
        raise ValueError("foreign currency")
    return _rub(value["amount"])


def _day_lines(row, types):
    """Project only a checked set of financial fields. Never cache raw API responses."""
    total = _money(row["total_amount"])
    lines = []

    def fee(entry, sku="", default=None):
        name, label = types[str(entry["type_id"])]
        amount = (
            _money(entry["accrued"]) if entry.get("accrued") is not None else default
        )
        if amount is None:
            raise ValueError("missing fee")
        lines.append([name, label, sku, str(amount), None, None])
        return amount

    category = row["accrued_category"]
    if category == "POSTING":
        for product in row["posting"]["products"]:
            sku = str(int(product["sku"]))
            c = product["commission"]
            sale = _money(c["sale_amount"])
            price = _money(c["seller_price"])
            rate = _money(c.get("sale_commission") or c["commission"])
            if price <= 0 or sale <= 0 or sale + rate <= 0:
                raise ValueError("invalid realization")
            qty = product.get("quantity")
            if qty is None and sale % price == 0:
                qty = int(sale / price)
            qty = _quantity(qty)
            if sale + rate >= price * qty:
                raise ValueError("invalid commission")
            lines.append(
                ["saleamount", "Реализация товара", sku, str(sale), qty, str(price)]
            )
            lines.append(
                [
                    "salecommission",
                    "Комиссия за продажу",
                    sku,
                    str(rate),
                    qty,
                    str(price),
                ]
            )
            delivery = product.get("delivery") or {}
            subtotal = sum(fee(item, sku) for item in delivery.get("services") or [])
            if delivery.get("total_accrued") and subtotal != _money(
                delivery["total_accrued"]
            ):
                raise ValueError("unreconciled delivery")
    elif category == "ITEM":
        for entry in row["item_fees"]["fees"]:
            for item in entry["fees"]:
                fee(item, str(int(entry["sku"])))
    elif category == "NON_ITEM":
        fee(row["non_item_fee"], default=total)
    elif category == "CONTAINER_FEES":
        for item in row["container_fees"]["fees"]:
            fee(item)
    if not lines or sum(_rub(line[3]) for line in lines) != total:
        raise ValueError("unreconciled accrual")
    return lines


def _fetch_day(client, day, types, units):
    cursor, seen, rows = "", set(), {}
    while True:
        if cursor in seen or len(seen) >= 100:
            raise ValueError("invalid cursor")
        seen.add(cursor)
        time.sleep(0.15)
        response = client.post(
            "/v1/finance/accrual/by-day", json={"date": day, "last_id": cursor}
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data["accruals"], list):
            raise TypeError("missing accruals")
        for row in data["accruals"]:
            unit = row.get("unit_number")
            if unit not in units:
                continue
            aid = str(int(row["accrual_id"]))
            try:
                lines = _day_lines(row, types)
            except _INVALID:
                # Unknown fees or malformed amounts block only the affected order.
                lines = None
            if aid in rows and rows[aid] != [unit, lines]:
                raise ValueError("conflicting accrual")
            rows[aid] = [unit, lines]
        cursor = data.get("last_id") or ""
        if not isinstance(cursor, str) or data.get("has_next") and not cursor:
            raise ValueError("incomplete page")
        if not cursor:
            return rows


def _match_days(orders, created, units, days, dates):
    charges, types, seen, blocked = defaultdict(list), {}, {}, set()
    covered = set()
    # A gap can hide later expenses or a reversal. Only settle contiguous dates.
    for day in dates:
        if day not in days:
            break
        covered.add(day)
        for aid, (unit, lines) in days[day]["rows"].items():
            candidates = units.get(unit, {})
            if not candidates:
                continue
            if aid in seen or not lines:
                blocked.update(candidates)
                blocked.update(seen.get(aid, ()))
                continue
            seen[aid] = candidates
            for name, label, sku, amount, qty, price in lines:
                matches = [
                    num for num, skus in candidates.items() if not sku or sku in skus
                ]
                if len(matches) != 1:
                    blocked.update(candidates)
                    continue
                num = matches[0]
                if num not in created or day < created[num]:
                    continue
                types[name] = (name, label)
                charges[num].append(
                    {
                        "type_id": name,
                        "sku": sku,
                        "quantity": qty,
                        "accrual_date": day,
                        "accrued": {"amount": amount, "currency": "RUB"},
                        "seller_price": {"amount": price, "currency": "RUB"},
                    }
                )
    result = {}
    for num, lines in charges.items():
        if num in blocked or num not in orders or created[num] not in covered:
            continue
        try:
            row = _reconcile(orders[num], lines, types, daily=True)
            if row and row["complete"]:
                result[num] = row
        except _INVALID:
            continue
    return result


def load_days(client, orders, cache, today, limit=3, *, types=None):
    """Return (confirmed posting payouts, JSON cache). Re-read recent days at most every 3h."""
    now = today.timestamp() if isinstance(today, datetime) else time.time()
    if isinstance(today, datetime):
        today = (today.astimezone(_MSK) if today.tzinfo else today).date()
    elif isinstance(today, str):
        today = date.fromisoformat(today)
    created, units = {}, defaultdict(dict)
    for order in orders:
        try:
            num = order["number"]
            if not re.fullmatch(r"[0-9]+-[0-9]+-[0-9]+", num):
                continue
            parent = order.get("order_number") or num.rsplit("-", 1)[0]
            if parent != num.rsplit("-", 1)[0]:
                continue
            stamp = datetime.fromisoformat(order["created"])
            start = (stamp.astimezone(_MSK) if stamp.tzinfo else stamp).date()
            skus = {str(int(item["sku"])) for item in order["items"]}
            if skus and start <= today:
                units[num][num] = units[parent][num] = skus
                created[num] = start.isoformat()
        except _INVALID:
            continue
    if not created:
        return {}, {}
    age = min(90, (today - date.fromisoformat(min(created.values()))).days + 1)
    dates = [(today - timedelta(days=i)).isoformat() for i in range(age)]
    days, due = {}, []
    for i, day in enumerate(dates):
        stored = cache.get(day) if isinstance(cache, dict) else None
        if (
            isinstance(stored, dict)
            and isinstance(stored.get("rows"), dict)
            and type(stored.get("at")) in (int, float)
        ):
            days[day] = stored
            ttl = 3 if i <= 1 else 12 if i <= 7 else 168
            if 0 <= now - stored["at"] < ttl * 3600:
                continue
        due.append(day)
    try:
        batch = due[: max(0, limit)]
        if batch:
            types = types if types is not None else _read_types(client)
            for day in batch:
                rows = _fetch_day(client, day, types, units)
                days[day] = {"at": int(now), "rows": rows}
    except (httpx.HTTPError, OSError, *_INVALID):
        pass
    try:
        return _match_days(_eligible(orders), created, units, days, dates), days
    except _INVALID:
        return {}, {}
