"""Private projections of the external sources. No order writes to external systems."""

import hashlib
import os
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Response
from psycopg.types.json import Jsonb
from pydantic import Field

from api import links020, rest
from api.models import Line, Money, Order, Payment, Shipment
from scripts import live_sources, pdf020
from scripts.access019 import NAMES, OWN, project

router = APIRouter()
CHANNELS = {
    "yunus": ["Ozon", "Яндекс Маркет"],
    "tel": ["Авито"],
    "office": ["Дилер", "Обычный"],
    "coordinator": ["Дилер", "Обычный"],
}
REQUIRED = {
    "sales": "sales",
    "sales2": "sales",
    "tel": "sales",
    "office": "coordinator",
    "coordinator": "coordinator",
    "yunus": "coordinator",
    "courier": "courier",
    "courier2": "courier",
    "warehouse": "warehouse",
    "warehouse2": "warehouse",
}


def initialize(db):
    from api.exchange021 import initialize as init_exchange

    init_exchange(db)
    links020.initialize(db)
    pdf020.initialize(db)
    from scripts import logistics024

    logistics024.initialize(db)
    from api import courier026

    courier026.initialize(db)
    from api import ozon_delivering028
    ozon_delivering028.initialize(db)
    from api import max_ingest
    from scripts import max_delivery

    max_ingest.initialize(db)
    max_delivery.initialize(db)
    from api import warehouse027

    warehouse027.initialize(db)
    from api import warehouse_upload

    warehouse_upload.initialize(db)
    # The unified app is deliberately independent of the legacy application migrations.
    db.execute("""CREATE TABLE IF NOT EXISTS crm.company_sources020 (
        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
        data jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.direct_payment_keys020(
        actor_id uuid NOT NULL REFERENCES crm.staff,
        token uuid NOT NULL, order_id uuid NOT NULL REFERENCES crm.orders,
        body jsonb NOT NULL, payment_id uuid UNIQUE NOT NULL REFERENCES crm.payments,
        PRIMARY KEY(actor_id,token))""")


def channel_map(db):
    return {
        r["id"]: CHANNELS[r["identity_subject"]]
        for r in db.execute(
            "SELECT id, identity_subject FROM staff WHERE identity_subject=ANY(%s)",
            (list(CHANNELS),),
        )
    }


def access_profile(s):
    if "director" in s.roles:
        return "director"
    if "operations" in s.roles:
        return "operations"
    row = s.db.execute(
        "SELECT identity_subject FROM staff WHERE id=%s AND active", (s.id,)
    ).fetchone()
    key = row["identity_subject"] if row else None
    if key not in NAMES or key in ("director", "operations"):
        return None
    if key in REQUIRED and REQUIRED[key] not in s.roles:
        return None
    if key in ("warehouse", "warehouse2"):
        warehouse = "balashikha" if key == "warehouse" else "tver"
        if not s.db.execute(
            "SELECT 1 FROM warehouses WHERE code=%s AND id=ANY(%s::uuid[])",
            (warehouse, s.warehouses),
        ).fetchone():
            return None
    return key


def _courier_links(s, rows):
    """Collapse only a confirmed bridge or dealer export for this courier's own shipment."""
    links = s.db.execute(
        """WITH candidates AS (
            SELECT x.board_key, l.shipment_id
              FROM logistics_orders024 x JOIN shipment_links l USING(source,account_key,external_id)
            UNION
            SELECT x.board_key, t.id
              FROM exchange_jobs021 j JOIN shipments t ON t.id::text=j.target
              JOIN orders o ON o.id=t.order_id AND o.channel='Дилер'
              JOIN logistics_orders024 x ON x.external_id=j.posting
                AND x.source='dealers_sheet' AND x.account_key='almaly'
             WHERE j.action='draft' AND j.state='confirmed'
        ), unique_links AS (
            SELECT board_key, shipment_id, count(*) OVER(PARTITION BY board_key) AS by_key,
                   count(*) OVER(PARTITION BY shipment_id) AS by_trip FROM candidates
        )
        SELECT l.board_key, t.id FROM unique_links l JOIN shipments t ON t.id=l.shipment_id
         WHERE t.courier_id=%s AND by_key=1 AND by_trip=1""",
        (s.id,),
    )
    owned = {link["board_key"]: str(link["id"]) for link in links}
    for row in rows:
        row.pop("crmShipmentId", None)
        if row["id"] in owned:
            row["crmShipmentId"] = owned[row["id"]]


