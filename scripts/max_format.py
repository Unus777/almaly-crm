"""Order formatting, YM v20 pricing, Ozon v21 fresh delivering, and courier-safe payloads."""

from datetime import UTC, datetime, timedelta
import math
import re
from zoneinfo import ZoneInfo

from scripts.max_pdf import FORMATS, detect_format

MSK = ZoneInfo("Europe/Moscow")
FBS_WAREHOUSE = 1020005035230080
SRC_DEFAULT = "ozon_almaly"
SOURCES = ("ozon_almaly", "ozon_remi", "ym_remi")

# 26.12.2026 v21: fresh delivering window
DELIVERING_SINCE_MS = int(datetime(2026, 12, 26, 11, 35, 0, tzinfo=UTC).timestamp() * 1000)
DELIVERING_MAX_AGE_MS = 6 * 3600 * 1000

# 26.12.2026 14:31 MSK: 3 manually posted Ozon Almaly orders
MANUAL_POSTS = (
    {"posting": "0164986852-1149-1", "mid": "mid.ffffbe75ba701d8901a2b21f163a0bed"},
    {"posting": "39227857-0047-1", "mid": "mid.ffffbe75ba701d8901a2b21f183f00c3"},
    {"posting": "74105587-0328-1", "mid": "mid.ffffbe75ba701d8901a2b21f19c91f3c"},
)

SRC_CFG = {
    "ozon_almaly": {
        "kind": "ozon",
        "channel": "Ozon",
        "name": "Ozon",
        "label": "Ozon Алмалы",
        "sale": "продажа озон",
        "id_env": "OZON_CLIENT_ID",
        "key_env": "OZON_API_KEY",
        "fbs": (FBS_WAREHOUSE,),
        "optional": False,
    },
    "ozon_remi": {
        "kind": "ozon",
        "channel": "Ozon",
        "name": "Ozon Рэми Керамик",
        "label": "Ozon Рэми Керамик",
        "sale": "продажа озон · Рэми Керамик",
        "id_env": "REMI_OZON_CLIENT_ID",
        "id_default": "6346369",
        "key_env": "REMI_OZON_API_KEY",
        "fbs_env": "REMI_OZON_FBS_WAREHOUSES",
        "optional": True,
    },
    "ym_remi": {
        "kind": "ym",
        "channel": "Яндекс Маркет",
        "name": "Яндекс Маркет Рэми Керамик",
        "label": "Яндекс Маркет Рэми Керамик",
        "sale": "продажа яндекс маркет · Рэми Керамик",
        "key_env": "YM_API_KEY",
        "camp_env": "YM_CAMPAIGN_ID",
        "camp_default": "149354524",
        "biz_env": "YM_BUSINESS_ID",
        "biz_default": "216829992",
        "optional": True,
    },
}

YM_FEE = {"placement": 49.5, "transfer": 3.3, "accept": 0.12}
YM_BOOST_DEFAULT = 5.0
YM_LIFT = {
    "ELEVATOR": "lift",
    "CARGO_ELEVATOR": "lift",
    "FREE": "lift",
    "MANUAL": "stairs",
}
YM_CANCEL = {
    "USER_CHANGED_MIND": "Покупатель передумал",
    "USER_REFUSED_DELIVERY": "Покупатель отказался от доставки",
    "USER_REFUSED_PRODUCT": "Покупатель отказался от товара",
    "USER_REFUSED_QUALITY": "Покупателя не устроило качество",
    "USER_UNREACHABLE": "Не удалось связаться с покупателем",
    "USER_NOT_PAID": "Покупатель не оплатил",
    "USER_BOUGHT_CHEAPER": "Покупатель нашёл дешевле",
    "USER_PLACED_OTHER_ORDER": "Покупатель оформил другой заказ",
    "USER_WANTS_TO_CHANGE_ADDRESS": "Покупатель хочет изменить адрес",
    "USER_WANTS_TO_CHANGE_DELIVERY_DATE": "Покупатель хочет изменить дату доставки",
    "USER_WANTED_ANOTHER_PAYMENT_METHOD": "Покупатель хотел другой способ оплаты",
    "SHOP_FAILED": "Магазин не может выполнить заказ",
    "PROCESSING_EXPIRED": "Магазин не обработал заказ вовремя",
    "PENDING_EXPIRED": "Магазин не подтвердил заказ вовремя",
    "REPLACING_ORDER": "Покупатель заменил заказ",
    "DELIVERY_SERVICE_UNDELIVERED": "Служба доставки не смогла доставить",
    "MISSING_ITEM": "Нет товара",
    "BROKEN_ITEM": "Товар повреждён",
    "WRONG_ITEM": "Не тот товар",
    "PICKUP_EXPIRED": "Истёк срок хранения",
    "DELIVERY_PROBLEMS": "Проблемы с доставкой",
    "LATE_CONTACT": "Поздно связались с покупателем",
    "USER_FRAUD": "Подозрение на мошенничество",
    "CUSTOM": "Другая причина",
}

