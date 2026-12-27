"""Transactional inbox, external delivery identities and outbound CRM changes."""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.types.json import Jsonb
from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from api.access import connect
from api.models import Input, Money, Text


class BridgeError(BaseModel):
    detail: str


router = APIRouter(
    prefix="/api/bridge",
    tags=["delivery bridge"],
    responses={code: {"model": BridgeError} for code in (401, 403, 422, 503)},
)
service_auth = HTTPBearer(auto_error=False, scheme_name="BridgeBearer")
Origin = Literal["ozon_almaly", "ozon_remi", "dealers_sheet"]
Source = Literal[Origin, "maxbot"]
Key = Annotated[str, Field(min_length=1, max_length=200)]
Measure = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=3)]
Metric = Annotated[Decimal, Field(max_digits=16, decimal_places=2)]
DEALER_CHANNELS = {"dealer", "dealers", "dealers_sheet", "дилер", "дилеры"}
STATES = {
    "planned": "planned",
    "новый": "planned",
    "согласован": "planned",
    "назначен": "planned",
    "in_transit": "in_transit",
    "в пути": "in_transit",
    "в дороге": "in_transit",
    "delivered": "delivered",
    "доставлен": "delivered",
    "доставлено": "delivered",
    "partial": "partial",
    "частично": "partial",
    "failed": "failed",
    "не доставлен": "failed",
    "cancelled": "cancelled",
    "отменён": "cancelled",
    "отменен": "cancelled",
}


class Snapshot(Input):
    source: Source
    account_key: Key
    event_key: Key = Field(validation_alias=AliasChoices("event_key", "event_id"))
    revision: int = Field(
        ge=0, le=9223372036854775807, validation_alias=AliasChoices("revision", "version")
    )
    origin_source: Origin | None = None
    posting_number: Key | None = None
    dealer_row_id: Key | None = None
    external_order_id: Key | None = None
    outbox_id: UUID | None = None
    delivered: dict[UUID, Measure] | None = None
    channel: Key | None = None
    number_1c: Key | None = None
    address: Text | None = None
    phone: Key | None = None
    recipient: Key | None = None
    packs_text: Annotated[str, Field(min_length=1, max_length=65536)] | None = Field(
        default=None, validation_alias=AliasChoices("packs_text", "packs")
    )
    m2: Measure | None = None
    weight_kg: Measure | None = None
    rub_per_m2: Metric | None = None
    net_profit_rub: Metric | None = None
    cost_rub: Money | None = None
    courier_id: Key | None = Field(default=None, validation_alias=AliasChoices("courier_id", "courier"))
    status: Key | None = None
    scheduled_on: date | None = Field(
        default=None, validation_alias=AliasChoices("scheduled_on", "date")
    )
    delivery_window: Key | None = Field(
        default=None, validation_alias=AliasChoices("delivery_window", "window")
    )
    lat: Annotated[Decimal, Field(ge=-90, le=90)] | None = None
    lng: Annotated[Decimal, Field(ge=-180, le=180)] | None = None

    @field_validator("packs_text", "dealer_row_id", mode="before")
    @classmethod
    def numeric_identifier(cls, value):
        return str(value) if type(value) is int else value

    @model_validator(mode="after")
    def validate_keys(self):
        if bool(self.posting_number) == bool(self.dealer_row_id):
            raise ValueError("Specify exactly one shipment identifier")
        if self.source != "maxbot" and self.origin_source not in (None, self.source):
            raise ValueError("Conflicting source")
        if self.origin is None or (self.origin == "dealers_sheet") != bool(self.dealer_row_id):
            raise ValueError("Specify the matching original channel for MaxBot")
        if ("lat" in self.model_fields_set) != ("lng" in self.model_fields_set) or (
            self.lat is None
        ) != (self.lng is None):
            raise ValueError("Coordinates must be submitted together")
        if "status" in self.model_fields_set and not self.status:
            raise ValueError("A shipment state cannot be empty")
        if self.outbox_id and self.source != "dealers_sheet":
            raise ValueError("Only a dealer sheet may echo a CRM creation")
        if self.delivered is not None and not self.status:
            raise ValueError("Expected a delivery state")
        return self

    @property
    def origin(self):
        if self.source != "maxbot":
            return self.source
        return self.origin_source or (
            "dealers_sheet"
            if self.dealer_row_id
            else self.channel
            if self.channel in ("ozon_almaly", "ozon_remi")
            else None
        )

    @property
    def external_id(self):
        return self.posting_number or self.dealer_row_id


