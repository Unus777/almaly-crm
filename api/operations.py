import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from api import cashbooks, push
from api import responses as out
from api.access import (
    LEADS,
    OFFICE,
    SALES,
    Session,
    event,
    get,
    insert,
    patch,
    rows,
    session,
)
from api.models import Input, Text

router = APIRouter(prefix="/api")
User = Annotated[Session, Depends(session, scope="function")]


class Line(Input):
    sku: Text
    name: Text
    quantity: int = Field(gt=0, le=999999999)
    unit: Text = "уп"


class Move(Input):
    origin_id: UUID
    destination_id: UUID
    origin_owner: UUID
    destination_owner: UUID
    scheduled_on: date
    document_ref: Text
    items: list[Line] = Field(min_length=1, max_length=500)


class MovementLine(BaseModel):
    id: UUID
    transfer_id: UUID
    sku: str
    name: str | None
    quantity: Decimal
    received: Decimal | None
    unit: str


class Movement(BaseModel):
    origin_name: str
    origin_code: str
    destination_name: str
    destination_code: str
    origin_owner_name: str | None
    destination_owner_name: str | None
    id: UUID
    origin_id: UUID
    destination_id: UUID
    origin_owner: UUID | None
    destination_owner: UUID | None
    scheduled_on: date | None
    document_ref: str | None
    sender_id: UUID | None
    receiver_id: UUID | None
    sent_at: datetime | None
    received_at: datetime | None
    state: Literal["planned", "sent", "received"]
    items: list[MovementLine]


def movements(s, page):
    if not page:
        return page
    index = {r["id"]: r for r in page}
    for r in page:
        r["state"] = (
            "received" if r["received_at"] else "sent" if r["sent_at"] else "planned"
        )
        r["items"] = []
    ids = list(index)
    for labels in s.db.execute(
        """
        SELECT t.id,a.name origin_name,a.code origin_code,b.name destination_name,b.code destination_code,
               x.display_name origin_owner_name,y.display_name destination_owner_name
        FROM transfers t JOIN warehouses a ON a.id=t.origin_id JOIN warehouses b ON b.id=t.destination_id
        LEFT JOIN staff x ON x.id=t.origin_owner LEFT JOIN staff y ON y.id=t.destination_owner
        WHERE t.id=ANY(%s)""",
        (ids,),
    ):
        index[labels["id"]].update(labels)
    for line in s.db.execute(
        "SELECT * FROM transfer_items WHERE transfer_id=ANY(%s) ORDER BY id", (ids,)
    ):
        index[line["transfer_id"]]["items"].append(line)
    return page


def movement(s, r):
    return movements(s, [r])[0]


def log(s, column, key, action, comment=None):
    return insert(
        s,
        "work_log",
        {column: key, "actor_id": s.id, "action": action, "comment": comment},
    )


def workers(s, site):
    return {
        r["staff_id"]
        for r in s.db.execute(
            """SELECT w.staff_id FROM warehouse_staff w
 JOIN staff_roles r USING(staff_id) JOIN staff a ON a.id=w.staff_id
 WHERE warehouse_id=%s AND r.role='warehouse' AND a.active""",
            (site,),
        )
    }


def moved(s, r, state):
    key = r["id"]
    log(s, "transfer_id", key, state)
    event(s, "transfer_id", key, "transfer." + state)
    recipients = workers(s, r["destination_id"]) | {r["origin_owner"], r["created_by"]}
    recipients.update(
        x["staff_id"]
        for x in s.db.execute(
            "SELECT staff_id FROM staff_roles WHERE role IN ('director','operations')"
        )
    )
    for uid in recipients - {None}:
        push.notify(
            s.db,
            "transfer." + state,
            {
                "planned": "Запланировано перемещение",
                "sent": "Склад отправил товар",
                "received": "Склад принял товар",
            }[state],
            "moves",
            key,
            recipient=uid,
        )
    return movement(s, r)


