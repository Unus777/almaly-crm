import csv
import io
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Response
from pydantic import BaseModel

from api.access import LEADS
from api.operations import User, router

Report = Literal[
    "managers",
    "customers",
    "funnel",
    "refusals",
    "inactive",
    "orders",
    "departments",
    "employees",
    "transfers",
    "active_clients",
    "order_statuses",
    "warehouse_times",
]
sales = """WITH sales AS (
 SELECT o.id,o.number,o.client_id,coalesce(d.manager_id,c.manager_id) manager_id,
 sum(round(x.delivered*i.unit_price,2)) revenue,count(*) FILTER(WHERE i.unit_price IS NULL) unpriced
 FROM shipments t JOIN shipment_items x ON x.shipment_id=t.id JOIN order_items i ON i.id=x.item_id
 JOIN orders o ON o.id=t.order_id LEFT JOIN clients c ON c.id=o.client_id LEFT JOIN deals d ON d.id=o.deal_id
 WHERE t.completed_at >= %(start)s AND t.completed_at < %(end)s AND x.delivered>0
 GROUP BY o.id,d.manager_id,c.manager_id),
 prior AS (
 SELECT o.client_id,count(DISTINCT o.id) orders_before,min(o.number) first_order FROM orders o JOIN shipments t ON t.order_id=o.id
 JOIN shipment_items x ON x.shipment_id=t.id
 WHERE t.completed_at < %(start)s AND x.delivered>0 AND o.client_id IS NOT NULL GROUP BY o.client_id
 ), classified AS (
 SELECT sales.*,prior.client_id IS NULL first_time,
 (prior.orders_before>1 OR prior.first_order<>sales.number) returning_client
 FROM sales LEFT JOIN prior USING(client_id)
 )
 """
sales_metrics = """count(*) orders,sum(revenue) revenue,sum(unpriced) unpriced,
 count(DISTINCT client_id) FILTER(WHERE first_time) new_clients,
 count(DISTINCT client_id) FILTER(WHERE returning_client) repeat_clients,
 CASE WHEN sum(unpriced)=0 THEN round(avg(revenue),2) END avg_check_rub"""
tasks = """ count(*) total,count(*) FILTER(WHERE t.state='done') done,
 count(*) FILTER(WHERE t.state='cancelled') cancelled,
 count(*) FILTER(WHERE t.state NOT IN ('done','cancelled') AND t.due_at<now()) overdue,
 count(*) FILTER(WHERE t.finished_at>t.due_at AND t.state='done') late
 FROM tasks t LEFT JOIN staff s ON t.owner_id=s.id WHERE t.created_at >= %(start)s AND t.created_at < %(end)s GROUP BY 1,2 ORDER BY 1"""
