"""DBS product proceeds. Keep delivery and customer details out of the product calculation.

https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders/getBusinessOrders
https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders-stats/getOrdersStats
https://yandex.ru/support/marketplace/ru/accounting/market-points
"""

import re
from collections import Counter
from decimal import Decimal

import httpx

from scripts import market020

CHARGES = {
    "FEE": "Размещение товара",
    "AGENCY": "Приём платежа",
    "PAYMENT_TRANSFER": "Перевод платежа",
    "LOYALTY_PARTICIPATION_FEE": "Программа лояльности",
    "AUCTION_PROMOTION": "Буст продаж",
    "ORDER_ASSEMBLY": "Сборка заказа",
    "DELIVERY_TO_BUSINESS_CUSTOMER": "Доставка для бизнеса",
    "AGENCY_COMMISSION_3PL": "Услуги перевозки",
}


def _rub(value):
    if not re.fullmatch(r"-?[0-9]{1,13}(?:\.[0-9]{1,2})?", str(value)):
        raise ValueError("amount")
    return Decimal(str(value))


def _prices(prices, fields=("payment", "cashback", "subsidy")):
    # V1 prices already cover ALL units of the line, including partially paid orders.
    if not isinstance(prices, dict):
        return None
    amounts = []
    for field in fields:
        part = prices.get(field)
        if part is None:
            continue
        if not isinstance(part, dict) or part.get("currencyId") not in ("RUR", "RUB"):
            return None
        try:
            amount = _rub(part.get("value"))
        except ValueError:
            return None
        if amount < 0:
            return None
        amounts.append(amount)
    return sum(amounts) if amounts else None


def _checked_sum(header, lines):
    if not lines or None in lines:
        return header
    subtotal = sum(lines)
    return subtotal if header in (None, subtotal) else None


def price_data(raw):
    """Project only sales totals, separately from delivery. Never combine v1 and v2 subsidies."""
    header = raw.get("prices") or {}
    if not isinstance(header, dict):
        header = {}
    goods = [item for item in raw.get("items") or [] if not item.get("shopServiceType")]
    lines, totals, payments = [], [], []
    for item in goods:
        amount = _prices(item.get("prices"))
        cash = _prices(item.get("prices"), ("payment",))
        qty = item.get("count")
        if type(qty) is not int or qty <= 0:
            qty = amount = cash = None
        totals.append(amount)
        payments.append(cash)
        lines.append(
            {
                "offer": item.get("offerId"),
                "qty": qty,
                "sales": float(amount) if amount is not None else None,
            }
        )
    total = _checked_sum(_prices(header), totals)
    buyer = _checked_sum(_prices(header, ("payment",)), payments)
    # Only an explicit zero confirms zero discounts. Delivery points are separate.
    subsidy = None
    if (
        total is not None
        and buyer is not None
        and total >= buyer
        and (total > buyer or _prices(header, ("cashback", "subsidy")) is not None)
    ):
        subsidy = float(total - buyer)
    delivery = _prices(header.get("delivery"), ("payment", "subsidy"))
    return {
        "sales": float(total) if total is not None else None,
        "buyer": float(buyer) if buyer is not None else None,
        "subsidy": subsidy,
        "vatFree": bool(goods) and all(item.get("vat") == "NO_VAT" for item in goods),
        "deliveryIncome": float(delivery) if delivery is not None else None,
        "prepaid": {"PREPAID": True, "POSTPAID": False}.get(raw.get("paymentType")),
        "lines": lines,
    }


