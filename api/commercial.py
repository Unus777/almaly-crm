"""Client card and order totals for the live CRM."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from api.access import LEADS, SALES, event, get, insert, patch, scope
from api.models import Input, Text
from api.operations import Comment, User
from api.responses import ActivityRow

router = APIRouter(prefix="/api/clients", tags=["clients"])


def client_fields(body, current=None):
    data = body.model_dump(exclude_unset=True, exclude={"manager_id"})
    current = current or {}
    if "company_details" in data or "inn" in data:
        details = data.get("company_details", current.get("company_details")) or {}
        if not isinstance(details, dict):
            raise HTTPException(409, "client_conflict")
        inn = data.get("inn", current.get("inn"))
        values = {
            str(v).strip() for v in (inn, details.get("inn"), details.get("ИНН")) if v
        }
        if len(values) > 1:
            raise HTTPException(409, "client_conflict")
        if values:
            data["inn"] = values.pop()
        if data.get("company_details") is not None:
            data["company_details"] = Jsonb(details)
    return data


class ContactEdit(Input):
    name: Text | None = None
    phone: Text | None = None
    email: Text | None = None


class Contact(ContactEdit):
    name: Text


class ContactRow(BaseModel):
    name: str
    phone: str | None
    email: str | None
    id: UUID
    client_id: UUID


def client(s, key, write=False):
    if write:
        s.require(*SALES)
    r = get(s, "clients", key, write)
    if r["archived"]:
        raise HTTPException(404, "resource_not_found")
    if write and not s.roles.intersection(LEADS) and r["manager_id"] != s.id:
        raise HTTPException(403, "owner_required")


@router.get("/{key}/contacts", response_model=list[ContactRow])
def contacts(key: UUID, s: User):
    client(s, key)
    return s.db.execute(
        "SELECT * FROM contacts WHERE client_id=%s ORDER BY name,id", (key,)
    ).fetchall()


@router.post("/{key}/contacts", response_model=ContactRow, status_code=201)
def add_contact(key: UUID, body: Contact, s: User):
    client(s, key, True)
    result = insert(s, "contacts", dict(body.model_dump(), client_id=key))
    event(s, "client_id", key, "contact.created")
    return result


@router.patch("/{key}/contacts/{contact_id}", response_model=ContactRow)
def edit_contact(key: UUID, contact_id: UUID, body: ContactEdit, s: User):
    client(s, key, True)
    if not s.db.execute(
        "SELECT id FROM contacts WHERE client_id=%s AND id=%s FOR UPDATE",
        (key, contact_id),
    ).fetchone():
        raise HTTPException(404, "resource_not_found")
    event(s, "client_id", key, "contact.updated")
    return patch(s, "contacts", contact_id, body.model_dump(exclude_unset=True))


@router.delete("/{key}/contacts/{contact_id}", status_code=204)
def delete_contact(key: UUID, contact_id: UUID, s: User):
    client(s, key, True)
    if not s.db.execute(
        "DELETE FROM contacts WHERE client_id=%s AND id=%s", (key, contact_id)
    ).rowcount:
        raise HTTPException(404, "resource_not_found")
    event(s, "client_id", key, "contact.deleted")


@router.post("/{key}/comments", response_model=ActivityRow, status_code=201)
def add_comment(key: UUID, body: Comment, s: User):
    client(s, key, True)
    return insert(
        s,
        "activity",
        {
            "client_id": key,
            "actor_id": s.id,
            "event_type": "client.comment",
            "details": Jsonb(body.model_dump()),
        },
    )


@router.get("/{key}/history", response_model=list[ActivityRow])
def history(
    key: UUID,
    s: User,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    client(s, key)
    conditions = ["a.client_id=%(key)s"]
    for table, column in (
        ("orders", "order_id"),
        ("deals", "deal_id"),
        ("tasks", "task_id"),
    ):
        conditions.append(
            f"a.{column} IN (SELECT r.id FROM {table} r WHERE r.client_id=%(key)s AND {scope(table, s)})"
        )
    return s.db.execute(
        "SELECT a.* FROM activity a WHERE "
        + " OR ".join(conditions)
        + " ORDER BY a.occurred_at DESC,a.id DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"key": key, "me": s.id, "limit": limit, "offset": offset},
    ).fetchall()


class Purchases(BaseModel):
    orders: int
    revenue: Decimal | None
    unpriced: int


@router.get("/{key}/summary", response_model=Purchases)
def purchases(key: UUID, s: User, start: date | None = None, end: date | None = None):
    client(s, key)
    if start and end and start > end:
        raise HTTPException(422, "invalid_period")
    s.db.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
    return s.db.execute(
        f"""SELECT count(DISTINCT r.id) orders,
        CASE WHEN count(*)=count(i.unit_price) THEN coalesce(sum(round(x.delivered*i.unit_price,2)),0) END revenue,
        count(*) FILTER(WHERE i.unit_price IS NULL) unpriced
        FROM orders r JOIN shipments t ON t.order_id=r.id JOIN shipment_items x ON t.id=x.shipment_id
        JOIN order_items i ON i.id=x.item_id
        WHERE r.client_id=%(key)s AND {scope("orders", s)} AND x.delivered>0
        AND t.completed_at::date BETWEEN coalesce(%(start)s::date,'-infinity') AND coalesce(%(end)s::date,'infinity')""",
        {"key": key, "me": s.id, "start": start, "end": end},
    ).fetchone()