def scoped(s, *, lock=False, courier=False, with_economy=False):
    identity = access_profile(s)
    record = s.db.execute(
        "SELECT data FROM company_sources020 WHERE singleton"
        + (" FOR SHARE" if lock else "")
    ).fetchone()
    if not identity or not record:
        return {"rows": [], "books": {}, "tasks": [], "stock": [], "warehouse": []}
    data = record["data"]
    from api import courier_handoff

    courier_handoff.apply_overrides(s.db, data)
    if os.getenv("CRM_COURIER_POOL")=="1" or os.getenv("CRM_PUBLIC_DOMAIN"):
        from api import ozon_delivering028
        ozon_delivering028.apply_assignments(s.db,data)
        ozon_delivering028.decorate(data)
    marketplace_status = {
        r.get("id"): str(r.get("market") or "").strip().lower()
        for r in data.get("rows") or []
        if isinstance(r, dict)
    }
    result = project(data, identity)
    if identity in ("courier", "courier2"):
        for r in result["rows"]:
            market = marketplace_status.get(r.get("id"), "")
            if market:
                r["ozonStatus"] = market
            # Площадка уже закрыла заказ, а строка доставки ещё активна — как в прежней
            # программе, заказ уходит из активных. «Ozon закрыт до вручения» (early) остаётся в работе.
            if (
                market in ("delivered", "cancelled")
                and r.get("delivery")
                and not r.get("fbs")
                and not r.get("early")
                and r.get("active")
            ):
                r["active"] = False
                r["status"] = "Доставлен" if market == "delivered" else "Отменён"
    if os.getenv("CRM_REPORTS_021") == "1":
        result["books"].pop("Люблино", None)
        result["books"].pop("Яуза", None)
    if os.getenv("CRM_EXCHANGE_021") == "1":
        result["exchangeEnabled"] = True
        if identity in {"director", "operations", "coordinator", "office"}:
            # Only fold the native entry into a confirmed, single-shipment DL.
            # Never match a customer, invoice or address heuristically.
            links = {
                row["posting"]: str(row["order_id"])
                for row in s.db.execute(
                    """SELECT j.posting, t.order_id FROM exchange_jobs021 j
                       JOIN shipments t ON t.id::text = j.target
                       JOIN orders o ON o.id = t.order_id
                       WHERE j.state='confirmed' AND j.action='draft' AND o.channel='Дилер'
                         AND (%s OR o.coordinator_id=%s)
                         AND NOT EXISTS (SELECT FROM shipments t2
                             WHERE t2.order_id=o.id AND t2.id<>t.id)""",
                    (identity in {"director", "operations"}, s.id),
                )
            }
            for row in result["rows"]:
                if row["channel"] == "Дилеры" and row["number"] in links:
                    row["crmOrderId"] = links[row["number"]]
    if (
        identity in OWN
        and not s.db.execute(
            """SELECT 1 FROM cashbook_staff m JOIN cashbooks b
          ON b.id=m.cashbook_id WHERE m.staff_id=%s AND b.code=%s""",
            (s.id, OWN[identity]),
        ).fetchone()
    ):
        result["books"] = {}
        if identity == "tver":
            result["stock"] = []
    if identity == "yunus":
        result["rows"] = [
            r for r in data["rows"] if r["channel"] in ("Ozon", "Яндекс Маркет")
        ]
    result["clients"] = []
    if identity in ("director", "operations"):
        result["unassigned"] = [
            r
            for r in data.get("clients", [])
            if r[-1].strip().casefold() not in ("чингиз", "эмиль")
        ]
    if identity in ("director", "operations", "yunus"):
        result["marketAt"] = data.get("marketAt")
    from scripts import logistics024

    if identity in {"director", "operations", "yunus"}:
        mapped = {
            link["board_key"]: str(link["id"])
            for link in s.db.execute(
                """SELECT x.board_key,o.id FROM logistics_orders024 x
              JOIN order_links l USING(source,account_key,external_id)
              JOIN orders o ON o.id=l.order_id
              WHERE x.source IN ('ozon_almaly','ym_remi') AND (%s OR o.coordinator_id=%s)""",
                (identity in {"director", "operations"}, s.id),
            )
        }
        result["rows"] = [
            {**r, "crmOrderId": mapped[r["id"]]} if r["id"] in mapped else r
            for r in result["rows"]
        ]
    result = logistics024.restrict(result, identity, data.get("exchange_versions", {}))
    if courier:
        from api import courier026

        if identity in courier026.DRIVER and result["rows"]:
            _courier_links(s, result["rows"])
        from api import courier_pool
        courier_pool.warehouse_board(s, result, identity)
        courier026.decorate(s, result, data, identity)
    if with_economy:
        from scripts import economy036

        economy036.expose(result, identity, data)
    return result