class Result(BaseModel):
    outcome: Literal["applied", "duplicate", "stale"]
    order_id: UUID
    shipment_id: UUID
    event_key: str


class Envelope(BaseModel):
    id: UUID
    sequence_no: int
    order_id: UUID
    event_type: str
    payload: dict[str, JsonValue]
    created_at: datetime
    published_at: datetime | None
    attempts: int


class Report(BaseModel):
    last_sync_at: datetime | None
    ozon_orders: int
    dealer_orders: int
    pending: int
    published: int
    errors: int
    last_error: str | None
    last_error_at: datetime | None


def authorize(permission):
    def dependency(token: Annotated[HTTPAuthorizationCredentials | None, Depends(service_auth)]):
        if not token:
            raise HTTPException(401, "bridge_token_required")
        with connect() as db:
            credential = db.execute(
                """SELECT * FROM bridge_tokens WHERE digest=%s AND expires_at>now()""",
                (hashlib.sha256(token.credentials.encode()).hexdigest(),),
            ).fetchone()
            if not credential:
                raise HTTPException(401, "invalid_bridge_token")
            if permission not in credential["permissions"]:
                raise HTTPException(403, "bridge_scope_required")
            try:
                yield db, credential
            except RequestValidationError:
                if permission == "ingest":
                    db.execute(
                        """INSERT INTO bridge_errors(error_code,source,account_key)
                        VALUES('invalid_fields',%s,%s)""",
                        (credential["source"], credential["account_key"]),
                    )
                    db.commit()
                raise

    return dependency


Receiver = Annotated[tuple, Depends(authorize("ingest"), scope="function")]
Worker = Annotated[tuple, Depends(authorize("outbox"), scope="function")]
Monitor = Annotated[tuple, Depends(authorize("status"), scope="function")]


def result(body, outcome, order, shipment):
    return Result(outcome=outcome, order_id=order, shipment_id=shipment, event_key=body.event_key)


def identities(db, body):
    # MaxBot's event namespace is distinct, its object identity belongs to the original account.
    key = (body.origin, body.account_key)
    order_ref = body.external_order_id or body.external_id
    order_link = db.execute(
        """SELECT order_id FROM order_links WHERE source=%s AND account_key=%s
                            AND external_id=%s""",
        (*key, order_ref),
    ).fetchone()
    shipment_link = db.execute(
        """SELECT shipment_id FROM shipment_links WHERE source=%s AND account_key=%s
                            AND external_id=%s""",
        (*key, body.external_id),
    ).fetchone()
    shipment_id = shipment_link["shipment_id"] if shipment_link else None
    order_ids = {order_link["order_id"]} if order_link else set()
    if body.outbox_id:
        # Echo an unguessable creation event, never trust arbitrary local object IDs.
        echo = db.execute(
            """SELECT o.order_id,(o.payload->>'shipment_id')::uuid AS shipment_id,
            r.channel FROM outbox o JOIN orders r ON r.id=o.order_id
            WHERE o.id=%s AND o.event_type IN ('dealer.created','shipment.created') FOR UPDATE OF r""",
            (body.outbox_id,),
        ).fetchone()
        if not echo or echo["channel"].casefold() not in DEALER_CHANNELS:
            raise HTTPException(409, "invalid_creation_event")
        order_ids.add(echo["order_id"])
        if echo["shipment_id"]:
            if shipment_id and shipment_id != echo["shipment_id"]:
                raise HTTPException(409, "shipment_identity_conflict")
            shipment_id = echo["shipment_id"]
        elif (
            not shipment_id
            and db.execute("SELECT 1 FROM shipments WHERE order_id=%s", (echo["order_id"],)).fetchone()
        ):
            raise HTTPException(409, "shipment_event_required")
        if db.execute(
            """SELECT 1 FROM order_links WHERE order_id=%s AND
             (source NOT IN ('dealers_sheet','maxbot') OR account_key<>%s)""",
            (echo["order_id"], body.account_key),
        ).fetchone():
            raise HTTPException(409, "order_identity_conflict")
    shipment = None
    if shipment_id:
        shipment = db.execute(
            "SELECT * FROM shipments WHERE id=%s FOR UPDATE", (shipment_id,)
        ).fetchone()
        if (
            not shipment_link
            and db.execute(
                "SELECT 1 FROM shipment_links WHERE shipment_id=%s", (shipment_id,)
            ).fetchone()
        ):
            raise HTTPException(409, "shipment_identity_conflict")
        order_ids.add(shipment["order_id"])
    if len(order_ids) > 1:
        raise HTTPException(409, "order_identity_conflict")
    if order_ids:
        order_id = order_ids.pop()
    else:
        order_id = db.execute(
            "INSERT INTO orders(channel) VALUES(%s) RETURNING id", (body.channel or body.origin,)
        ).fetchone()["id"]
    if not shipment:
        shipment = db.execute(
            "INSERT INTO shipments(order_id,method) VALUES(%s,'courier') RETURNING *", (order_id,)
        ).fetchone()
    return order_id, shipment


