"""Point-scoped cash register and reporting routes."""
import os
from calendar import monthrange
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, model_validator

from api.access import LEADS, OFFICE, Session, get, insert, patch, session
from api.models import Input, Money, Text
from api.order_totals import refresh_payment
from api.push import notify

router = APIRouter(prefix="/api", tags=["cashbooks"])
User = Annotated[Session, Depends(session, scope="function")]
Year = Annotated[int, Field(ge=1, le=9999)]
Month = Annotated[int, Field(ge=1, le=12)]
Area = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=3)]
Operation = Literal["income", "expense"]


class Book(BaseModel):
    id: UUID
    code: str
    name: str
    kind: Literal["office", "showroom"]
    opening_safe_rub: Decimal
    opening_elec_rub: Decimal
    default_transfers_electronic: bool


class MonthSettings(Input):
    transfers_electronic: StrictBool


class Period(MonthSettings):
    cashbook_id: UUID
    year: int
    month: int
    closed: bool


class EntryEdit(Input):
    entry_date: date | None = None
    order_number: str | None = None
    order_id: UUID | None = None
    op_type: Operation | None = None
    category: Text | None = None
    source: str | None = None
    counterparty: str | None = None
    phone: str | None = None
    comment: str | None = None
    m2: Area | None = None
    pay_method: str | None = None
    recipient: str | None = None
    income_rub: Money | None = None
    expense_rub: Money | None = None


class EntryValues(EntryEdit):
    entry_date: date
    op_type: Operation
    category: Text
    m2: Area = Decimal(0)
    income_rub: Money = Decimal(0)
    expense_rub: Money = Decimal(0)

    @model_validator(mode="after")
    def check_amount(self):
        income = self.op_type == "income"
        if (self.income_rub > 0) != income or (self.expense_rub > 0) == income:
            raise ValueError("Укажите одну положительную сумму по типу операции")
        if (self.category == "Электронные → сейф" and not income
                or self.category == "Сейф → электронные" and income):
            raise ValueError("Тип операции не соответствует направлению перевода")
        return self


class EntryCreate(EntryValues):
    record_order_payment: StrictBool = False
    idempotency_key: UUID | None = None


class WebEntry(Input):
    """Compatibility with the existing web form. Its local identity is display-only."""
    id: str | None = None
    branch: str
    year: Year
    month: Month
    date: date
    orderNo: str = ""
    op: Literal["приход", "расход"]
    cat: Text
    source: str = ""
    client: str = ""
    phone: str = ""
    comment: str = ""
    m2: Area = Decimal(0)
    payMethod: str = ""
    recipient: str = ""
    income: Money = Decimal(0)
    expense: Money = Decimal(0)
    fixRequested: Literal[False] = False
    fixApproved: Literal[False] = False
    author: str | None = None


class Entry(BaseModel):
    id: UUID
    cashbook_id: UUID
    entry_date: date
    order_number: str | None
    order_id: UUID | None
    op_type: Operation
    category: str
    source: str | None
    counterparty: str | None
    phone: str | None
    comment: str | None
    m2: Decimal
    pay_method: str | None
    recipient: str | None
    income_rub: Decimal
    expense_rub: Decimal
    author_id: UUID
    created_at: datetime
    fix_requested: bool
    fix_requested_by: UUID | None
    fix_reason: str | None
    fix_approved: bool
    fix_decided_by: UUID | None
    fix_decided_at: datetime | None


class Movement(Entry):
    safe_delta: Decimal
    elec_delta: Decimal
    balance_after: Decimal
    row_error: str


class Totals(BaseModel):
    opening_safe: Decimal = Decimal(0)
    closing_safe: Decimal = Decimal(0)
    opening_elec: Decimal = Decimal(0)
    closing_elec: Decimal = Decimal(0)
    revenue: Decimal = Decimal(0)
    m2_net: Decimal = Decimal(0)
    avg_price_m2: Decimal = Decimal(0)
    expenses_total: Decimal = Decimal(0)
    inkass_maryam: Decimal = Decimal(0)
    row_errors: int = 0
    negative_safe: bool = False

    def calculate_average(self):
        if self.m2_net > 0:
            self.avg_price_m2 = (self.revenue / self.m2_net).quantize(Decimal(1), rounding=ROUND_HALF_UP)