queries = {
    "managers": sales
    + f"""SELECT manager_id,display_name,{sales_metrics}
 FROM classified LEFT JOIN staff ON staff.id=manager_id GROUP BY 1,2 ORDER BY 1""",
    "customers": sales
    + f"""SELECT client_id,name,{sales_metrics}
 FROM classified LEFT JOIN clients ON clients.id=client_id GROUP BY 1,2 ORDER BY 1""",
    "funnel": """WITH cohort AS (
 SELECT id,stage FROM deals WHERE created_at >= %(start)s AND created_at < %(end)s AND NOT archived
 ), current_counts AS (
 SELECT stage,count(*) deals FROM cohort GROUP BY stage
 ), steps AS (
 SELECT a.code stage,a.position,b.code next_stage FROM sales_stages a
 LEFT JOIN sales_stages b ON b.position=a.position+1 AND b.code<>'lost'
 ), visits AS (
 SELECT h.deal_id,h.stage,h.previous_stage FROM deal_stage_history h JOIN cohort c ON c.id=h.deal_id
 ), reached AS (
 SELECT stage,count(DISTINCT deal_id) reached FROM visits GROUP BY stage
 ), transitions AS (
 SELECT previous_stage stage,stage next_stage,count(DISTINCT deal_id) advanced
 FROM visits GROUP BY previous_stage,stage
 )
 SELECT s.stage,coalesce(c.deals,0) deals,
 (SELECT round(100.0*count(*) FILTER(WHERE stage='won')/nullif(count(*),0),2) FROM cohort) conversion_pct,
 r.reached,s.next_stage,coalesce(t.advanced,0) advanced,
 CASE WHEN s.next_stage IS NOT NULL THEN round(100.0*coalesce(t.advanced,0)/r.reached,2) END step_conversion_pct
 FROM steps s JOIN reached r USING(stage) LEFT JOIN current_counts c USING(stage)
 LEFT JOIN transitions t USING(stage,next_stage) ORDER BY s.position""",
    "active_clients": """WITH events AS (
 SELECT coalesce(a.client_id,d.client_id,o.client_id,t.client_id) client_id,a.occurred_at dt FROM activity a
 LEFT JOIN deals d ON d.id=a.deal_id LEFT JOIN orders o ON o.id=a.order_id LEFT JOIN tasks t ON t.id=a.task_id
 UNION ALL SELECT id,first_contact::timestamptz FROM clients)
 SELECT c.id client_id,c.name,c.manager_id,max(e.dt) last_activity,count(*) interactions
 FROM clients c JOIN events e ON e.client_id=c.id
 WHERE NOT c.archived AND e.dt >= %(start)s AND e.dt < %(end)s GROUP BY c.id ORDER BY 4 DESC,1""",
    "order_statuses": """SELECT state,count(*) orders FROM orders
 WHERE created_at >= %(start)s AND created_at < %(end)s GROUP BY state ORDER BY state""",
    "warehouse_times": """WITH timing AS (
 SELECT j.warehouse_id,j.id,
 min(l.created_at) FILTER(WHERE action='picking') picking,
 min(l.created_at) FILTER(WHERE action='packed') packed,
 min(l.created_at) FILTER(WHERE action='shipped') shipped
 FROM warehouse_jobs j JOIN work_log l ON l.job_id=j.id GROUP BY j.id)
 SELECT w.code warehouse_code,w.name warehouse_name,count(t.id) shipped_jobs,
 round(avg(extract(epoch FROM packed-picking)/60) FILTER(WHERE packed>=picking),2) avg_assembly_minutes,
 round(avg(extract(epoch FROM shipped-packed)/60) FILTER(WHERE shipped>=packed),2) avg_dispatch_minutes
 FROM warehouses w LEFT JOIN timing t ON t.warehouse_id=w.id AND shipped >= %(start)s AND shipped < %(end)s
 GROUP BY 1,2 ORDER BY 1""",
    "refusals": """SELECT refusal_reason,count(*) deals FROM deals WHERE created_at >= %(start)s AND created_at < %(end)s AND stage='lost' AND NOT archived GROUP BY 1 ORDER BY 1""",
    "inactive": """WITH events AS (
 SELECT coalesce(a.client_id,d.client_id,o.client_id,t.client_id) client_id,a.occurred_at dt FROM activity a
 LEFT JOIN deals d ON d.id=a.deal_id LEFT JOIN orders o ON o.id=a.order_id LEFT JOIN tasks t ON t.id=a.task_id
 UNION ALL SELECT id,first_contact::timestamptz FROM clients)
 SELECT c.id,c.name,max(e.dt) last_activity FROM clients c JOIN events e ON e.client_id=c.id
 WHERE NOT c.archived AND e.dt<%(end)s GROUP BY c.id HAVING max(e.dt)<%(end)s-interval '30 days' ORDER BY 3""",
    "orders": """SELECT o.id,o.number,o.created_at,min(t.scheduled_on) scheduled_on,
 max(t.completed_at) FILTER(WHERE t.state IN ('delivered','partial')) last_receipt,count(*) FILTER(WHERE t.completed_at::date>t.scheduled_on) late_trips,
 EXISTS(SELECT FROM order_items i WHERE i.order_id=o.id) AND NOT EXISTS(SELECT FROM order_items i WHERE i.order_id=o.id AND i.quantity>coalesce((SELECT sum(x.delivered) FROM shipment_items x WHERE x.item_id=i.id),0)) fulfilled
 FROM orders o LEFT JOIN shipments t ON t.order_id=o.id AND t.state<>'cancelled'
 WHERE o.created_at >= %(start)s AND o.created_at < %(end)s GROUP BY o.id ORDER BY o.number""",
    "departments": "SELECT t.department,count(DISTINCT t.owner_id) owners,"
    + tasks.replace("GROUP BY 1,2", "GROUP BY 1"),
    "employees": "SELECT t.owner_id,s.display_name," + tasks,
    "transfers": """SELECT id,document_ref,origin_id,destination_id,scheduled_on,sent_at FROM transfers
 WHERE scheduled_on >= %(start)s::date AND scheduled_on < %(end)s::date AND received_at IS NULL ORDER BY scheduled_on,id""",
}