def save_links(db, body, order_id, shipment_id):
    for source in sorted({body.origin, body.source}):
        for table, column, external, local in [
            ("order_links", "order_id", body.external_order_id or body.external_id, order_id),
            ("shipment_links", "shipment_id", body.external_id, shipment_id),
        ]:
            saved = db.execute(
                f"""INSERT INTO {table}(source,account_key,external_id,{column})
                VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING {column}""",
                (source, body.account_key, external, local),
            ).fetchone()
            if not saved:
                saved = db.execute(
                    f"SELECT {column} FROM {table} WHERE source=%s AND account_key=%s AND external_id=%s",
                    (source, body.account_key, external),
                ).fetchone()
                if saved[column] != local:
                    raise HTTPException(409, "link_conflict")


def courier(db, external):
    if external is None:
        return None
    matches = db.execute(
        """SELECT s.id FROM staff s JOIN staff_roles r ON s.id=r.staff_id
        WHERE r.role='courier' AND s.active AND (s.id::text=%s OR s.identity_subject=%s)""",
        (external, external),
    ).fetchall()
    if len(matches) != 1:
        raise HTTPException(422, "unknown_courier")
    return matches[0]["id"]


DELIVERY_FIELDS = {
    "number_1c",
    "address",
    "phone",
    "recipient",
    "packs_text",
    "m2",
    "weight_kg",
    "cost_rub",
    "courier_id",
    "status",
    "scheduled_on",
    "delivery_window",
    "lat",
    "lng",
}
FINANCE_FIELDS = {"rub_per_m2", "net_profit_rub"}


def record_delivery(db, shipment, state, delivered):
    items = db.execute(
        "SELECT item_id,planned,delivered FROM shipment_items WHERE shipment_id=%s", (shipment["id"],)
    ).fetchall()
    plan = {row["item_id"]: row["planned"] for row in items}
    if delivered is None:
        if state == "partial":
            if shipment["state"] == "partial":
                return
            raise HTTPException(422, "partial_quantities_required")
        if state != "delivered":
            return
        delivered = plan
    if delivered.keys() != plan.keys() or any(q > plan[k] for k, q in delivered.items()):
        raise HTTPException(422, "invalid_receipt")
    expected = "delivered" if delivered == plan else "partial" if any(delivered.values()) else "failed"
    if expected != state:
        raise HTTPException(422, "invalid_receipt")
    for row in items:
        q = delivered[row["item_id"]]
        if shipment["state"] == state and q != row["delivered"]:
            raise HTTPException(409, "receipt_conflict")
        db.execute(
            "UPDATE shipment_items SET delivered=%s WHERE shipment_id=%s AND item_id=%s",
            (q, shipment["id"], row["item_id"]),
        )


def project_packing(db, document):
    # Never guess which shipment owns the PDF of a split sale.
    if document["kind"] != "packing":
        return
    db.execute(
        """UPDATE shipments AS s SET number_1c=coalesce(%s,s.number_1c),
        packs_text=coalesce(%s,s.packs_text),weight_kg=coalesce(%s,s.weight_kg)
        WHERE s.order_id=%s AND EXISTS (SELECT FROM shipment_links l
            WHERE l.shipment_id=s.id AND l.source='dealers_sheet')
        AND NOT EXISTS (SELECT FROM shipments other WHERE other.order_id=s.order_id AND other.id<>s.id)""",
        (document["number_1c"], document["packs_text"], document["weight_kg"], document["order_id"]),
    )