_RE_ADJ = re.compile(
    r"\s+(глянцев|матов|полиров|лаппатир|сатинир|структурн|рельефн|карвинг)[а-яё]*",
    re.IGNORECASE,
)
_RE_SHORT = re.compile(r"^(.*?)\s*\b60\s*(?:[xх×*]|\s)\s*(120|60)\b", re.IGNORECASE)
_RE_PICKUP = re.compile(r"щитников[а-яё]*[\s,.]+(?:д\.?\s*)?3\s*ж(?![а-яёa-z0-9])", re.IGNORECASE)
_RE_YM_DATE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_RE_YM_TIME = re.compile(r"^(\d{1,2}):(\d{2})")


def js_round(x: float) -> int:
    """JavaScript Math.round semantics (half towards +inf)."""
    return int(math.floor(x + 0.5))


def src_of(obj: dict | None) -> str:
    s = (obj or {}).get("src") or (obj or {}).get("mb_src")
    return s if s in SRC_CFG else SRC_DEFAULT


def cfg_of(src: str | None) -> dict:
    return SRC_CFG.get(src or SRC_DEFAULT, SRC_CFG[SRC_DEFAULT])


def kind_of(src: str | None) -> str:
    return cfg_of(src)["kind"]


def channel_of(src: str | None) -> str:
    return cfg_of(src)["channel"]


def tag_of(src: str | None) -> str:
    if not src or src == SRC_DEFAULT:
        return ""
    return f" ({cfg_of(src)['label']})"


def key_of(src: str | None, item_id: str) -> str:
    if not src or src == SRC_DEFAULT:
        return str(item_id)
    return f"{src}:{item_id}"


def short_name(name: str, fmt: str | None = None) -> str:
    s = " ".join(str(name or "").split())
    m = _RE_SHORT.match(s)
    if not m:
        return s.split(",")[0] if fmt else s
    head = " ".join(_RE_ADJ.sub("", m.group(1)).split())
    return f"{head} 60x{m.group(2)}"


def extract_price(prod: dict | None) -> float | None:
    v = (prod or {}).get("price")
    if isinstance(v, dict):
        v = v.get("amount")
    if v is None or v == "":
        return None
    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def is_fbs(posting: dict, src: str | None = None, fbs_warehouses: tuple[int, ...] | list[int] | None = None) -> bool:
    src = src or src_of(posting)
    if kind_of(src) == "ym":
        return False
    dm = posting.get("delivery_method") or {}
    an = posting.get("analytics_data") or {}
    wh_raw = dm.get("warehouse_id") or an.get("warehouse_id") or posting.get("warehouse_id")
    try:
        wh_id = int(wh_raw) if wh_raw is not None and str(wh_raw).strip() else None
    except (TypeError, ValueError):
        wh_id = None
    fbs_list = tuple(fbs_warehouses) if fbs_warehouses is not None else tuple(cfg_of(src).get("fbs") or ())
    return bool(
        posting.get("tpl_integration_type") == "ozon"
        or dm.get("tpl_integration_type") == "ozon"
        or (wh_id is not None and wh_id in fbs_list)
        or dm.get("tpl_provider") == "Доставка Ozon"
    )


def is_pickup(posting: dict) -> bool:
    a = ((posting.get("customer") or {}).get("address")) or {}
    dm = posting.get("delivery_method") or {}
    tail = str(a.get("address_tail") or "")
    return bool(
        _RE_PICKUP.search(tail)
        or posting.get("is_click_and_collect") is True
        or re.search(r"самовывоз", str(dm.get("name") or ""), re.IGNORECASE)
    )