@router.get("/api/company/board")
def board(s: rest.User):
    return scoped(s, courier=True, with_economy=True)


@router.get("/api/company/documents/{key}")
def pdf(key: str, s: rest.User):
    private_copy = s.preview or "CRM_DOMAIN" in os.environ
    row = next(
        (
            r
            for r in scoped(s, lock=private_copy and not s.preview)["rows"]
            if r["id"] == key and r.get("delivery") is True and r.get("doc")
        ),
        None,
    )
    if not row:
        raise HTTPException(404, "resource_not_found")
    try:
        if private_copy:
            blob = pdf020.read(s.db, row)
        else:
            blob = pdf020.fetched(live_sources.document(row["number"]), row["doc"])
    except (ValueError, TypeError, KeyError, AttributeError, OSError, httpx.HTTPError):
        raise HTTPException(502, "document_unavailable") from None
    return Response(
        blob,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="almaly.pdf"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class LocalLine(Line):
    # The CRM distinguishes an unpriced item from a free one.
    unit_price: Money | None = None


class LocalOrder(Order):
    request_id: UUID | None = None
    items: list[LocalLine] = Field(min_length=1)


def create_once(body, s):
    import hashlib

    token = body.request_id
    fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    if token:
        s.db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,2402))", (str(token),)
        )
        prev = s.db.execute(
            "SELECT * FROM order_requests024 WHERE actor=%s AND request_id=%s",
            (s.id, token),
        ).fetchone()
        if prev:
            if prev["fingerprint"] != fingerprint:
                raise HTTPException(409, "request_changed")
            return rest.details(s, "orders", rest.get(s, "orders", prev["order_id"]))
    order = rest.create_order(
        CleanOrder.model_validate(body.model_dump(exclude={"request_id"})), s
    )
    if token:
        s.db.execute(
            "INSERT INTO order_requests024 VALUES(%s,%s,%s,%s)",
            (s.id, token, fingerprint, order["id"]),
        )
    return order


class CleanOrder(Order):
    items: list[LocalLine] = Field(min_length=1)