def update_snapshot(db, body, shipment):
    native = body.source != "maxbot"
    owned = set(shipment["source_fields"])
    fields = body.model_fields_set & (DELIVERY_FIELDS | FINANCE_FIELDS)
    if not native:
        fields -= owned
    # Once MaxBot publishes a financial metric, a sheet cannot replace that metric.
    if native:
        fields -= {k for k in FINANCE_FIELDS if "maxbot:" + k in owned}
        owned.update(fields & DELIVERY_FIELDS)
    else:
        owned.update("maxbot:" + k for k in fields & FINANCE_FIELDS)
    changes = body.model_dump(include=fields)
    if body.origin == "dealers_sheet":
        packing = db.execute(
            """SELECT number_1c,packs_text,weight_kg,
                NOT EXISTS (SELECT FROM shipments WHERE order_id=d.order_id AND id<>%s) single_shipment
            FROM document_versions d WHERE order_id=%s AND kind='packing'
            ORDER BY created_at DESC, version DESC, id DESC LIMIT 1""",
            (shipment["id"], shipment["order_id"]),
        ).fetchone()
        if packing and packing["single_shipment"]:
            for k in ("number_1c", "packs_text", "weight_kg"):
                if packing[k] is not None:
                    changes[k] = packing[k]
    if "courier_id" in changes:
        if shipment["courier_locked"]:
            del changes["courier_id"]
        else:
            changes["courier_id"] = courier(db, body.courier_id)
            if changes["courier_id"] != shipment["courier_id"]:
                db.execute(
                    """UPDATE shipment_transfer_requests SET state='rejected'
                    WHERE shipment_id=%s AND state='pending'""",
                    (shipment["id"],),
                )
    if "status" in changes:
        state = STATES.get(changes.pop("status").casefold())
        if not state:
            raise HTTPException(422, "unknown_status")
        current = shipment["state"]
        if state != current:
            if current not in ("planned", "in_transit") or state == "planned":
                raise HTTPException(409, "status_regression")
            changes["state"] = state
        record_delivery(db, shipment, state, body.delivered)
    changes["source_fields"] = sorted(owned)
    assignments = ", ".join(f"{name}=%s" for name in changes)
    return db.execute(
        f"UPDATE shipments SET {assignments} WHERE id=%s RETURNING state",
        (*changes.values(), shipment["id"]),
    ).fetchone()["state"]


def apply_event(db, body):
    # Serialize first-time creation across both producers for the same account.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 6))", (body.account_key,))
    event = (body.source, body.account_key, body.event_key)
    encoded = json.dumps(body.model_dump(mode="json", exclude_unset=True), sort_keys=True)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    prior = db.execute(
        """SELECT p.payload_hash,p.shipment_id,s.order_id FROM processed_events p
         LEFT JOIN shipments s ON p.shipment_id=s.id WHERE p.source=%s AND p.account_key=%s AND p.event_key=%s""",
        event,
    ).fetchone()
    if prior:
        if prior["payload_hash"] != digest:
            raise HTTPException(409, "event_key_conflict")
        return result(body, "duplicate", prior["order_id"], prior["shipment_id"])

    order_id, shipment = identities(db, body)
    shipment_id = shipment["id"]
    latest = db.execute(
        """SELECT max(revision) AS revision FROM processed_events WHERE
        shipment_id=%s AND source=%s AND account_key=%s AND outcome='applied'""",
        (shipment_id, body.source, body.account_key),
    ).fetchone()["revision"]
    outcome = "stale" if latest is not None and body.revision <= latest else "applied"
    if outcome == "applied":
        save_links(db, body, order_id, shipment_id)
        state = update_snapshot(db, body, shipment)
        if body.channel and body.source != "maxbot" and latest is None and not body.outbox_id:
            db.execute(
                "UPDATE orders SET channel=%s WHERE id=%s AND channel=%s",
                (body.channel, order_id, body.origin),
            )
        db.execute(
            """INSERT INTO activity(order_id,event_type,details) VALUES (%s,'bridge.ingested',%s)""",
            (
                order_id,
                Jsonb(
                    {
                        "source": body.source,
                        "shipment_id": str(shipment_id),
                        "revision": body.revision,
                        "state": state,
                    }
                ),
            ),
        )
    db.execute(
        """INSERT INTO processed_events(source,account_key,event_key,shipment_id,payload_hash,revision,outcome)
                  VALUES(%s,%s,%s,%s,%s,%s,%s)""",
        (*event, shipment_id, digest, body.revision, outcome),
    )
    return result(body, outcome, order_id, shipment_id)


