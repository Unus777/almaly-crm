from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1,max_length=2048)]
Money = Annotated[Decimal, Field(ge=0,decimal_places=2,max_digits=14)]
Quantity = Annotated[Decimal, Field(gt=0,decimal_places=3,max_digits=14)]

class Input(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)

class ClientEdit(Input):
    contact_person: Text | None = None
    email: Text | None = None
    region: str | None = None
    address: str | None = None
    company_details: dict | None = None
    first_contact: date | None = None
    status: Text | None = None
    next_contact_at: datetime | None = None
    comment: str | None = None
    name: Text | None = None
    kind: Text | None = None
    city: str | None = None
    phone: str | None = None
    inn: Annotated[str,Field(pattern=r"^(\d{10}|\d{12})$")] | None = None

class Client(ClientEdit):
    name: Text
    kind: Text
    manager_id: UUID | None = None

class DealEdit(Input):
    stage: str | None = None
    requirement: str | None = None
    source: str | None = None
    next_step: str | None = None
    next_contact_at: datetime | None = None
    amount_rub: Money | None = None
    refusal_reason: str | None = None

class Deal(DealEdit):
    client_id: UUID

class Handoff(Input):
    coordinator_id: UUID

class Line(Input):
    sku: Text
    name: Text
    unit: Text
    quantity: Quantity
    unit_price: Money

class Order(Input):
    channel: Text
    coordinator_id: UUID
    client_id: UUID | None = None
    deal_id: UUID | None = None
    items: list[Line] = Field(min_length=1)

class Document(Input):
    document_key: Text
    kind: Literal["packing","invoice","contract","other"]
    number_1c: str | None = None
    sha256: str = Field(pattern="^[a-f0-9]{64}$")
    storage_key: Text
    packs_text: str | None = None
    weight_kg: Annotated[Decimal,Field(ge=0)] | None = None
    parsed_lines: list[dict] | None = None

class Allocation(Input):
    item_id: UUID
    planned: Quantity

class Job(Input):
    instructions: Text | None = None
    assignee_id: UUID | None = None
    warehouse_id: UUID
    document_version_id: UUID
    ship_on: date
    items: list[Allocation] = Field(min_length=1)

class JobState(Input):
    comment: Text | None = None
    state: Literal["accepted","picking","packed","shipped","issue","cancelled","returned"]

class ShipmentEdit(Input):
    delivery_window: Text | None = None
    comment: Text | None = None
    scheduled_on: date | None = None
    phone: str | None = None
    recipient: str | None = None
    address: str | None = None

class Shipment(ShipmentEdit):
    method: Literal["courier","pickup","carrier"]
    warehouse_id: UUID | None = None
    courier_id: UUID | None = None
    lat: Annotated[Decimal,Field(ge=-90,le=90)] | None = None
    lng: Annotated[Decimal,Field(ge=-180,le=180)] | None = None
    zone: str | None = None
    route: str | None = None
    distance_km: Money = Decimal(0)
    base_rub: Money = Decimal(0)
    rate_per_km: Money = Decimal(0)
    items: list[Allocation] = Field(min_length=1)

class Assignment(Input):
    courier_id: UUID
    mode: Literal["manual","automatic"] = "manual"

class Receipt(Input):
    delivered: dict[UUID,Annotated[Decimal,Field(ge=0,decimal_places=3)]]

class Transfer(Input):
    target_id: UUID
    reason: Text

class Decision(Input):
    state: Literal["approved","rejected"]

class Task(Input):
    department: Text | None = None
    client_id: UUID | None = None
    requires_review: bool = False
    recurrence_rule: Literal["daily","weekly"] | None = None
    steps: list[Text] = Field(default_factory=list,max_length=100)
    title: Text
    owner_id: UUID
    parent_id: UUID | None = None
    order_id: UUID | None = None
    starts_at: datetime | None = None
    due_at: datetime | None = None
    priority: int = Field(default=2,ge=1,le=3)
    expected_result: str | None = None
    assignees: list[UUID] = Field(default_factory=list)

class TaskState(Input):
    state: Literal["new","accepted","working","review","done","cancelled"] | None = None
    title: Text | None = None
    priority: int | None = Field(default=None,ge=1,le=3)
    starts_at: datetime | None = None
    due_at: datetime | None = None
    department: Text | None = None
    expected_result: str | None = None
    assignees: list[UUID] | None = None

class Payment(Input):
    amount: Annotated[Decimal,Field(gt=0,decimal_places=2)]
    paid_on: date
    method: Text
    comment: str | None = None