def ym_parse_date(s: str | None, time_str: str | None = None) -> str:
    raw = str(s or "").strip()
    m = _RE_YM_DATE.match(raw)
    if not m:
        return raw
    t = _RE_YM_TIME.match(str(time_str or "")) if time_str else None
    hh = int(t.group(1)) if t else int(m.group(4) or 0)
    mm = t.group(2) if t else (m.group(5) or "00")
    ss = "00" if t else (m.group(6) or "00")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}T{hh:02d}:{mm}:{ss}+03:00"


def ym_cancel_reason(sub: str | None) -> str:
    if not sub:
        return ""
    return YM_CANCEL.get(str(sub), str(sub))


def ym_sale_price(item: dict) -> float | None:
    """v20: seller sale price = buyer price + sum(item.subsidies[].amount)."""
    base = item.get("price") if item.get("price") is not None else item.get("buyerPrice")
    try:
        n = float(base)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    sub = 0.0
    for x in item.get("subsidies") or []:
        if isinstance(x, dict):
            try:
                a = float(x.get("amount"))
                if math.isfinite(a):
                    sub += a
            except (TypeError, ValueError):
                pass
    return round(n + sub, 2)


def ym_posting(order_dto: dict) -> dict:
    """Convert Yandex Market OrderDTO to unified posting dict (posting_number = YM-<id>)."""
    o = order_dto or {}
    dl = o.get("delivery") or {}
    a = dl.get("address") or {}
    b = o.get("buyer") or {}
    gps = a.get("gps") or {}
    dates = dl.get("dates") or {}
    reg = dl.get("region") or {}

    def _join(parts, sep=", "):
        return sep.join(str(x).strip() for x in parts if x is not None and str(x).strip())

    tail = _join([
        a.get("postcode"),
        a.get("country"),
        a.get("city"),
        a.get("street"),
        f"д. {a['house']}" if a.get("house") else "",
        f"корп. {a['block']}" if a.get("block") else "",
        f"стр. {a['building']}" if a.get("building") else "",
        f"влд. {a['estate']}" if a.get("estate") else "",
        f"кв. {a['apartment']}" if a.get("apartment") else "",
    ])
    note = _join([
        f"подъезд {a['entrance']}" if a.get("entrance") else "",
        f"домофон {a['entryphone']}" if a.get("entryphone") else "",
        f"этаж {a['floor']}" if a.get("floor") else "",
        str(o.get("notes") or "").strip(),
    ])
    name = _join([b.get("lastName"), b.get("firstName"), b.get("middleName")], " ") or str(a.get("recipient") or "")
    status = str(o.get("status") or "")
    d_from = ym_parse_date(dates.get("fromDate"), dates.get("fromTime")) if dates.get("fromDate") else ""
    d_to_raw = dates.get("toDate") or dates.get("fromDate")
    d_to = ym_parse_date(d_to_raw, dates.get("toTime")) if d_to_raw else ""

    products = []
    for it in o.get("items") or []:
        products.append({
            "offer_id": str(it.get("offerId") or ""),
            "name": str(it.get("offerName") or ""),
            "quantity": int(it.get("count") or 0),
            "price": ym_sale_price(it),
            "buyer_price": it.get("price") if it.get("price") is not None else it.get("buyerPrice"),
            "sku": str(it.get("id") or ""),
        })

    return {
        "mb_src": "ym_remi",
        "posting_number": f"YM-{o.get('id')}",
        "order_number": str(o.get("id") or ""),
        "status": "cancelled" if status == "CANCELLED" else status.lower(),
        "ym_status": status,
        "ym_substatus": str(o.get("substatus") or ""),
        "in_process_at": ym_parse_date(o.get("creationDate")),
        "shipment_date": "",
        "ym_payment": str(o.get("paymentType") or ""),
        "products": products,
        "customer": {
            "name": name,
            "phone": str(a.get("phone") or ""),
            "address": {
                "address_tail": tail,
                "latitude": gps.get("latitude"),
                "longitude": gps.get("longitude"),
                "comment": note,
            },
        },
        "addressee": {"name": str(a.get("recipient") or name), "phone": str(a.get("phone") or "")},
        "delivery_price": o.get("deliveryTotal") if o.get("deliveryTotal") is not None else dl.get("price"),
        "prr_option": {
            "code": YM_LIFT.get(dl.get("liftType"), "none"),
            "price": float(dl.get("liftPrice") or 0),
            "floor": a.get("floor") or "",
        },
        "delivery_method": {"name": str(dl.get("serviceName") or ""), "warehouse": ""},
        "analytics_data": {
            "region": str(reg.get("name") or ""),
            "city": str(a.get("city") or ""),
            "delivery_date_begin": d_from,
            "delivery_date_end": d_to,
        },
        "is_click_and_collect": dl.get("type") == "PICKUP",
        "cancellation": {"cancel_reason": ym_cancel_reason(o.get("substatus")) if status == "CANCELLED" else ""},
    }