@router.post("/ingest", response_model=Result, responses={409: {"model": BridgeError}})
def ingest(body: Snapshot, service: Receiver):
    db, credential = service
    if (credential["source"] and credential["source"] != body.source) or (
        credential["account_key"] and credential["account_key"] != body.account_key
    ):
        raise HTTPException(403, "bridge_source_forbidden")
    try:
        with db.transaction():
            return apply_event(db, body)
    except (HTTPException, psycopg.DataError, psycopg.IntegrityError) as exc:
        error = exc if isinstance(exc, HTTPException) else HTTPException(422, "invalid_record")
        if isinstance(exc, psycopg.IntegrityError) and exc.diag.constraint_name == "warehouse_dispatch_required":
            error = HTTPException(409, "warehouse_dispatch_required")
        db.execute(
            "INSERT INTO bridge_errors(error_code,source,account_key) VALUES(%s,%s,%s)",
            (error.detail, body.source, body.account_key),
        )
        db.commit()
        raise error


def enqueue(db, order_id, event_type, *, shipment=None, **payload):
    """Persist an immutable, non-financial delivery projection with the business change."""
    payload["orders"] = db.execute(
        """SELECT source,account_key,external_id FROM order_links
        WHERE order_id=%s ORDER BY source,account_key,external_id""",
        (order_id,),
    ).fetchall()
    if event_type == "dealer.created":
        payload["items"] = db.execute(
            """SELECT id,sku,name,quantity,unit FROM order_items
            WHERE order_id=%s ORDER BY id""",
            (order_id,),
        ).fetchall()
    if shipment:
        sid = shipment["id"]
        payload["shipment_id"] = sid
        payload["shipments"] = db.execute(
            """SELECT source,account_key,external_id FROM shipment_links
            WHERE shipment_id=%s ORDER BY source,account_key,external_id""",
            (sid,),
        ).fetchall()
        payload.update(
            {
                k: shipment[k]
                for k in (
                    "courier_id",
                    "courier_locked",
                    "state",
                    "method",
                    "scheduled_on",
                    "delivery_window",
                    "comment",
                    "address",
                    "phone",
                    "recipient",
                    "lat",
                    "lng",
                    "number_1c",
                    "packs_text",
                    "weight_kg",
                    "m2",
                    "cost_rub",
                )
            }
        )
        if shipment["courier_id"]:
            payload["courier_subject"] = db.execute(
                "SELECT identity_subject FROM staff WHERE id=%s", (shipment["courier_id"],)
            ).fetchone()["identity_subject"]
        payload["items"] = db.execute(
            """SELECT item_id,planned,delivered FROM shipment_items
            WHERE shipment_id=%s ORDER BY item_id""",
            (sid,),
        ).fetchall()
    db.execute(
        "INSERT INTO outbox(order_id,event_type,payload) VALUES(%s,%s,%s::jsonb)",
        (order_id, event_type, json.dumps(payload, default=str)),
    )


@router.get("/outbox", response_model=list[Envelope])
def outbox(
    service: Worker,
    status: Literal["pending", "published", "all"] = "pending",
    limit: int = Query(100, ge=1, le=500),
    after: int = Query(0, ge=0, le=9223372036854775807),
):
    db, _ = service
    condition = {
        "pending": "published_at IS NULL",
        "published": "published_at IS NOT NULL",
        "all": "true",
    }[status]
    return db.execute(
        f"""SELECT * FROM outbox WHERE {condition} AND sequence_no>%s
                        ORDER BY sequence_no LIMIT %s""",
        (after, limit),
    ).fetchall()


@router.post("/outbox/{id}/ack", response_model=Envelope, responses={404: {"model": BridgeError}})
def ack(id: UUID, service: Worker):
    db, _ = service
    row = db.execute(
        """UPDATE outbox SET published_at=coalesce(published_at,clock_timestamp()),
            attempts=attempts+(published_at IS NULL)::int WHERE id=%s RETURNING *""",
        (id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "outbox_not_found")
    return row


@router.get("/status", response_model=Report)
def status(service: Monitor):
    db, _ = service
    return db.execute("""SELECT
        (SELECT max(processed_at) FROM processed_events WHERE outcome='applied') last_sync_at,
        (SELECT count(DISTINCT order_id) FROM order_links WHERE source IN ('ozon_almaly','ozon_remi')) ozon_orders,
        (SELECT count(DISTINCT order_id) FROM order_links WHERE source='dealers_sheet') dealer_orders,
        count(*) FILTER(WHERE published_at IS NULL) pending, count(published_at) published,
        (SELECT count(*) FROM bridge_errors) errors,
        (SELECT error_code FROM bridge_errors ORDER BY id DESC LIMIT 1) last_error,
        (SELECT occurred_at FROM bridge_errors ORDER BY id DESC LIMIT 1) last_error_at
        FROM outbox""").fetchone()