class BookSummary(Totals):
    code: str
    name: str
    kind: str
    transfers_electronic: bool
    closed: bool


class Summary(BaseModel):
    year: int
    month: int
    cashbooks: list[BookSummary]
    totals: Totals


class Statement(BaseModel):
    year: int
    month: int
    entries: list[Movement]
    summary: BookSummary


class Correction(Input):
    reason: Text


class Decision(Input):
    approved: StrictBool


def hidden_cashbooks():
    """Closed branches retain their accounting records and historical memberships."""
    return ("yauza", "lyublino") if os.getenv("CRM_REPORTS_021") == "1" else ()


def accessible(s, code=None, *, write=False):
    hidden = hidden_cashbooks()
    if code in hidden:
        raise HTTPException(404, "cashbook_not_found")
    lock = "FOR UPDATE" if write else "" if s.preview else "FOR SHARE"
    books = s.db.execute(f"""
        SELECT b.* FROM cashbooks b WHERE (%s::text IS NULL OR b.code=%s)
        AND (%s OR EXISTS(SELECT FROM cashbook_staff a WHERE a.cashbook_id=b.id AND a.staff_id=%s))
        ORDER BY b.code {lock}""", (code, code, bool(s.roles.intersection(LEADS)), s.id)).fetchall()
    if code is not None and not books:
        raise HTTPException(404, "cashbook_not_found")
    return [book for book in books if book["code"] not in hidden]


