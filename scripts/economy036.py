"""Private per-order amounts. Never used to price or dispatch a shipment."""

import json
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, InvalidOperation
from decimal import Decimal as D

import httpx

from scripts.max_pdf import FORMATS

FEE = D(20)
RUBLE = D("0.01")
BLOCKED = {
    "cancelled",
    "returned",
    "partially_returned",
    "отменён",
    "отменен",
    "возврат",
    "частичный возврат",
}
INVALID = (AttributeError, TypeError, IndexError, KeyError, ValueError, ArithmeticError)


def amount(value):
    if value is None or value == "":
        return None
    try:
        n = D(str(value).replace(",", ".").replace("\u00a0", "").replace(" ", ""))
    except InvalidOperation:
        return None
    return n if n.is_finite() and 0 <= n < 10**12 else None


def rub(n):
    return float(n.quantize(RUBLE, rounding=ROUND_HALF_UP))


def cargo(items):
    area, cost = D(0), D(0)
    for it in items:
        qty = amount(it.get("qty"))
        if not qty or int(qty) != qty or qty > 100000:
            return None, None
        name = str(it.get("name") or "").lower()
        fmt = set(re.findall(r"(?<!\d)60\s*[xх×*]\s*(60|120)(?!\d)", name))
        sku = re.fullmatch(
            r"V[A-Z]{1,4}(600|612)\d{3,4}[A-Z]?", str(it.get("offer") or "").upper()
        )
        if sku:
            fmt.add("60" if sku[1] == "600" else "120")
        if len(fmt) != 1:
            return None, None
        pack = FORMATS["60×" + fmt.pop()]
        area += D(str(pack["m2"])) * qty
        cost += D(str(pack["cost"])) * qty
    return area or None, cost or None


def missing(reason, area=None):
    return {
        "status": "missing",
        "area": float(area) if area else None,
        "reason": reason,
    }


def calculate(row, raw, fact, price):
    """Details and all headline amounts are for the whole order. Divide only at display."""
    if any(
        str(x or "").casefold() in BLOCKED
        for x in (
            raw.get("status"),
            row.get("market"),
            row.get("maxEvent"),
            row.get("status"),
        )
    ):
        return missing("Отмена или возврат. Нужна сверка с площадкой.")
    items = raw.get("items") or []
    area, cost = cargo(items)
    if not area:
        return missing("Уточните формат плитки и количество упаковок для всех позиций.")
    oz = row["channel"] == "Ozon"
    if row.get("conditional") or row.get("early") or raw.get("conditional"):
        fact = {}
    actual = bool(fact.get("complete")) and raw.get("status") == "delivered"
    info = row.get("trip024") or {}
    pay = amount(info.get("pay"))
    income = amount(fact.get("deliveryIncome"))
    if income is None:
        income = amount(price.get("deliveryIncome"))
    notes = []
    details = []

    def line(label, value):
        details.append({"label": label, "amount": rub(value)})

    if actual:
        payout = D(str(fact["payout"]))
        for item in fact["details"]:
            line(item["label"], D(str(item["amount"])))
    vat = ads = net = profit = None
    if oz:
        if any(not amount(p.get("price")) for p in items):
            return missing("Нет цены продавца для всех позиций.", area)
        sales = sum(amount(p["price"]) * amount(p["qty"]) for p in items)
        if fact and sales != amount(fact.get("sales")):
            return missing("Сумма начислений расходится с ценой заказа.", area)
        commission = amount(fact.get("commission"))
        if actual and commission is None:
            return missing("Не удалось сверить комиссию Ozon.", area)
        if not actual:
            if commission is None:
                rates = row.get("unit024") or []
                if len(rates) != len(items) or any(
                    not amount(x[1]) or amount(x[1]) > 100 for x in rates
                ):
                    return missing("Нет подтверждённой ставки комиссии Ozon.", area)
                commission = sum(
                    amount(p["price"]) * amount(p["qty"]) * amount(x[1]) / 100
                    for p, x in zip(items, rates)
                )
                service = FEE
                notes.append("Текущая комиссия Ozon, сбор 20 ₽ за отправление.")
            else:
                service = amount(fact["service"])
                notes.append("Комиссия и сбор из отчёта Ozon.")
            acquiring = sales * D(".0124")
            payout = sales - commission - service - acquiring
            line("Комиссия Ozon", -commission)
            line("Сбор за отправление", -service)
            line("Эквайринг · прогноз 1,24%", -acquiring)
        # Account-wide costs are assumptions, not line items in posting-level accruals.
        other = sales * D(".008")
        ads = D(0) if fact.get("hasAds") else sales * D(".03")
        vat = max(D(0), (sales - commission - cost - ads - other) * 22 / 122)
        net = payout - other - ads - vat
        line("Прочие · прогноз 0,8%", -other)
        notes.append(
            ("Реклама в начислениях." if fact.get("hasAds") else "Реклама 3%.")
            + " НДС по модели компании."
        )
        if row.get("fbs") and not actual:
            notes.append("Без окончательных расходов FBS.")
    else:
        sales = amount(price.get("buyer"))
        nominal = amount(price.get("sales"))
        if sales is None or not nominal:
            return missing("Нет подтверждённой денежной оплаты товара.", area)
        if actual:
            charged = amount(fact["details"][0]["amount"])
            if charged != sales or nominal != amount(fact["sales"]):
                return missing("Проверьте цену и скидку Маркета.", area)
            notes.append("Оплата товара минус услуги. Баллы отдельно не прибавляются.")
            if price.get("vatFree"):
                net = payout
            else:
                notes.append("До закупки и налогов. Ставка НДС не указана в заказе.")
        else:
            points = amount(price.get("subsidy"))
            if (
                points is None
                or not price.get("prepaid")
                or income is None
                or sales + points != nominal
            ):
                return missing("Ждём отчёт Маркета об услугах и скидках.", area)
            fee = nominal * D(".495")
            placement = max(fee * D(".01"), fee - points)
            transfer = (nominal + income) * D(".033")
            agency = D(".12") * (len(price["lines"]) + int(income > 0))
            payout = sales - placement - transfer - agency
            line("Размещение после зачёта баллов · прогноз", -placement)
            line("Перевод платежа · прогноз", -transfer)
            line("Приём платежей · прогноз", -agency)
            notes.append(
                "До буста, закупки, налогов и корректировок. Оценка по ставкам 49,5% и 3,3%, приём платежа 0,12 ₽."
            )
    # Net per m² of goods excludes the trip. Only include its actual difference once in profit.
    if net is not None and not (row.get("fbs") and not actual):
        if row.get("fbs"):
            profit = net - cost
        elif income is not None and pay is not None:
            profit = net - cost + income - pay
        else:
            notes.append("Для прибыли нужны доход от доставки и выплата курьеру.")

    def opt(x):
        return None if x is None else rub(x)

    return {
        "status": "actual" if actual else "estimate",
        "area": float(area),
        "sales": rub(sales),
        "payout": rub(payout),
        "cost": rub(cost),
        "net": opt(net),
        "profit": opt(profit),
        "fees": rub(sales - payout),
        "deliveryIncome": opt(income),
        "deliveryCost": opt(pay),
        "vat": opt(vat),
        "ads": opt(ads),
        "reason": " ".join(notes),
        "details": details,
    }