@router.post("/transfers", status_code=201, response_model=Movement)
def create_transfer(body: Move, s: User):
    s.require(*OFFICE)
    if (
        body.origin_id == body.destination_id
        or body.origin_owner not in workers(s, body.origin_id)
        or body.destination_owner not in workers(s, body.destination_id)
    ):
        raise HTTPException(422, "invalid_warehouse_assignment")
    r = insert(
        s, "transfers", dict(body.model_dump(exclude={"items"}), created_by=s.id)
    )
    for x in body.items:
        insert(s, "transfer_items", dict(x.model_dump(), transfer_id=r["id"]))
    return moved(s, r, "planned")


@router.get("/transfers", response_model=list[Movement])
def list_moves(
    s: User,
    warehouse_id: UUID | None = None,
    pending: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    where = "r.received_at IS NULL" if pending else "true"
    if warehouse_id:
        where += " AND %(site)s IN (r.origin_id,r.destination_id)"
    return movements(
        s, rows(s, "transfers", where, site=warehouse_id, limit=limit, offset=offset)
    )


@router.get("/transfers/{key}", response_model=Movement)
def get_move(key: UUID, s: User):
    return movement(s, get(s, "transfers", key))


def confirm(s, key, receiving):
    s.require("warehouse")
    r = get(s, "transfers", key, True)
    if r["destination_id" if receiving else "origin_id"] not in s.warehouses:
        raise HTTPException(403, "wrong_warehouse")
    if (
        bool(r["sent_at"]) != receiving
        or r["received_at"]
        or (receiving and r["sender_id"] == s.id)
    ):
        raise HTTPException(409, "invalid_transition")
    if receiving:
        s.db.execute(
            "UPDATE transfer_items SET received=quantity WHERE transfer_id=%s", (key,)
        )
    fields = (
        "received_at=clock_timestamp(),receiver_id"
        if receiving
        else "sent_at=clock_timestamp(),sender_id"
    )
    r = s.db.execute(
        f"UPDATE transfers SET {fields}=%s WHERE id=%s RETURNING *", (s.id, key)
    ).fetchone()
    return moved(s, r, "received" if receiving else "sent")


@router.post("/transfers/{key}/send", response_model=Movement)
def send(key: UUID, s: User):
    return confirm(s, key, False)


@router.post("/transfers/{key}/receive", response_model=Movement)
def receive(key: UUID, s: User):
    return confirm(s, key, True)


class Comment(Input):
    comment: Text


@router.post("/orders/{key}/comments", status_code=201, response_model=out.ActivityRow)
def order_comment(key: UUID, body: Comment, s: User):
    get(s, "orders", key, True)
    record = insert(
        s, "comments", {"order_id": key, "author_id": s.id, "body": body.comment}
    )
    return insert(
        s,
        "activity",
        {
            "order_id": key,
            "actor_id": s.id,
            "event_type": "order.comment",
            "details": Jsonb(
                {"comment_id": str(record["id"]), "comment": body.comment}
            ),
        },
    )


Resource = Literal["warehouse-jobs", "transfers", "tasks"]
links = {
    "warehouse-jobs": ("warehouse_jobs", "job_id"),
    "transfers": ("transfers", "transfer_id"),
    "tasks": ("tasks", "task_id"),
    "documents": ("document_versions", "document_id"),
}


def parent(s, resource, key, write=False):
    table, column = links[resource]
    row = get(s, table, key)
    if (
        write
        and resource == "warehouse-jobs"
        and not ("warehouse" in s.roles and row["warehouse_id"] in s.warehouses)
    ):
        s.require(*OFFICE)
    return column


class HistoryItem(BaseModel):
    id: int
    actor_id: UUID
    task_id: UUID | None
    transfer_id: UUID | None
    job_id: UUID | None
    action: str
    comment: str | None
    created_at: datetime


@router.get("/{resource}/{key}/history", response_model=list[HistoryItem])
def history(resource: Resource, key: UUID, s: User) -> list[dict]:
    column = parent(s, resource, key)
    return s.db.execute(
        f"SELECT * FROM work_log WHERE {column}=%s ORDER BY id", (key,)
    ).fetchall()


@router.post("/{resource}/{key}/comments", status_code=201, response_model=HistoryItem)
def comment(resource: Resource, key: UUID, body: Comment, s: User) -> dict:
    return log(s, parent(s, resource, key, True), key, "comment", body.comment)


class FileInfo(BaseModel):
    id: UUID
    mime: str
    author_id: UUID
    created_at: datetime
    document_id: UUID | None


class Location(BaseModel):
    cashbook_code: str
    year: int
    month: int


@router.get("/cashbook-entries/{key}", response_model=Location)
def cash_location(key: UUID, s: User):
    ids = [b["id"] for b in cashbooks.accessible(s)]
    row = s.db.execute(
        """SELECT code cashbook_code,extract(year from entry_date)::int AS year,extract(month from entry_date)::int AS month
 FROM cashbook_entries e JOIN cashbooks b ON b.id=e.cashbook_id WHERE e.id=%s AND b.id=ANY(%s::uuid[])""",
        (key, ids),
    ).fetchone()
    if not row:
        raise HTTPException(404, "entry_not_found")
    return row


@router.get("/handoffs", response_model=list[out.HandoffsRow])
def incoming(s: User, pending: bool = False):
    s.require(*OFFICE)
    return s.db.execute(
        """SELECT * FROM handoffs WHERE (%s OR coordinator_id=%s)
 AND (NOT %s OR accepted_at IS NULL) ORDER BY sent_at DESC""",
        (bool(s.roles.intersection(LEADS)), s.id, pending),
    ).fetchall()


@router.get("/notifications/unread-count")
def unread(s: User) -> dict[str, int]:
    return s.db.execute(
        "SELECT count(*) count FROM notifications WHERE staff_id=%s AND read_at IS NULL",
        (s.id,),
    ).fetchone()


@router.post("/notifications/read-all")
def read_all(s: User) -> dict[str, int]:
    return {
        "updated": s.db.execute(
            "UPDATE notifications SET read_at=now() WHERE staff_id=%s AND read_at IS NULL",
            (s.id,),
        ).rowcount
    }


@router.get("/clients/duplicates", response_model=list[out.ClientsRow])
def duplicates(s: User, phone: str | None = None, inn: str | None = None):
    s.require(*SALES)
    if not phone and not inn:
        raise HTTPException(422, "identifier_required")
    return rows(
        s,
        "clients",
        """r.merged_into IS NULL AND (r.inn=nullif(regexp_replace(%(inn)s::text,'[^0-9]','','g'),'')
 OR r.phone_normalized=normalize_phone(%(phone)s) OR EXISTS(SELECT FROM contacts c WHERE c.client_id=r.id
 AND normalize_phone(c.phone)=normalize_phone(%(phone)s)))""",
        phone=phone,
        inn=inn,
    )


class Merge(Input):
    source_id: UUID
    confirm: Literal[True]


@router.post("/clients/{key}/merge", response_model=out.ClientsRow)
def merge(key: UUID, body: Merge, s: User):
    s.require(*LEADS)
    src = body.source_id
    records = {
        r["id"]: r
        for r in rows(
            s, "clients", "r.id=ANY(%(ids)s::uuid[])", ids=[src, key], lock=True
        )
    }
    if len(records) != 2:
        raise HTTPException(422, "invalid_pair")
    a, b = records[key], records[src]
    if a["archived"] or b["merged_into"]:
        raise HTTPException(409, "invalid_merge")
    if a["kind"] != b["kind"]:
        raise HTTPException(409, "client_conflict")
    x, y = a["company_details"] or {}, b["company_details"] or {}
    if not isinstance(x, dict) or not isinstance(y, dict):
        raise HTTPException(409, "client_conflict")
    inns = {
        str(v).strip()
        for r, d in [(a, x), (b, y)]
        for v in (r["inn"], d.get("inn"), d.get("ИНН"))
        if v
    }
    if len(inns) > 1 or any(x[k] != y[k] for k in x.keys() & y.keys()):
        raise HTTPException(409, "client_conflict")
    if b["phone"] or b["email"] or b["contact_person"]:
        insert(
            s,
            "contacts",
            {
                "client_id": key,
                "name": b["contact_person"] or b["name"],
                "phone": b["phone"],
                "email": b["email"],
            },
        )
    patch(
        s,
        "clients",
        src,
        {"merged_into": key, "archived": True, "phone": None, "inn": None},
    )
    for t in ("contacts", "deals", "orders", "tasks", "activity"):
        s.db.execute(f"UPDATE {t} SET client_id=%s WHERE client_id=%s", (key, src))
    insert(
        s,
        "activity",
        {
            "client_id": key,
            "actor_id": s.id,
            "event_type": "client.merged",
            "details": Jsonb({"source_id": str(src)}),
        },
    )
    return patch(
        s,
        "clients",
        key,
        {
            **{
                k: a[k] or b[k]
                for k in (
                    "contact_person",
                    "email",
                    "next_contact_at",
                    "address",
                    "region",
                    "first_contact",
                    "comment",
                )
            },
            "phone": a["phone"] or b["phone"],
            "inn": next(iter(inns), None),
            "company_details": Jsonb(y | x) if x or y else None,
        },
    )


FileResource = Literal["warehouse-jobs", "transfers", "tasks", "documents"]
types = {
    "application/pdf": (b"%PDF-", b"%%EOF", "pdf"),
    "image/jpeg": (b"\xff\xd8\xff", b"\xff\xd9", "jpg"),
    "image/png": (b"\x89PNG\r\n\x1a\n", b"IEND\xaeB\x60\x82", "png"),
}
binary = {
    "requestBody": {
        "required": True,
        "content": {
            t: {"schema": {"type": "string", "format": "binary"}} for t in types
        },
    }
}


async def upload(request: Request):
    mime = request.headers.get("content-type", "").split(";")[0]
    if mime not in types:
        raise HTTPException(415, "unsupported_type")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 8388608:
            raise HTTPException(413, "too_large")
        data.extend(chunk)
    start, end, _ = types[mime]
    if not data.startswith(start) or not data.rstrip().endswith(end):
        raise HTTPException(415, "invalid_signature")
    return mime, bytes(data)


@router.post(
    "/{resource}/{key}/files",
    response_model=FileInfo,
    status_code=201,
    openapi_extra=binary,
)
def attach(
    resource: FileResource,
    key: UUID,
    s: User,
    payload: Annotated[tuple, Depends(upload)],
):
    column = parent(s, resource, key, True)
    mime, data = payload
    if resource == "documents":
        s.require(*OFFICE)
        doc = get(s, "document_versions", key)
        if (
            mime != "application/pdf"
            or doc["kind"] != "packing"
            or hashlib.sha256(data).hexdigest() != doc["sha256"]
        ):
            raise HTTPException(422, "document_mismatch")
    row = insert(
        s, "work_files", {column: key, "author_id": s.id, "mime": mime, "content": data}
    )
    if resource != "documents":
        log(s, column, key, "file", str(row["id"]))
    return row


@router.get("/{resource}/{key}/files", response_model=list[FileInfo])
def files(resource: FileResource, key: UUID, s: User):
    column = parent(s, resource, key)
    return s.db.execute(
        f"SELECT id,mime,author_id,created_at,document_id FROM work_files WHERE {column}=%s ORDER BY created_at",
        (key,),
    ).fetchall()


@router.get(
    "/files/{key}",
    response_class=Response,
    responses={200: {"content": binary["requestBody"]["content"]}},
)
def download(key: UUID, s: User):
    r = s.db.execute(
        "SELECT job_id,transfer_id,task_id,document_id,mime FROM work_files WHERE id=%s",
        (key,),
    ).fetchone()
    if not r:
        raise HTTPException(404, "file_not_found")
    for resource, (_, column) in links.items():
        if r[column]:
            parent(s, resource, r[column])
    data = s.db.execute(
        "SELECT content FROM work_files WHERE id=%s", (key,)
    ).fetchone()["content"]
    return Response(
        data,
        media_type=r["mime"],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{key}.{types[r["mime"]][2]}"',
        },
    )