def ym_boost(bids: dict | None, offer: str) -> float:
    if not bids or bids.get("failed"):
        return YM_BOOST_DEFAULT
    v = bids.get(offer)
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else 0.0


def ym_net(price: float, posting: dict | None, boost: float) -> float:
    prepaid = str((posting or {}).get("ym_payment") or "").upper() != "POSTPAID"
    pct = YM_FEE["placement"] + boost + (YM_FEE["transfer"] if prepaid else 0.0)
    return price - price * pct / 100.0 - (YM_FEE["accept"] if prepaid else 0.0)


def ym_line_text(prod: dict, posting: dict, bids: dict | None, src: str) -> str:
    sale = cfg_of(src)["sale"]
    offer = prod.get("offer_id") or ""
    name = prod.get("name") or ""
    qty = int(prod.get("quantity") or 0)
    fmt = detect_format(offer, name)
    price = extract_price(prod)
    if not fmt or price is None or qty <= 0:
        pack = "цена неизвестна" if price is None else f"{price:g} руб/уп"
        return f"{qty} уп, {offer}\n{name}\n{pack}\n{sale}"
    f = FORMATS[fmt]
    net = ym_net(price, posting, ym_boost(bids, offer))
    return f"{qty} уп, {offer}\n{short_name(name, fmt)}\n{js_round(net / f['m2'])} руб м2\n{sale}"


def line_text(
    prod: dict,
    posting: dict,
    prices: dict | None,
    src: str | None = None,
    fbs_warehouses: tuple[int, ...] | list[int] | None = None,
) -> str:
    src = src or src_of(posting)
    if kind_of(src) == "ym":
        return ym_line_text(prod, posting, prices, src)
    sale = cfg_of(src)["sale"]
    offer = prod.get("offer_id") or ""
    name = prod.get("name") or ""
    qty = int(prod.get("quantity") or 0)
    fmt = detect_format(offer, name)
    price = extract_price(prod)
    if not fmt or price is None or qty <= 0:
        pack = "цена неизвестна" if price is None else f"{price:g} руб/уп"
        return f"{qty} уп, {offer}\n{name}\n{pack}\n{sale}"
    f = FORMATS[fmt]
    fbs = is_fbs(posting, src, fbs_warehouses)
    c = ((prices or {}).get(offer) or {}).get("commissions") or {}
    pct = float(
        (c.get("sales_percent_fbs") if fbs else c.get("sales_percent_rfbs"))
        or c.get("sales_percent_rfbs")
        or c.get("sales_percent_fbs")
        or 51
    )
    sales = price * qty
    commission = sales * pct / 100.0
    acquiring = sales * 0.01
    cost = f["cost"] * qty
    m2 = f["m2"] * qty
    balance = sales - commission - acquiring - 20.0
    vat = max(0.0, sales * 0.22 / 1.22 - commission * 0.22 / 1.22 - cost * 0.22 / 1.22)
    return f"{qty} уп, {offer}\n{short_name(name, fmt)}\n{js_round((balance - vat) / m2)} руб м2\n{sale}"


def order_text(
    posting: dict,
    prices: dict | None,
    src: str | None = None,
    fbs_warehouses: tuple[int, ...] | list[int] | None = None,
) -> str:
    return "\n\n".join(
        line_text(p, posting, prices, src, fbs_warehouses)
        for p in (posting.get("products") or [])
    )