def project(data, ozon, market):
    # Keep financial data out of order revisions, exports and courier previews.
    data["finance036"] = {}
    feeds = {"Ozon": ozon, "Яндекс Маркет": market}
    index = {
        (ch, p["number"]): p
        for ch, feed in feeds.items()
        for p in [*feed.get("history", []), *feed.get("orders", [])]
    }
    for r in data["rows"]:
        ch, n = r["channel"], r["number"]
        raw = index.get((ch, n))
        if raw is None:
            continue
        feed = feeds[ch]
        try:
            val = calculate(
                r,
                raw,
                feed.get("settled036", {}).get(n, {}),
                feed.get("prices036", {}).get(n, {}),
            )
        except INVALID:
            val = missing("Не удалось сверить расчёт. Проверьте данные площадки.")
        data["finance036"][r["id"]] = val


def expose(result, profile, data):
    if profile not in ("director", "operations", "yunus"):
        return
    ledger = data.get("finance036", {})
    for r in result["rows"]:
        if r["channel"] not in ("Ozon", "Яндекс Маркет") or r["id"] not in ledger:
            continue
        r["economy036"] = ledger[r["id"]]
        if any(
            str(r.get(k) or "").casefold() in BLOCKED
            for k in ("market", "maxEvent", "status")
        ):
            r["economy036"] = missing("Отмена или возврат. Нужна сверка с площадкой.")


def refresh_market(client, rows):
    from scripts import yandex_accrual036 as yandex

    prices = {}
    for key, raw in rows.items():
        try:
            prices[key] = yandex.price_data(raw)
        except INVALID:
            continue
    try:
        facts = yandex.load(client, rows.values())
    except (httpx.HTTPError, OSError, *INVALID):
        facts = {}
    return {"prices036": prices, "settled036": facts}


def refresh_ozon(snapshot, rows, path, config):
    """Reuse the private rolling snapshot. Never persist raw finance responses or SKUs."""
    from scripts import live_sources, market020
    from scripts import ozon_accrual036 as ozon

    try:
        cache = (
            json.loads(path.read_bytes()).get("cache036", {}) if path.exists() else {}
        )
    except (OSError, *INVALID):
        cache = {}
    snapshot["cache036"] = cache
    try:
        orders = []
        for order in snapshot["orders"]:
            raw = rows[order["number"]]
            items = [
                dict(item, sku=str(p.get("sku") or ""))
                for item, p in zip(order["items"], raw["products"], strict=True)
            ]
            if items and all(item["sku"] for item in items):
                orders.append(
                    dict(order, order_number=raw.get("order_number"), items=items)
                )
        if not ozon._eligible(orders):
            return
        with httpx.Client(
            base_url="https://api-seller.ozon.ru",
            headers=live_sources._headers(config),
            timeout=7,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            types = ozon._read_types(client)
            facts, days = ozon.load_days(
                client,
                orders,
                cache,
                datetime.now(market020.MOSCOW),
                limit=3 if cache else 12,
                types=types,
            )
            snapshot.update(settled036=facts, cache036=days)
            # The posting breakdown is only a fallback. Never add it to daily totals.
            if days:
                facts.update(
                    ozon.load(
                        client,
                        [o for o in orders if o["number"] not in facts],
                        types=types,
                    )
                )
    except (httpx.HTTPError, OSError, *INVALID):
        return