def report(s, kind, start, end):
    s.require(*LEADS)
    if start > end or end == date.max:
        raise HTTPException(422, "invalid_period")
    s.db.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
    return s.db.execute(
        queries[kind], {"start": start, "end": date.fromordinal(end.toordinal() + 1)}
    )


class SalesTotals(BaseModel):
    new_clients: int
    repeat_clients: int
    avg_check_rub: Decimal | None
    orders: int
    revenue: Decimal | None
    unpriced: int


class ByManager(SalesTotals):
    manager_id: UUID | None
    display_name: str | None


class ByCustomer(SalesTotals):
    client_id: UUID | None
    name: str | None


class Funnel(BaseModel):
    stage: str
    deals: int
    conversion_pct: Decimal
    reached: int
    next_stage: str | None
    advanced: int
    step_conversion_pct: Decimal | None


class ActiveClient(BaseModel):
    client_id: UUID
    name: str
    manager_id: UUID
    last_activity: datetime
    interactions: int


class OrderStatus(BaseModel):
    state: str
    orders: int


class WarehouseTime(BaseModel):
    warehouse_code: str
    warehouse_name: str
    shipped_jobs: int
    avg_assembly_minutes: Decimal | None
    avg_dispatch_minutes: Decimal | None


class Refusal(BaseModel):
    refusal_reason: str | None
    deals: int


class Inactive(BaseModel):
    id: UUID
    name: str
    last_activity: datetime


class OrderTiming(BaseModel):
    id: UUID
    number: int
    created_at: datetime
    scheduled_on: date | None
    last_receipt: datetime | None
    late_trips: int
    fulfilled: bool


class TaskTotals(BaseModel):
    total: int
    done: int
    cancelled: int
    overdue: int
    late: int


class ByDepartment(TaskTotals):
    department: str | None
    owners: int


class ByEmployee(TaskTotals):
    owner_id: UUID
    display_name: str


class OpenTransfer(BaseModel):
    id: UUID
    document_ref: str | None
    origin_id: UUID
    destination_id: UUID
    scheduled_on: date
    sent_at: datetime | None


ReportRow = (
    ByManager
    | ByCustomer
    | Funnel
    | Refusal
    | Inactive
    | OrderTiming
    | ByDepartment
    | ByEmployee
    | OpenTransfer
    | ActiveClient
    | OrderStatus
    | WarehouseTime
)


@router.get("/reports/{kind}", response_model=list[ReportRow])
def summary(kind: Report, start: date, end: date, s: User) -> list[dict]:
    return report(s, kind, start, end).fetchall()


def cell(v):
    if isinstance(v, str) and v.lstrip().startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ):
        return "'" + v
    return v


@router.get(
    "/reports/{kind}/csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
def export(kind: Report, start: date, end: date, s: User):
    result = report(s, kind, start, end)
    target = io.StringIO()
    writer = csv.writer(target, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow([x.name for x in result.description])
    for row in result:
        writer.writerow([cell(v) for v in row.values()])
    return Response(
        target.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{kind}.csv"',
            "Cache-Control": "no-store",
        },
    )
