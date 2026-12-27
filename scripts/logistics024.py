"""Reconcile source data without issuing dispatch, payments or marketplace writes."""

import json
import re

from psycopg.types.json import Jsonb

from scripts import live_sources, market020

FBS_WH = "1020005035230080"
EARLY = (
    "34506625-1100-1"  # Unit Calc, fbs.js: physical handover is confirmed separately
)
FIELDS = (
    "ext",
    "unload",
    "instruction",
    "driverNote",
    "closedAt",
    "amount",
    "lift",
    "pay",
    "cash",
    "cashDone",
    "price",
    "returnNote",
    "foreman",
    "agreed",
    "transfer",
    "ack",
    "travel",
    "onSite",
    "returnPrice",
    "early",
)
MONEY = {"amount", "lift", "pay", "price"}
PRICES = "https://api-seller.ozon.ru/v5/product/info/prices"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.logistics_orders024(
        source text NOT NULL, account_key text NOT NULL, external_id text NOT NULL,
        board_key text UNIQUE NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(source,account_key,external_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.logistics_pdf024(
        board_key text PRIMARY KEY, digest text NOT NULL, summary jsonb NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.order_requests024(
        actor uuid REFERENCES crm.staff, request_id uuid, fingerprint text NOT NULL,
        order_id uuid NOT NULL UNIQUE REFERENCES crm.orders, PRIMARY KEY(actor,request_id))""")


def metadata(row):
    method = row.get("delivery_method") or {}
    fbs = (
        str(method.get("warehouse_id")) == FBS_WH
        or method.get("warehouse") == "FBS Алмалы (Плитка 60×60 Розница)"
    )
    return {
        "fbs": fbs,
        "conditional": row.get("substatus") == "posting_conditionally_delivered",
    }


def details(row):
    # The unredacted Apps Script payload is never retained.
    for line in row[14].splitlines():
        if line.startswith("CRM024: "):
            obj = json.loads(line[8:])
            if not isinstance(obj, dict):
                raise ValueError("invalid trip")
            return {
                k: str(obj[k])[:1500]
                for k in FIELDS
                if isinstance(obj.get(k), (str, int, float)) and str(obj[k]).strip()
            }
    return {}


def add_prices(snapshot, config):
    import httpx

    offers = sorted(
        {
            i["offer"]
            for r in [*snapshot["orders"], *snapshot.get("history", [])]
            for i in r.get("items", [])
            if i.get("offer") and i.get("price")
        }
    )
    rates = {}
    # A pricing failure must never stall live orders. No default commission.
    try:
        for i in range(0, min(len(offers), 1000), 100):
            batch = offers[i : i + 100]
            data = live_sources.request(
                PRICES,
                {"filter": {"offer_id": batch, "visibility": "ALL"}, "limit": 100},
                live_sources._headers(config),
            )
            for info in data["items"]:
                if info.get("offer_id") not in batch:
                    continue
                rates[info["offer_id"]] = {
                    k: v
                    for k, v in (info.get("commissions") or {}).items()
                    if k in ("sales_percent_fbs", "sales_percent_rfbs")
                    and isinstance(v, (int, float))
                    and 0 < v <= 100
                }
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, OSError):
        pass
    if offers:
        snapshot["rates024"] = rates


def project(data, sheets, ozon):
    postings = {r["number"]: r for r in [*ozon.get("history", []), *ozon["orders"]]}
    for r in data["rows"]:
        num = r["number"]
        if r["channel"] == "Заявки":
            continue
        info = sheets.get("trip024", {}).get(num, {}) if r.get("delivery") else {}
        if info:
            r["trip024"] = dict(info)
        if r["channel"] != "Ozon":
            continue
        p = postings.get(num, {})
        blocked = data.get("exchange_versions", {}).get(num, {}).get("blocked")
        if blocked or p.get("fbs"):
            r["fbs"] = True
            # A warehouse handover is never a personal delivery.
            r["routeStatus"] = r["status"]
            r["driver"] = ""
            if r.get("market"):
                r["status"] = r["market"]
                r["active"] = r["market"] not in (
                    "delivered",
                    "cancelled",
                    "returned",
                    "partially_returned",
                )
            if r.get("different") and r.get("market") == "delivered":
                r["different"] = False
        if p.get("conditional"):
            r["conditional"] = True
        if (
            (info.get("early") or num == EARLY)
            and r["active"]
            and r.get("market") == "delivered"
        ):
            r["early"] = True
            r["different"] = False
        if r.get("items"):
            r["items"] = [dict(i) for i in r["items"]]
            prices = []
            for item in r["items"]:
                price = item.pop("price", None)
                commission = (
                    ozon.get("rates024", {})
                    .get(item.get("offer"), {})
                    .get("sales_percent_fbs" if r.get("fbs") else "sales_percent_rfbs")
                )
                prices.append([price, commission])
            if any(v[0] for v in prices):
                r["unit024"] = prices
    data["conflicts"] = sum(bool(r.get("different")) for r in data["rows"])


def source_key(row):
    channel = row["channel"]
    if channel == "Заявки":
        return None
    if channel == "Ozon":
        return "ozon_almaly", str(live_sources.CLIENT), row["number"]
    if channel == "Яндекс Маркет":
        return market020.SOURCE, str(market020.CAMPAIGN), row["number"]
    return (
        ("dealers_sheet" if channel == "Дилеры" else "delivery"),
        "almaly",
        row["number"],
    )


def reconcile(db, data):
    # Stable identity, not a second sale. Keep a tombstone if an old row leaves a feed.
    keys = [(*key, r["id"]) for r in data["rows"] if (key := source_key(r))]
    if len({k[:3] for k in keys}) != len(keys):
        raise ValueError("duplicate external identity")
    db.execute(
        """INSERT INTO crm.logistics_orders024(source,account_key,external_id,board_key)
        SELECT x[1],x[2],x[3],x[4] FROM jsonb_array_elements(%s::jsonb) t(elem),
        LATERAL (SELECT ARRAY(SELECT jsonb_array_elements_text(elem)) x) m
        ON CONFLICT(source,account_key,external_id) DO NOTHING""",
        (Jsonb(keys),),
    )
    existing = {
        (x["source"], x["account_key"], x["external_id"]): x["board_key"]
        for x in db.execute("SELECT * FROM crm.logistics_orders024")
    }
    if any(existing[k[:3]] != k[3] for k in keys):
        raise ValueError("identity changed")
    return len(keys)


def invoice(value):
    m = re.fullmatch(r"((?:УУ)?ЦБ)[\s–—-]*0*([0-9]+)", (value or "").strip().upper())
    return "-".join(m.groups()) if m else ""


def recover(r, summary):
    # Keep manual values and the original PDF; never infer a multi-invoice split.
    cb = str(r.get("cb") or "").strip()
    pdf = invoice(summary.get("cb"))
    if not pdf or not summary.get("packs"):
        r["invoiceReview"] = "Проверьте состав по оригиналу PDF"
    elif (
        cb
        and cb != r["number"]
        and invoice("ЦБ-" + cb if cb.isdecimal() else cb) != pdf
    ):
        r["invoiceReview"] = "Проверьте номера накладных и состав по PDF"
    else:
        if not cb or cb == r["number"]:
            r["inferredCb"] = True
            r["cb"] = summary["cb"]
        if "Вес 1С" not in (r.get("packs") or ""):
            r["sheetPacks"] = r.get("packs") or ""
            r["packs"] = summary["packs"]
            r["fromPdf"] = True
        elif r["packs"] != summary["packs"]:
            r["invoiceReview"] = "Состав в доставке отличается от PDF"


def pdfs(db, data, limit=8):
    from api import packing022

    rows = {r["id"]: r for r in data["rows"] if r.get("doc") and r.get("delivery")}
    if not rows:
        return
    cache = {
        r["board_key"]: r for r in db.execute("SELECT * FROM crm.logistics_pdf024")
    }
    # Read one file at a time; match the exact version, including posting.
    for key, r in sorted(rows.items(), key=lambda x: not x[1]["active"]):
        doc = r["doc"]
        version = (key, r["number"], doc.get("name"), doc.get("at"))
        meta = db.execute(
            """SELECT encode(sha256(data),'hex') AS digest FROM crm.company_pdfs020
             WHERE (id,number,name,doc_at)=(%s,%s,%s,%s)""",
            version,
        ).fetchone()
        if not meta:
            continue
        hit = cache.get(key)
        if not hit or hit["digest"] != meta["digest"]:
            if limit <= 0:
                continue
            limit -= 1
            blob = db.execute(
                """SELECT data FROM crm.company_pdfs020 WHERE (id,number,name,doc_at)=(%s,%s,%s,%s)
                        AND encode(sha256(data),'hex')=%s""",
                (*version, meta["digest"]),
            ).fetchone()
            if not blob:
                continue
            parsed = packing022.parse(bytes(blob["data"]))
            summary = {k: parsed[k] for k in ("cb", "packs") if parsed.get(k)}
            db.execute(
                """INSERT INTO crm.logistics_pdf024 VALUES(%s,%s,%s)
                        ON CONFLICT(board_key) DO UPDATE SET digest=excluded.digest,summary=excluded.summary""",
                (key, meta["digest"], Jsonb(summary)),
            )
        else:
            summary = hit["summary"]
        recover(r, summary)


def restrict(result, profile, meta):
    lead = profile in ("director", "operations")
    driver = profile in ("courier", "courier2")
    rows = []
    for src in result["rows"]:
        r = dict(src)
        if r["channel"] == "Ozon" and meta.get(r["number"], {}).get("blocked"):
            r["fbs"] = True
        # FBS warehouse handovers are no longer used: hide them for every profile.
        # rFBS (own courier delivery) rows are not flagged and stay untouched.
        if r.get("fbs"):
            continue
        if not lead and profile != "yunus":
            r.pop("unit024", None)
        if "trip024" in r:
            info = {k: v for k, v in r["trip024"].items() if k in FIELDS}
            if not lead:
                for k in MONEY:
                    if driver and k != "price":
                        continue
                    # Dealer delivery price ("Доставка дилера") is the courier's own trip price.
                    if driver and k == "price":
                        continue
                    if k == "price" and profile in ("coordinator", "office"):
                        continue
                    info.pop(k, None)
            if profile == "yunus":
                for k in ("cash", "cashDone", "returnPrice"):
                    info.pop(k, None)
            r["trip024"] = info
        rows.append(r)
    result["rows"] = rows
    return result
