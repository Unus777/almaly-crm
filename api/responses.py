"""Public REST response shapes for migration 003."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, JsonValue, computed_field


class ClientsRow(BaseModel):
    contact_person: str | None
    email: str | None
    next_contact_at: datetime | None
    comment: str | None
    id: UUID
    name: str
    kind: str
    manager_id: UUID
    city: str | None
    region: str | None
    address: str | None
    company_details: JsonValue | None
    first_contact: date | None
    status: str
    phone: str | None
    inn: str | None
    phone_normalized: str | None
    archived: bool

class DealsRow(BaseModel):
    id: UUID
    client_id: UUID
    manager_id: UUID
    stage: str
    source: str | None
    requirement: str | None
    amount_rub: Decimal | None
    next_step: str | None
    next_contact_at: datetime | None
    refusal_reason: str | None
    created_at: datetime
    archived: bool

class OrdersRow(BaseModel):
    total_rub: Decimal | None
    paid_rub: Decimal
    remaining_rub: Decimal | None
    has_unpriced: bool
    packs_count: Decimal
    items_count: int
    items_summary: str
    id: UUID
    number: int
    client_id: UUID | None
    deal_id: UUID | None
    coordinator_id: UUID | None
    channel: str
    payment_state: str
    state: str
    created_at: datetime

class DocumentVersionsRow(BaseModel):
    id: UUID
    order_id: UUID
    document_key: str
    version: int
    kind: str
    number_1c: str | None
    storage_key: str
    sha256: str
    packs_text: str | None
    weight_kg: Decimal | None
    parsed_lines: JsonValue | None
    created_at: datetime

class WarehouseJobsRow(BaseModel):
    instructions: str | None
    id: UUID
    order_id: UUID
    warehouse_id: UUID
    assignee_id: UUID | None
    document_version_id: UUID
    ship_on: date
    state: str

class ShipmentsRow(BaseModel):
    comment: str | None
    number_1c: str | None
    packs_text: str | None
    m2: Decimal | None
    weight_kg: Decimal | None
    delivery_window: str | None
    id: UUID
    order_id: UUID
    method: str
    warehouse_id: UUID | None
    courier_id: UUID | None
    scheduled_on: date | None
    address: str | None
    recipient: str | None
    phone: str | None
    cost_rub: Decimal | None
    state: str
    courier_locked: bool
    lat: Decimal | None
    lng: Decimal | None
    zone: str | None
    route: str | None
    distance_km: Decimal
    base_rub: Decimal
    rate_per_km: Decimal
    payout_rub: Decimal | None

class ShipmentTransferRequestsRow(BaseModel):
    id: UUID
    shipment_id: UUID
    requester_id: UUID
    target_id: UUID
    reason: str
    state: str
    decided_by: UUID | None
    created_at: datetime

class PaymentsRow(BaseModel):
    cashbook_entry_id: UUID | None
    id: UUID
    order_id: UUID
    amount: Decimal
    paid_on: date
    method: str
    comment: str | None

class TasksRow(BaseModel):
    department: str | None
    client_id: UUID | None
    requires_review: bool
    delay_reason: str | None
    finished_at: datetime | None
    series_id: UUID | None
    created_at: datetime
    @computed_field
    @property
    def overdue(self) -> bool:
        return bool(self.state not in ("done","cancelled") and self.due_at and self.due_at < datetime.now(timezone.utc))

    @computed_field
    @property
    def late(self) -> bool:
        return bool(self.state=="done" and self.due_at and self.finished_at and self.finished_at>self.due_at)

    id: UUID
    parent_id: UUID | None
    order_id: UUID | None
    author_id: UUID
    owner_id: UUID
    title: str
    expected_result: str | None
    starts_at: datetime | None = None
    due_at: datetime | None
    recurrence_rule: str | None
    priority: int
    state: str

class ActivityRow(BaseModel):
    id: int
    occurred_at: datetime
    actor_id: UUID | None
    client_id: UUID | None
    order_id: UUID | None
    task_id: UUID | None
    deal_id: UUID | None
    transfer_id: UUID | None
    event_type: str
    details: JsonValue

class OrderItemsRow(BaseModel):
    id: UUID
    order_id: UUID
    sku: str
    name: str
    quantity: Decimal
    unit: str
    unit_price: Decimal | None
    amount: Decimal | None

class ShipmentItemsRow(BaseModel):
    sku: str
    name: str
    unit: str
    shipment_id: UUID
    order_id: UUID
    item_id: UUID
    planned: Decimal
    delivered: Decimal

class WarehouseJobItemsRow(BaseModel):
    sku: str
    name: str
    unit: str
    job_id: UUID
    order_id: UUID
    item_id: UUID
    planned: Decimal
    picked: Decimal

class HandoffsRow(BaseModel):
    id: UUID
    deal_id: UUID
    sender_id: UUID
    coordinator_id: UUID
    sent_at: datetime
    accepted_at: datetime | None

class WarehousesRow(BaseModel):
    id: UUID
    code: str
    name: str


class TaskAssignee(BaseModel):
    staff_id: UUID


class DeliveryMetric(BaseModel):
    source: str | None
    account_key: str | None
    external_id: str | None
    shipment_id: UUID
    number_1c: str | None
    rub_per_m2: Decimal | None
    net_profit_rub: Decimal | None


class OrderDetails(OrdersRow):
    delivery_metrics: list[DeliveryMetric]
    items: list[OrderItemsRow]


class ShipmentDetails(ShipmentsRow):
    items: list[ShipmentItemsRow]


class JobDetails(WarehouseJobsRow):
    items: list[WarehouseJobItemsRow]


class TaskStep(BaseModel):
    id: UUID
    position: int
    title: str
    done: bool


class TaskDetails(TasksRow):
    steps: list[TaskStep]
    assignees: list[TaskAssignee]


class StaffOption(BaseModel):
    id: UUID
    display_name: str