def posting_items(posting: dict) -> list[dict]:
    return [
        {"offer": str(p.get("offer_id") or ""), "qty": int(p.get("quantity") or 0)}
        for p in (posting.get("products") or [])
    ]


def items_sig(items: list[dict]) -> str:
    return "|".join(sorted(f"{str(x['offer']).upper()}:{int(x['qty'])}" for x in (items or [])))


def items_str(items: list[dict]) -> str:
    return ", ".join(f"{x['qty']} уп {x['offer']}" for x in (items or []))


def fresh_delivering(posting: dict | None, now_ms: int) -> bool:
    """v21: accept Ozon delivering postings created >= 2026-12-26T11:35:00Z and <= 6h old."""
    if not posting or posting.get("status") != "delivering":
        return False
    raw = str(posting.get("in_process_at") or "").strip()
    if not raw:
        return False
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        t_ms = int(dt.timestamp() * 1000)
    except ValueError:
        return False
    return t_ms >= DELIVERING_SINCE_MS and (now_ms - t_ms) <= DELIVERING_MAX_AGE_MS


def unload_label(prr: dict | None) -> str:
    prr = prr if isinstance(prr, dict) else {}
    floor = prr.get("floor")
    fs = f", эт. {floor}" if (floor is not None and str(floor) != "") else ""
    code = prr.get("code")
    if not code or code == "none":
        return "Нет"
    labels = {"lift": "Лифт", "stairs": "Лестница"}
    return f"{labels.get(code, str(code))}{fs}"


def fmt_stamp(val: str | None) -> str:
    if not val:
        return ""
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(MSK).strftime("%d.%m.%Y, %H:%M")
    except ValueError:
        return ""


def build_delivery_payload(
    posting: dict,
    cb: str,
    src: str | None = None,
    fbs_warehouses: tuple[int, ...] | list[int] | None = None,
) -> dict:
    """Build courier-safe delivery payload (NEVER includes store financials/prices/payouts)."""
    src = src or src_of(posting)
    c = posting.get("customer") or {}
    a = c.get("address") or {}
    ad = posting.get("addressee") or {}
    an = posting.get("analytics_data") or {}
    dm = posting.get("delivery_method") or {}
    prr = posting.get("prr_option") if isinstance(posting.get("prr_option"), dict) else {}
    phone_digits = re.sub(r"\D", "", str(c.get("phone") or ad.get("phone") or ""))
    try:
        delivery_fee = float(posting.get("delivery_price") or 0)
    except (TypeError, ValueError):
        delivery_fee = 0.0
    try:
        lift_fee = float(prr.get("price") or 0)
    except (TypeError, ValueError):
        lift_fee = 0.0
    products = posting.get("products") or []

    missing = []
    if not a.get("address_tail"):
        missing.append("адрес")
    if not (delivery_fee > 0):
        missing.append("стоимость доставки (delivery_price)")
    if not phone_digits:
        missing.append("телефон")
    if not products:
        missing.append("товары")
    if not cb:
        missing.append("номер ЦБ")

    attrs = {
        x["offer_id"]: x
        for x in (posting.get("product_attributes") or [])
        if isinstance(x, dict) and x.get("offer_id")
    }
    safe_products = []
    total_kg = 0.0
    for x in products:
        offer = str(x.get("offer_id") or "")
        qty = int(x.get("quantity") or 0)
        at = attrs.get(offer) or {}
        kg = None
        wf = {"kg": 1.0, "g": 0.001, "lb": 0.453592, "oz": 0.0283495}.get(at.get("weight_unit") or "g", 1.0)
        if at.get("weight"):
            kg = round(float(at["weight"]) * wf * qty, 1)
            total_kg += kg
        df = {"mm": 0.1, "cm": 1.0, "in": 2.54}.get(at.get("dimension_unit") or "mm", 1.0)
        dims = ""
        if at.get("width"):
            dims = "×".join(
                f"{round(float(at.get(k) or 0) * df, 1):g}" for k in ("width", "height", "depth")
            ) + " см"
        safe_products.append({
            "name": str(x.get("name") or ""),
            "sku": str(x.get("sku") or ""),
            "offer": offer,
            "qty": qty,
            "kg": kg,
            "dimensions": dims,
        })

    window = " — ".join(
        x for x in (fmt_stamp(an.get("delivery_date_begin")), fmt_stamp(an.get("delivery_date_end"))) if x
    )
    packs = ", ".join(
        f"{int(x.get('quantity') or 0)} уп {detect_format(x.get('offer_id', ''), x.get('name', '')) or x.get('offer_id', '')}"
        for x in products
    )
    lat = a.get("latitude")
    lon = a.get("longitude")
    try:
        lat = float(lat) if lat not in (None, "") else None
    except (TypeError, ValueError):
        lat = None
    try:
        lon = float(lon) if lon not in (None, "") else None
    except (TypeError, ValueError):
        lon = None

    return {
        "data": {
            "channel": channel_of(src),
            "number": str(posting.get("posting_number") or ""),
            "cb": cb,
            "source": src,
            "address": str(a.get("address_tail") or ""),
            "lat": lat,
            "lon": lon,
            "phone": f"+{phone_digits}" if phone_digits else "",
            "ext": str(ad.get("pin") or ""),
            "packs": packs,
            "weight": round(total_kg, 1) if total_kg > 0 else None,
            "customer": str(c.get("name") or ad.get("name") or ""),
            "unload": unload_label(prr),
            "delivery_fee": delivery_fee if delivery_fee > 0 else 0.0,
            "lift_fee": lift_fee,
            "window_text": window,
            "address_comment": str(a.get("comment") or "").strip(),
            "warehouse": str(dm.get("warehouse") or dm.get("warehouse_name") or an.get("warehouse") or "").strip()
            or "квартал Щитниково, 3Ж",
            "products": safe_products,
        },
        "missing": missing,
        "excluded": is_fbs(posting, src, fbs_warehouses),
    }