def _reconcile(raw, row):
    if (
        row.get("fake")
        or row["status"] != "DELIVERED"
        or row["currency"] not in ("RUR", "RUB")
        or row["paymentType"] != raw["paymentType"]
    ):
        return None
    prices = price_data(raw)
    if (
        prices["prepaid"] is None
        or prices["sales"] is None
        or prices["buyer"] is None
        or not prices["lines"]
    ):
        return None
    expected = Counter()
    for item in raw["items"]:
        cash = _prices(item["prices"], ("payment",))
        if cash is None or item.get("shopServiceType"):
            return None
        expected[(item["offerId"], item["count"], cash)] += 1
    buyer, sales = Decimal(0), Decimal(0)
    delivery = delivery_cash = None
    raw_delivery_cash = _prices((raw.get("prices") or {}).get("delivery"), ("payment",))
    for item in row["items"]:
        if item.get("shopServiceType") or item.get("details"):
            return None
        parts = {}
        for price in item["prices"]:
            code = price["type"]
            if code in parts or code not in ("BUYER", "CASHBACK", "MARKETPLACE"):
                return None
            parts[code] = _rub(price["total"])
        if "BUYER" not in parts or min(parts.values()) < 0:
            return None
        total = sum(parts.values())
        if (item.get("offerName") or "").strip().startswith("Доставка"):
            if delivery is not None or raw_delivery_cash != parts["BUYER"]:
                return None
            delivery = total
            delivery_cash = parts["BUYER"]
        else:
            buyer += parts["BUYER"]
            sales += total
            expected[(item["shopSku"], item["count"], parts["BUYER"])] -= 1
    # V1 can omit Market discounts. Accept a reconciled cash-only or a full seller price.
    if (
        any(expected.values())
        or sales <= 0
        or _rub(prices["buyer"]) != buyer
        or (raw_delivery_cash and delivery is None)
        or _rub(prices["sales"]) not in (buyer, sales)
    ):
        return None
    if prices["deliveryIncome"] is not None and _rub(prices["deliveryIncome"]) not in (
        delivery or 0,
        delivery_cash or 0,
    ):
        return None

    # Payments and discount points reconcile the sale. Never add either a second time.
    paid = Decimal(0)
    for payment in row.get("payments") or []:
        if payment["type"] != "PAYMENT" or payment["source"] not in (
            "BUYER",
            "MARKET_CESSION",
        ):
            return None
        paid += _rub(payment["total"])
    if (prices["prepaid"] or paid) and paid != buyer + (delivery_cash or 0):
        return None
    points = Decimal(0)
    for part in row.get("subsidies") or []:
        if part["operationType"] != "ACCRUAL" or part["type"] not in (
            "SUBSIDY",
            "YANDEX_CASHBACK",
            "DELIVERY",
        ):
            return None
        points += _rub(part["amount"])
    if buyer + (delivery_cash or 0) + points != sales + (delivery or 0):
        return None

    fees = Counter()
    for charge in row["commissions"]:
        code = charge["type"]
        if code not in CHARGES:
            return None
        fees[code] += _rub(charge["actual"])
    if fees["FEE"] <= 0 or (
        prices["prepaid"]
        and buyer
        and not {"AGENCY", "PAYMENT_TRANSFER"} <= fees.keys()
    ):
        return None
    return {
        # Commissions are *actual*, net of points. The end-of-month points premium is
        # not a cash payment for this order, even when seller price includes discounts.
        "payout": float(buyer - sum(fees.values())),
        "details": [{"label": "Оплата товаров покупателем", "amount": float(buyer)}]
        + [{"label": CHARGES[k], "amount": float(-v)} for k, v in fees.items()],
        "deliveryIncome": float(delivery_cash)
        if delivery_cash is not None
        else prices["deliveryIncome"],
        "hasAds": bool(fees["AUCTION_PROMOTION"]),
        "complete": True,
        "sales": float(sales),
    }


def _stats(client, batch):
    params, seen, rows = {"limit": 200}, set(), []
    for _ in range(len(batch)):
        r = client.post(
            f"/v2/campaigns/{market020.CAMPAIGN}/stats/orders",
            params=params,
            json={"orders": batch},
            timeout=8,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("status", "OK") != "OK":
            raise ValueError("stats")
        result = data["result"]
        rows.extend(result["orders"])
        token = (result.get("paging") or {}).get("nextPageToken")
        if not token:
            return rows
        if token in seen:
            break
        seen.add(token)
        params = {"limit": 200, "pageToken": token}
    raise ValueError("stats cursor")


def load(client, orders):
    """Read-only POST. Missing, stale or partial statistics never block live deliveries."""
    by_id, duplicates = {}, set()
    for raw in orders:
        if (
            raw.get("campaignId") != market020.CAMPAIGN
            or raw.get("programType", "DBS") != "DBS"
            or raw.get("fake")
            or raw.get("status") != "DELIVERED"
            or not re.fullmatch(r"[1-9][0-9]{0,18}", str(raw.get("orderId")))
        ):
            continue
        oid = int(raw["orderId"])
        if oid in by_id:
            duplicates.add(oid)
        by_id[oid] = raw
    ids = [oid for oid in by_id if oid not in duplicates]
    verified = {}
    for offset in range(0, len(ids), 200):
        batch = ids[offset : offset + 200]
        try:
            rows = _stats(client, batch)
            counts = Counter(r["id"] for r in rows)
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ):
            break
        for row in rows:
            oid = row["id"]
            if oid not in batch or counts[oid] != 1:
                continue
            try:
                accrual = _reconcile(by_id[oid], row)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if accrual:
                verified[f"YM-{oid}"] = accrual
    return verified