def ensure_period(s, book, year, month):
    if s.preview:
        return s.db.execute("""SELECT transfers_electronic,closed FROM cashbook_months
            WHERE cashbook_id=%s AND year=%s AND month=%s""", (book["id"], year, month)).fetchone() or {
            "transfers_electronic": book["default_transfers_electronic"], "closed": False
        }
    s.db.execute("""INSERT INTO cashbook_months(cashbook_id,year,month,transfers_electronic)
        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (book["id"], year, month, book["default_transfers_electronic"]))
    return s.db.execute("""SELECT * FROM cashbook_months
        WHERE cashbook_id=%s AND year=%s AND month=%s""", (book["id"], year, month)).fetchone()


def report(s, book, year, month, *, include_rows=False):
    period = ensure_period(s, book, year, month)
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    # Aggregate all history in PostgreSQL. Empty months carry both balances intact.
    amounts = s.db.execute("""
        SELECT coalesce(sum(safe_delta) FILTER(WHERE entry_date < %(start)s),0) AS prev_safe,
               coalesce(sum(elec_delta) FILTER(WHERE entry_date < %(start)s),0) AS prev_elec,
               coalesce(sum(safe_delta),0) AS safe, coalesce(sum(elec_delta),0) AS elec,
               coalesce(sum(income_rub) FILTER(WHERE entry_date >= %(start)s AND category='Продажа'),0) AS revenue,
               coalesce(sum(CASE WHEN op_type='income' THEN m2 ELSE -m2 END)
                        FILTER(WHERE entry_date >= %(start)s),0) AS m2_net,
               coalesce(sum(expense_rub) FILTER(WHERE entry_date >= %(start)s AND category<>'Сейф → электронные'),0) AS expenses_total,
               coalesce(sum(expense_rub) FILTER(WHERE entry_date >= %(start)s AND category='Инкассация (Марьям)'),0) AS inkass_maryam,
               count(*) FILTER(WHERE entry_date >= %(start)s AND row_error<>'') AS row_errors
        FROM cashbook_movements WHERE cashbook_id=%(id)s AND entry_date<=%(end)s""",
        dict(id=book["id"], start=start, end=end)).fetchone()
    summary = BookSummary(
        code=book["code"], name=book["name"], kind=book["kind"],
        transfers_electronic=period["transfers_electronic"], closed=period["closed"],
        opening_safe=book["opening_safe_rub"] + amounts.pop("prev_safe"),
        closing_safe=book["opening_safe_rub"] + amounts.pop("safe"),
        opening_elec=book["opening_elec_rub"] + amounts.pop("prev_elec"),
        closing_elec=book["opening_elec_rub"] + amounts.pop("elec"), **amounts)
    summary.calculate_average()
    summary.negative_safe = summary.closing_safe < 0
    if not include_rows:
        return summary
    entries = s.db.execute("""
        SELECT m.*, %s + sum(safe_delta) OVER (ORDER BY entry_date,created_at,id) AS balance_after
        FROM cashbook_movements m WHERE cashbook_id=%s AND entry_date BETWEEN %s AND %s
        ORDER BY entry_date,created_at,id""", (summary.opening_safe, book["id"], start, end)).fetchall()
    return Statement(year=year, month=month, entries=entries, summary=summary)


@router.get("/cashbooks", response_model=list[Book])
def cashbooks(s: User):
    return accessible(s)


@router.get("/cashbooks/summary", response_model=Summary)
def summary(year: Year, month: Month, s: User):
    items = [report(s, b, year, month) for b in accessible(s)]
    totals = Totals(**{key: sum(getattr(b, key) for b in items)
                       for key in Totals.model_fields if key not in ("avg_price_m2", "negative_safe")})
    totals.negative_safe = any(b.negative_safe for b in items)
    totals.calculate_average()
    return Summary(year=year, month=month, cashbooks=items, totals=totals)


@router.get("/cashbooks/{code}/entries", response_model=Statement)
def entries(code: str, year: Year, month: Month, s: User):
    return report(s, accessible(s, code)[0], year, month, include_rows=True)


@router.patch("/cashbooks/{code}/months/{year}/{month}", response_model=Period)
def configure_month(code: str, year: Year, month: Month, body: MonthSettings, s: User):
    s.require(*LEADS)
    book = accessible(s, code, write=True)[0]
    period = ensure_period(s, book, year, month)
    if period["closed"]:
        raise HTTPException(409, "month_closed")
    return s.db.execute("""UPDATE cashbook_months SET transfers_electronic=%s
        WHERE cashbook_id=%s AND year=%s AND month=%s RETURNING *""",
        (body.transfers_electronic, book["id"], year, month)).fetchone()


def validated(data):
    try:
        return EntryValues.model_validate(data)
    except ValueError as error:
        raise HTTPException(422, "invalid_cashbook_entry") from error


@router.post("/cashbooks/{code}/entries", response_model=Entry, status_code=201)
def add_entry(code: str, body: EntryCreate | WebEntry, s: User):
    book = accessible(s, code, write=True)[0]
    if isinstance(body, WebEntry):
        if (code, body.date.year, body.date.month) != (body.branch, body.year, body.month):
            raise HTTPException(422, "cashbook_period_mismatch")
        body = validated(dict(entry_date=body.date, order_number=body.orderNo, category=body.cat,
            op_type="income" if body.op=="приход" else "expense", source=body.source,
            counterparty=body.client, phone=body.phone, comment=body.comment, m2=body.m2,
            pay_method=body.payMethod, recipient=body.recipient, income_rub=body.income, expense_rub=body.expense))
    fields = body.model_dump(include=set(EntryValues.model_fields))
    data = dict(fields, author_id=s.id, cashbook_id=book["id"])
    linked = isinstance(body, EntryCreate) and body.record_order_payment
    token = body.idempotency_key if isinstance(body, EntryCreate) else None
    if linked != bool(token):
        raise HTTPException(422, "payment_key_required_with_flag")
    if body.order_id:
        get(s, "orders", body.order_id, lock=linked)
    if not linked:
        return insert(s, "cashbook_entries", data)
    s.require(*OFFICE, "sales")
    payment = payment_fields(data)
    # accessible(write=True) serializes retries within the point.
    previous = s.db.execute("""SELECT e.* FROM cashbook_receipts k JOIN cashbook_entries e ON e.id=k.entry_id
        WHERE k.cashbook_id=%s AND k.request_id=%s""", (book["id"], token)).fetchone()
    if previous:
        if any(previous[k] != v for k,v in data.items()):
            raise HTTPException(409, "payment_key_conflict")
        return previous
    entry = insert(s, "cashbook_entries", data)
    insert(s, "cashbook_receipts", dict(cashbook_id=book["id"], request_id=token, entry_id=entry["id"]))
    insert(s, "payments", dict(payment, order_id=body.order_id, cashbook_entry_id=entry["id"]))
    refresh_payment(s, body.order_id, linked=True)
    return entry


def payment_fields(data):
    if (not data["order_id"] or data["op_type"] != "income" or data["category"] != "Продажа"
            or not data["pay_method"]):
        raise HTTPException(422, "order_sale_required")
    return dict(amount=data["income_rub"], paid_on=data["entry_date"],
                method=data["pay_method"], comment=data["comment"])


def locked_entry(s, key):
    book = s.db.execute("""SELECT b.code FROM cashbooks b JOIN cashbook_entries e ON b.id=e.cashbook_id
                           WHERE e.id=%s""", (key,)).fetchone()
    if book:
        accessible(s, book["code"], write=True)
        row = s.db.execute("SELECT * FROM cashbook_entries WHERE id=%s FOR UPDATE", (key,)).fetchone()
        if row:
            return row
    raise HTTPException(404, "cashbook_not_found")


@router.post("/cashbook-entries/{id}/correction-request", response_model=Entry)
def request_correction(id: UUID, body: Correction, s: User):
    row = locked_entry(s, id)
    if row["fix_requested"] or row["fix_approved"]:
        raise HTTPException(409, "correction_in_progress")
    s.db.execute("SET LOCAL crm.cashbook_action='request'")
    updated = patch(s, "cashbook_entries", id, {"fix_reason": body.reason})
    notify(s.db, "cashbook.correction_requested", "Запрошено исправление кассы", "reports", id, roles=("director",))
    return updated


@router.post("/cashbook-entries/{id}/correction-decision", response_model=Entry)
def decide_correction(id: UUID, body: Decision, s: User):
    s.require("director")
    row = locked_entry(s, id)
    if not row["fix_requested"]:
        raise HTTPException(409, "no_pending_request")
    s.db.execute("SET LOCAL crm.cashbook_action='decision'")
    updated = patch(s, "cashbook_entries", id, {"fix_approved": body.approved})
    message = "Исправление разрешено" if body.approved else "Исправление отклонено"
    notify(s.db, "cashbook.correction_decided", message, "reports", id, recipient=row["fix_requested_by"])
    return updated


@router.patch("/cashbook-entries/{id}", response_model=Entry)
def correct_entry(id: UUID, body: EntryEdit, s: User):
    row = locked_entry(s, id)
    if "director" not in s.roles and not (row["fix_approved"] and row["fix_requested_by"] == s.id):
        raise HTTPException(403, "correction_approval_required")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "empty_update")
    if body.order_id:
        get(s, "orders", body.order_id)
    validated({k: row[k] for k in EntryValues.model_fields} | changes)
    linked = s.db.execute("SELECT id,order_id FROM payments WHERE cashbook_entry_id=%s", (id,)).fetchone()
    if linked:
        s.require(*OFFICE, "sales")
        if changes.get("order_id",row["order_id"]) != linked["order_id"]:
            raise HTTPException(409, "payment_order_locked")
        get(s, "orders", linked["order_id"], lock=True)
        patch(s, "payments", linked["id"], payment_fields(row | changes))
        refresh_payment(s, linked["order_id"], linked=True)
    return patch(s, "cashbook_entries", id, changes)