def _has_cb(cb: str) -> bool:
    return bool(cb and cb != "ЦБ не найден")


def _with_cb(head: str, posting: str, cb: str, rest: str) -> str:
    return f"{head}{posting}{(', ' + cb) if _has_cb(cb) else ''} {rest}"


def change_text(ev: dict, cb: str, done: bool) -> str:
    t = _with_cb(
        "✏️ Заказ ",
        f"{ev['posting']}{tag_of(ev.get('src'))}",
        cb,
        f"изменился: было {items_str(ev['was'])} → стало {items_str(ev['now'])}.",
    )
    if done:
        t += f" ⚠️ {cb if _has_cb(cb) else 'ЦБ'} уже в доставке, проверьте ЦБ и рейс."
    elif _has_cb(cb):
        t += f" ⚠️ {cb} выписан на старый состав, нужен новый."
    else:
        t += " ЦБ жду по новому составу."
    return t


def cancel_text(ev: dict, cb: str, note: str = "") -> str:
    items = items_str(posting_items(ev["p"]))
    reason = str(((ev["p"].get("cancellation") or {}).get("cancel_reason")) or "").strip()
    t = _with_cb(
        "❌ Заказ ",
        f"{ev['posting']}{tag_of(ev.get('src'))}",
        cb,
        f"отменён ({items or 'состав неизвестен'}).",
    ) + (f" Причина: {reason}." if reason else "")
    if note:
        t += " " + note
    elif _has_cb(cb):
        t += " ЦБ уже выписан, отмените его."
    else:
        t += " ЦБ не нужен."
    return t


def return_text(ev: dict) -> str:
    grouped: dict[str, dict] = {}
    order: list[str] = []
    for x in ev["list"]:
        k = f"{x.get('offer', '')}|{x.get('reason', '')}"
        if k not in grouped:
            grouped[k] = {"offer": x.get("offer", ""), "reason": x.get("reason", ""), "qty": 0}
            order.append(k)
        grouped[k]["qty"] += int(x.get("qty") or 1)
    parts = [
        (f"{grouped[k]['qty']} уп {grouped[k]['offer']}" + (f", {grouped[k]['reason']}" if grouped[k]["reason"] else ""))
        if grouped[k]["offer"]
        else grouped[k]["reason"]
        for k in order
    ]
    cb = ev.get("cb") or "ЦБ не найден"
    return f"↩️ Возврат по заказу {ev['posting']}{tag_of(ev.get('src'))}, {cb} ({'; '.join(parts)})"