@router.post("/api/company/board/{key}/connect")
def connect_posting(key: str, s: rest.User):
    """Promote one current posting by its canonical key. No shipment, outbox or payment."""
    from pydantic import ValidationError

    from api.exchange021 import _fresh
    from scripts.logistics024 import source_key

    if access_profile(s) not in ("director", "operations", "yunus"):
        raise HTTPException(403, "forbidden")
    board = scoped(s, lock=True)
    row = next(
        (
            r
            for r in board["rows"]
            if r["id"] == key and r["channel"] in ("Ozon", "Яндекс Маркет")
        ),
        None,
    )
    if not row:
        raise HTTPException(404, "posting_missing")
    identity = source_key(row)
    if not s.db.execute(
        """SELECT 1 FROM logistics_orders024 WHERE (source,account_key,external_id,board_key)=(%s,%s,%s,%s) FOR UPDATE""",
        (*identity, key),
    ).fetchone():
        raise HTTPException(409, "awaiting_sync")
    link = s.db.execute(
        "SELECT order_id FROM order_links WHERE (source,account_key,external_id)=(%s,%s,%s)",
        identity,
    ).fetchone()
    if link:
        rest.get(s, "orders", link["order_id"])
        return {"id": str(link["order_id"])}
    if (
        not row.get("active")
        or row.get("different")
        or row.get("fbs")
        or not row.get("items")
        or not _fresh(board.get("ozonAt" if row["channel"] == "Ozon" else "marketAt"))
    ):
        raise HTTPException(409, "posting_unavailable")
    coordinator = s.db.execute(
        "SELECT id FROM staff WHERE active AND identity_subject='yunus'"
    ).fetchone()
    if not coordinator:
        raise HTTPException(409, "coordinator_missing")
    try:
        body = CleanOrder(
            channel=row["channel"],
            coordinator_id=coordinator["id"],
            items=[
                LocalLine(
                    sku=item.get("offer") or item.get("art") or "",
                    name=item.get("name") or item.get("offer") or "",
                    unit="уп.",
                    quantity=item.get("qty"),
                    unit_price=None,
                )
                for item in row["items"]
            ],
        )
    except ValidationError:
        raise HTTPException(409, "posting_items_incomplete") from None
    order = rest.create_order(body, s)
    s.db.execute(
        "INSERT INTO order_links(source,account_key,external_id,order_id) VALUES(%s,%s,%s,%s)",
        (*identity, order["id"]),
    )
    return {"id": str(order["id"])}


@router.post(
    "/api/orders/{key}/shipments",
    status_code=201,
    response_model=rest.out.ShipmentDetails,
)
def guard_linked_shipment(key: UUID, body: Shipment, s: rest.User):
    rest.manage_order(s, key)
    # A linked posting has exactly one delivery owner. No parallel native trip,
    # even if the sheet has not yet returned the external courier assignment.
    if s.db.execute(
        """SELECT 1 FROM order_links l JOIN logistics_orders024 x
           USING(source,account_key,external_id) WHERE l.order_id=%s""",
        (key,),
    ).fetchone():
        raise HTTPException(409, "use_linked_delivery")
    return rest.create_shipment(key, body, s)


class DirectPayment(Payment):
    idempotency_key: UUID


@router.post("/api/orders/{key}/payments", status_code=201)
def payment(key: UUID, body: DirectPayment, s: rest.User):
    rest.manage_order(s, key)
    token = body.idempotency_key
    fields = body.model_dump(exclude={"idempotency_key"}, mode="json")
    # Serialize retries even if an old key is accidentally submitted for a different order.
    lock = int.from_bytes(
        hashlib.sha256(s.id.bytes + token.bytes).digest()[:8], "big", signed=True
    )
    s.db.execute("SELECT pg_advisory_xact_lock(%s)", (lock,))
    existing = s.db.execute(
        """SELECT * FROM direct_payment_keys020 WHERE actor_id=%s AND token=%s""",
        (s.id, token),
    ).fetchone()
    if existing:
        if existing["order_id"] != key or existing["body"] != fields:
            raise HTTPException(409, "payment_key_conflict")
        return rest.get(s, "payments", existing["payment_id"])
    totals = rest.order_totals.enrich_orders(s, [{"id": key}])[0]
    if totals["remaining_rub"] is not None and body.amount > totals["remaining_rub"]:
        raise HTTPException(409, "payment_exceeds_total")
    row = rest.pay(key, Payment.model_validate(fields), s)
    s.db.execute(
        """INSERT INTO direct_payment_keys020(actor_id,token,order_id,body,payment_id)
                 VALUES (%s,%s,%s,%s,%s)""",
        (s.id, token, key, Jsonb(fields), row["id"]),
    )
    return row
