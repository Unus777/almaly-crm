from uuid import UUID
from typing import Annotated

import psycopg
from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from api.cashbooks import router as cashbook_router
from api.auth import router as auth_router
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from psycopg.types.json import Jsonb

from api import commercial, notes, order_totals
from api import assignments, operations, reports as reports, bridge, push, models as m, responses as out
from api.access import (LEADS, SALES, OFFICE, Session, session, connect, scope, rows, get,
                        insert, patch, event, check_role)
from scripts.local import MIGRATIONS, ROOT
import hashlib

app = FastAPI(title="Алмали Керамик CRM",version="1.0",docs_url=None,redoc_url=None,lifespan=assignments.lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?",
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(cashbook_router)
app.include_router(auth_router)
app.include_router(bridge.router)
app.include_router(push.router)
app.include_router(commercial.router)
app.include_router(operations.router)
app.include_router(notes.router)
User = Annotated[Session,Depends(session,scope="function")]


@app.exception_handler(psycopg.IntegrityError)
def invalid_record(request, exc):
    if exc.diag.constraint_name == "warehouse_dispatch_required":
        return JSONResponse({"detail":"warehouse_dispatch_required"},409)
    if exc.diag.constraint_name == "cashbook_closed":
        return JSONResponse({"detail": "month_closed"}, 409)
    conflict = exc.sqlstate in ("23505","23503")
    return JSONResponse({"detail":"conflict" if conflict else "invalid_record"},409 if conflict else 422)


@app.exception_handler(psycopg.DataError)
def invalid_value(request,exc):
    return JSONResponse({"detail":"invalid_value"},422)


@app.exception_handler(psycopg.OperationalError)
def unavailable(request,exc):
    return JSONResponse({"detail":"database_unavailable"},503)


@app.get("/health/live",response_model=dict[str,str])
def live():
    return {"status":"alive"}


@app.get("/health/ready",response_model=dict[str,str])
def ready():
    with connect() as db:
        actual = {r["name"]:r["digest"] for r in db.execute("SELECT name,digest FROM public.schema_migrations")}
    if actual != {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in MIGRATIONS.glob("[0-9]*.sql")}:
        raise HTTPException(503,"migration_required")
    return {"status":"ready"}


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    if request.url.path.startswith(("/api/auth/", "/api/admin/", "/api/bridge/", "/api/push/")):
        return JSONResponse({"detail":"invalid_fields"},422)
    return await request_validation_exception_handler(request,exc)


def details(s,table,row):
    children={"orders":("order_items","order_id"),"shipments":("shipment_items","shipment_id"),
              "warehouse_jobs":("warehouse_job_items","job_id"),"tasks":("task_assignees","task_id")}
    if table in ("warehouse_jobs","shipments"):
        child,link=children[table]
        query=f"""SELECT x.*, i.sku, i.name, i.unit FROM {child} x
                  JOIN order_items i ON i.id=x.item_id WHERE x.{link}=%s ORDER BY x.item_id"""
        row["items"]=s.db.execute(query,(row["id"],)).fetchall()
    elif table=="tasks":
        row["steps"]=s.db.execute("SELECT id,title,done,position FROM task_steps WHERE task_id=%s ORDER BY position",(row["id"],)).fetchall()
        row["assignees"]=s.db.execute("SELECT staff_id FROM task_assignees WHERE task_id=%s ORDER BY staff_id",(row["id"],)).fetchall()
    elif table=="orders":
        order_totals.enrich_orders(s,[row])
        row["delivery_metrics"]=s.db.execute("""SELECT s.id shipment_id,s.number_1c,s.rub_per_m2,s.net_profit_rub,
            l.source,l.account_key,l.external_id FROM shipments s LEFT JOIN LATERAL (
                SELECT source,account_key,external_id FROM shipment_links WHERE shipment_id=s.id
                AND source<>'maxbot' ORDER BY source,account_key,external_id LIMIT 1
            ) l ON true WHERE s.order_id=%s ORDER BY s.id""",(row["id"],)).fetchall()
        row["items"]=s.db.execute("SELECT * FROM order_items WHERE order_id=%s ORDER BY id",(row["id"],)).fetchall()
    return row


def register_reads(path,table,filters):
    def listing(request:Request,s:User,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0)):
        clauses=[]
        params={}
        for k,v in request.query_params.items():
            if k in ("limit","offset"):
                continue
            if k=="overdue" and table=="tasks" and v in ("true","false"):
                clauses.append("(coalesce(r.due_at<now(),false) AND r.state NOT IN ('done','cancelled'))=%(overdue)s")
                params[k]=v=="true"
            elif table=="warehouse_jobs" and k=="warehouse_code":
                clauses.append("r.warehouse_id IN (SELECT id FROM warehouses WHERE code=%(warehouse_code)s)")
                params[k]=v
            elif k in filters:
                if k.endswith("_id"):
                    try:
                        v=UUID(v)
                    except ValueError:
                        raise HTTPException(422,"invalid_filter")
                clauses.append(f"r.{k}=%({k})s")
                params[k]=v
            else:
                raise HTTPException(422,"invalid_filter")
        if table in ("clients","deals"):
            clauses.append("NOT r.archived")
        page=rows(s,table," AND ".join(clauses) or "true",limit=limit,offset=offset,**params)
        return order_totals.enrich_orders(s,page) if table=="orders" else page

    def by_id(key:UUID,s:User):
        row=get(s,table,key)
        if row.get("archived"):
            raise HTTPException(404,"resource_not_found")
        return details(s,table,row)

    model=getattr(out, "".join(word.title() for word in table.split("_"))+"Row")
    detail_model={"orders":out.OrderDetails,"shipments":out.ShipmentDetails,
                  "warehouse_jobs":out.JobDetails,"tasks":out.TaskDetails}.get(table,model)
    query=[{"name":f,"in":"query","required":False,"schema":{"type":"string"}} for f in filters]
    if table=="tasks":
        query.append({"name":"overdue","in":"query","schema":{"type":"boolean"}})
    app.add_api_route("/api/"+path,listing,response_model=list[model],openapi_extra={"parameters":query},methods=["GET"],name="list_"+table)
    if table!="activity":
        app.add_api_route("/api/"+path+"/{key}",by_id,response_model=detail_model,methods=["GET"],name="get_"+table)


RESOURCES = {
 "clients":("clients",["manager_id","inn","phone_normalized"]),
 "deals":("deals",["client_id","stage","manager_id"]),
 "orders":("orders",["client_id","channel","coordinator_id","state"]),
 "documents":("document_versions",["order_id","kind","document_key"]),
 "warehouse-jobs":("warehouse_jobs",["warehouse_id","warehouse_code","order_id","state"]),
 "shipments":("shipments",["order_id","courier_id","state"]),
 "transfer-requests":("shipment_transfer_requests",["shipment_id","state"]),
 "payments":("payments",["order_id"]),
 "tasks":("tasks",["department","client_id","owner_id","parent_id","order_id","state"]),
 "activity":("activity",["transfer_id","order_id","client_id","deal_id","task_id","event_type"])}
for path,(table,filters) in RESOURCES.items():
    register_reads(path,table,filters)


def active(s,table,key):
    row=get(s,table,key,True)
    if row.get("archived"):
        raise HTTPException(404,"resource_not_found")
    return row


def sales_record(s,table,key):
    s.require(*SALES)
    row=active(s,table,key)
    if not s.roles.intersection(LEADS) and row["manager_id"]!=s.id:
        raise HTTPException(403,"owner_required")
    return row


@app.post("/api/clients",status_code=201,response_model=out.ClientsRow)
def create_client(body:m.Client,s:User):
    s.require(*SALES)
    manager=body.manager_id or s.id
    if manager!=s.id:
        s.require(*LEADS)
    check_role(s,manager,"sales")
    row=insert(s,"clients",dict(commercial.client_fields(body),manager_id=manager))
    event(s,"client_id",row["id"],"client.created")
    return row


@app.patch("/api/clients/{key}",response_model=out.ClientsRow)
def edit_client(key:UUID,body:m.ClientEdit,s:User):
    current=sales_record(s,"clients",key)
    row=patch(s,"clients",key,commercial.client_fields(body,current))
    event(s,"client_id",key,"client.updated")
    return row


@app.post("/api/deals",status_code=201,response_model=out.DealsRow)
def create_deal(body:m.Deal,s:User):
    client=sales_record(s,"clients",body.client_id)
    row=insert(s,"deals",dict(body.model_dump(exclude_none=True),manager_id=client["manager_id"]))
    event(s,"deal_id",row["id"],"deal.created")
    return row


@app.patch("/api/deals/{key}",response_model=out.DealsRow)
def edit_deal(key:UUID,body:m.DealEdit,s:User):
    sales_record(s,"deals",key)
    row=patch(s,"deals",key,body.model_dump(exclude_unset=True))
    event(s,"deal_id",key,"deal.updated")
    return row


def archive(s,table,key,column):
    sales_record(s,table,key)
    patch(s,table,key,{"archived":True})
    event(s,column,key,"archived")


@app.delete("/api/clients/{key}",status_code=204)
def archive_client(key:UUID,s:User):
    archive(s,"clients",key,"client_id")


@app.delete("/api/deals/{key}",status_code=204)
def archive_deal(key:UUID,s:User):
    archive(s,"deals",key,"deal_id")


@app.post("/api/deals/{key}/handoff",status_code=201,response_model=out.HandoffsRow)
def handoff(key:UUID,body:m.Handoff,s:User):
    sales_record(s,"deals",key)
    check_role(s,body.coordinator_id,"coordinator")
    row=insert(s,"handoffs",dict(deal_id=key,sender_id=s.id,coordinator_id=body.coordinator_id))
    patch(s,"deals",key,{"stage":"handoff"})
    event(s,"deal_id",key,"handoff.sent")
    push.notify(s.db,"handoff.sent","Вам передана сделка","dash",key,recipient=body.coordinator_id)
    return row


@app.post("/api/deals/{key}/accept",response_model=out.HandoffsRow)
def accept(key:UUID,s:User):
    s.require("coordinator")
    active(s,"deals",key)
    row=s.db.execute("UPDATE handoffs SET accepted_at=now() WHERE deal_id=%s AND coordinator_id=%s AND accepted_at IS NULL RETURNING *",(key,s.id)).fetchone()
    if not row:
        raise HTTPException(409,"no_pending_handoff")
    event(s,"deal_id",key,"handoff.accepted")
    return row


@app.post("/api/orders",status_code=201,response_model=out.OrderDetails)
def create_order(body:m.Order,s:User):
    s.require(*OFFICE)
    if body.coordinator_id!=s.id:
        s.require(*LEADS)
    check_role(s,body.coordinator_id,"coordinator")
    if body.client_id:
        active(s,"clients",body.client_id)
    if body.deal_id:
        active(s,"deals",body.deal_id)
    order=insert(s,"orders",body.model_dump(exclude={"items"}))
    for line in body.items:
        insert(s,"order_items",dict(line.model_dump(),order_id=order["id"]))
    event(s,"order_id",order["id"],"order.created")
    if body.channel.casefold() in bridge.DEALER_CHANNELS:
        bridge.enqueue(s.db,order["id"],"dealer.created",channel=body.channel,number=order["number"])
    return details(s,"orders",order)


def manage_order(s,key):
    s.require(*OFFICE)
    row=get(s,"orders",key,True)
    if not s.roles.intersection(LEADS) and row["coordinator_id"]!=s.id:
        raise HTTPException(403,"coordinator_required")


@app.post("/api/orders/{key}/documents",status_code=201,response_model=out.DocumentVersionsRow)
def add_document(key:UUID,body:m.Document,s:User):
    manage_order(s,key)
    version=s.db.execute("SELECT coalesce(max(version),0)+1 v FROM document_versions WHERE order_id=%s AND document_key=%s",(key,body.document_key)).fetchone()["v"]
    data=body.model_dump(exclude_none=True)
    if "parsed_lines" in data:
        data["parsed_lines"]=Jsonb(data["parsed_lines"])
    row=insert(s,"document_versions",dict(data,order_id=key,version=version))
    bridge.project_packing(s.db,row)
    event(s,"order_id",key,"document.added")
    return row


@app.post("/api/orders/{key}/payments",status_code=201,response_model=out.PaymentsRow)
def pay(key:UUID,body:m.Payment,s:User):
    manage_order(s,key)
    row=insert(s,"payments",dict(body.model_dump(),order_id=key))
    order_totals.refresh_payment(s,key)
    return row


@app.post("/api/orders/{key}/warehouse-jobs",status_code=201,response_model=out.JobDetails)
def create_job(key:UUID,body:m.Job,s:User):
    manage_order(s,key)
    from api import courier_pool
    courier_pool.prevent_duplicate(s.db,key)
    document=get(s,"document_versions",body.document_version_id)
    if document["order_id"]!=key or document["kind"]!="packing":
        raise HTTPException(422,"packing_document_required")
    recipients=operations.workers(s,body.warehouse_id)
    if body.assignee_id and body.assignee_id not in recipients:
        raise HTTPException(422,"invalid_assignee")
    row=insert(s,"warehouse_jobs",dict(body.model_dump(exclude={"items"}),order_id=key))
    for line in body.items:
        insert(s,"warehouse_job_items",dict(line.model_dump(),job_id=row["id"],order_id=key))
    operations.log(s,"job_id",row["id"],"new")
    event(s,"order_id",key,"warehouse.created")
    for uid in recipients:
        push.notify(s.db,"warehouse.created","Новое задание на сборку","warehouse",row["id"],recipient=uid)
    return details(s,"warehouse_jobs",row)


@app.patch("/api/warehouse-jobs/{key}",response_model=out.WarehouseJobsRow)
def update_job(key:UUID,body:m.JobState,s:User):
    s.require(*OFFICE,"warehouse")
    from api import courier_pool
    if courier_pool.enabled():
        s.db.execute("SELECT pg_advisory_xact_lock(27012102)")
    job=get(s,"warehouse_jobs",key,True)
    is_wh="warehouse" in s.roles and job["warehouse_id"] in s.warehouses
    if not is_wh:
        if body.state=="cancelled" and s.roles.intersection(OFFICE):
            manage_order(s,job["order_id"])
        else:
            raise HTTPException(403,"warehouse_required")
    next_states={
        "new":{"accepted","issue","cancelled"},
        "accepted":{"picking","packed","issue","cancelled"},
        "picking":{"packed","issue","cancelled"},
        "packed":{"shipped","issue","cancelled"},
        "issue":{"accepted","picking","packed","cancelled"},
        "shipped":{"returned"},
        "cancelled":set(),
        "returned":set(),
    }
    if body.state not in next_states.get(job["state"],set()):
        raise HTTPException(409,"invalid_transition")
    if body.state in ("packed","shipped"):
        from api.warehouse_upload import require_verified_packs
        require_verified_packs(s.db, key)
    if courier_pool.enabled() and body.state=="shipped" and s.db.execute(
        """SELECT 1 FROM marketplace_warehouse027 m WHERE m.job_id=%s AND m.pooled
           AND NOT EXISTS (SELECT FROM courier_state026 c JOIN staff s ON s.id=c.owner_id AND s.active
                           WHERE c.board_key=m.board_key AND c.owner_id=m.pool_owner AND c.stage<>'delivered')""",
        (key,)).fetchone():
        raise HTTPException(409,"courier_required")
    if body.state=="packed":
        s.db.execute("UPDATE warehouse_job_items SET picked=planned WHERE job_id=%s",(key,))
    event(s,"order_id",job["order_id"],"warehouse."+body.state)
    operations.log(s,"job_id",key,body.state,body.comment)
    if body.state in ("shipped","issue","cancelled","returned"):
        coordinator=s.db.execute("SELECT coordinator_id FROM orders WHERE id=%s",(job["order_id"],)).fetchone()["coordinator_id"]
        if coordinator:
            messages={
                "shipped":"Склад отгрузил заказ",
                "issue":"Проблема на складе",
                "cancelled":"Заказ на складе отменён",
                "returned":"Оформлен возврат на склад",
            }
            push.notify(s.db,"warehouse."+body.state,messages[body.state],"warehouse",key,recipient=coordinator)
    updated=patch(s,"warehouse_jobs",key,{"state":body.state})
    if courier_pool.enabled() and job["state"]=="packed":
        linked=s.db.execute("UPDATE marketplace_warehouse027 SET ready_owner=NULL WHERE job_id=%s RETURNING board_key",(key,)).fetchone()
        if linked:
            courier_pool.withdraw_ready(s.db,linked["board_key"])
    if body.state in ("packed","shipped","cancelled","returned"):
        courier_messages={
            "packed":"Заказ собран на складе и готовится к отгрузке",
            "shipped":"Заказ отгружен со склада — можно выезжать",
            "cancelled":"Заказ отменён на складе",
            "returned":"Оформлен возврат заказа на склад",
        }
        notified_couriers=set()
        for sh in s.db.execute(
            "SELECT id,courier_id FROM shipments WHERE order_id=%s AND courier_id IS NOT NULL AND state IN ('planned','in_transit')",
            (job["order_id"],),
        ):
            notified_couriers.add(sh["courier_id"])
            push.notify(s.db,"warehouse."+body.state,courier_messages[body.state],"courier",sh["id"],recipient=sh["courier_id"],queue_devices=True)
        if s.db.execute("SELECT to_regclass('crm.courier_state026') IS NOT NULL AND to_regclass('crm.marketplace_warehouse027') IS NOT NULL AS r").fetchone()["r"]:
            for ext in s.db.execute(
                """SELECT c.board_key,c.owner_id FROM crm.marketplace_warehouse027 m
                   JOIN crm.courier_state026 c ON c.board_key=m.board_key
                   WHERE m.job_id=%s AND c.stage<>'delivered'""",
                (key,),
            ):
                if ext["owner_id"] not in notified_couriers:
                    notified_couriers.add(ext["owner_id"])
                    if courier_pool.enabled() and body.state=="packed":
                        courier_pool.ready(s.db,ext["board_key"],ext["owner_id"])
                        continue
                    push.notify(s.db,"warehouse."+body.state,courier_messages[body.state],"routes",UUID(ext["board_key"]),recipient=ext["owner_id"],queue_devices=True)
    return updated


@app.post("/api/orders/{key}/shipments",status_code=201,response_model=out.ShipmentDetails)
def create_shipment(key:UUID,body:m.Shipment,s:User):
    manage_order(s,key)
    from api import courier_pool
    courier_pool.prevent_duplicate(s.db,key)
    if body.courier_id:
        check_role(s,body.courier_id,"courier")
    row=insert(s,"shipments",dict(body.model_dump(exclude={"items"}),order_id=key,courier_locked=bool(body.courier_id)))
    for line in body.items:
        available=s.db.execute("""SELECT i.quantity-coalesce((SELECT sum(CASE WHEN t.state IN ('partial','failed')
            THEN x.delivered ELSE x.planned END) FROM shipment_items x JOIN shipments t ON t.id=x.shipment_id
            WHERE x.item_id=i.id AND t.state<>'cancelled'),0) remaining FROM order_items i WHERE i.order_id=%s AND i.id=%s""",
            (key,line.item_id)).fetchone()
        if not available or available["remaining"]<line.planned:
            raise HTTPException(409,"quantity_unavailable")
        insert(s,"shipment_items",dict(line.model_dump(),shipment_id=row["id"],order_id=key))
    event(s,"order_id",key,"shipment.created")
    bridge.enqueue(s.db,key,"shipment.created",shipment=row)
    return details(s,"shipments",row)


@app.patch("/api/shipments/{key}",response_model=out.ShipmentsRow)
def edit_shipment(key:UUID,body:m.ShipmentEdit,s:User):
    s.require(*OFFICE)
    current=get(s,"shipments",key,True)
    manage_order(s,current["order_id"])
    if current["state"] not in ("planned","in_transit"):
        raise HTTPException(409,"shipment_closed")
    changes=body.model_dump(exclude_unset=True)
    if "address" in changes and changes["address"]!=current["address"]:
        changes.update(lat=None,lng=None)
    row=patch(s,"shipments",key,changes)
    event(s,"order_id",row["order_id"],"shipment.updated")
    bridge.enqueue(s.db,row["order_id"],"shipment.updated",shipment=row)
    return row


def planned(row):
    if row["state"]!="planned":
        raise HTTPException(409,"shipment_not_planned")


def dispatch(s,row):
    if s.roles.intersection(LEADS):
        return
    order=get(s,"orders",row["order_id"])
    if "coordinator" in s.roles and order["coordinator_id"]==s.id:
        return
    if "sales" in s.roles and order["client_id"] and get(s,"clients",order["client_id"])["manager_id"]==s.id:
        return
    raise HTTPException(403,"dispatcher_required")


@app.put("/api/shipments/{key}/courier",response_model=out.ShipmentsRow)
def assign(key:UUID,body:m.Assignment,s:User):
    s.require(*OFFICE,"sales")
    row=get(s,"shipments",key,True)
    dispatch(s,row)
    planned(row)
    if row["courier_locked"] and body.mode=="automatic":
        raise HTTPException(409,"courier_locked")
    check_role(s,body.courier_id,"courier")
    if row["courier_id"]!=body.courier_id:
        s.db.execute("UPDATE shipment_transfer_requests SET state='rejected',decided_by=%s WHERE shipment_id=%s AND state='pending'",(s.id,key))
    event(s,"order_id",row["order_id"],"shipment.assigned")
    updated=patch(s,"shipments",key,dict(courier_id=body.courier_id,courier_locked=body.mode=="manual"))
    if body.mode=="manual" and (not row["courier_locked"] or row["courier_id"]!=body.courier_id):
        bridge.enqueue(s.db,row["order_id"],"shipment.assigned",shipment=updated)
    return updated


@app.post("/api/shipments/{key}/transfer-requests",status_code=201,response_model=out.ShipmentTransferRequestsRow)
def request_transfer(key:UUID,body:m.Transfer,s:User):
    s.require("courier")
    row=get(s,"shipments",key,True)
    planned(row)
    if row["courier_id"]!=s.id:
        raise HTTPException(403,"assigned_courier_required")
    check_role(s,body.target_id,"courier")
    event(s,"order_id",row["order_id"],"transfer.requested")
    transfer=insert(s,"shipment_transfer_requests",dict(body.model_dump(),shipment_id=key,requester_id=s.id))
    coordinator=s.db.execute("""SELECT o.coordinator_id FROM orders o JOIN staff_roles r
        ON r.staff_id=o.coordinator_id AND r.role='coordinator' WHERE o.id=%s""",(row["order_id"],)).fetchone()
    push.notify(s.db,"transfer.requested","Курьер просит передать рейс","delivery",key,
                roles=LEADS,recipient=coordinator["coordinator_id"] if coordinator else None)
    return transfer


@app.post("/api/transfer-requests/{key}/decision",response_model=out.ShipmentTransferRequestsRow)
def decide(key:UUID,body:m.Decision,s:User):
    s.require(*OFFICE,"sales")
    request=get(s,"shipment_transfer_requests",key)
    row=get(s,"shipments",request["shipment_id"],True)
    dispatch(s,row)
    request=get(s,"shipment_transfer_requests",key,True)
    if request["state"]!="pending":
        raise HTTPException(409,"already_decided")
    if body.state=="approved":
        planned(row)
        if row["courier_id"]!=request["requester_id"]:
            raise HTTPException(409,"courier_changed")
        check_role(s,request["target_id"],"courier")
        updated=patch(s,"shipments",row["id"],dict(courier_id=request["target_id"],courier_locked=True))
        bridge.enqueue(s.db,row["order_id"],"transfer.approved",shipment=updated,request_id=key)
        push.notify(s.db,"transfer.approved","Вам передан рейс","delivery",row["id"],recipient=request["target_id"])
    event(s,"order_id",row["order_id"],"transfer."+body.state)
    return patch(s,"shipment_transfer_requests",key,dict(state=body.state,decided_by=s.id))


@app.post("/api/shipments/{key}/receipt",response_model=out.ShipmentsRow)
def receipt(key:UUID,body:m.Receipt,s:User):
    s.require(*OFFICE,"courier")
    row=get(s,"shipments",key,True)
    if not ("courier" in s.roles and row["courier_id"]==s.id):
        manage_order(s,row["order_id"])
    if row["state"] not in ("planned","in_transit"):
        raise HTTPException(409,"shipment_closed")
    items={r["item_id"]:r["planned"] for r in details(s,"shipments",row)["items"]}
    if items.keys()!=body.delivered.keys() or any(q>items[i] for i,q in body.delivered.items()):
        raise HTTPException(422,"invalid_receipt")
    for item_id,quantity in body.delivered.items():
        s.db.execute("UPDATE shipment_items SET delivered=%s WHERE shipment_id=%s AND item_id=%s",(quantity,key,item_id))
    state="delivered" if items==body.delivered else "partial" if any(body.delivered.values()) else "failed"
    event(s,"order_id",row["order_id"],"shipment."+state)
    updated=patch(s,"shipments",key,dict(state=state))
    bridge.enqueue(s.db,row["order_id"],"shipment.status_changed",shipment=updated)
    if state=="delivered":
        from api import courier026

        # A failed optional notice must not abort the receipt and bridge outbox.
        try:
            with s.db.transaction():
                ord_row=s.db.execute(
                    """SELECT o.number,o.channel,COALESCE(sh.address,'') AS address,
                       COALESCE((SELECT dv.number_1c FROM document_versions dv WHERE dv.order_id=o.id AND dv.number_1c IS NOT NULL ORDER BY dv.created_at DESC LIMIT 1),'') AS cb,
                       COALESCE((SELECT st.display_name FROM staff st WHERE st.id=COALESCE(sh.courier_id,%s)),'') AS courier_name
                       FROM orders o JOIN shipments sh ON sh.order_id=o.id WHERE sh.id=%s""",
                    (s.id,key),
                ).fetchone()
                if ord_row:
                    courier026.notify_yunus_delivered(
                        s.db,
                        courier_name=ord_row["courier_name"] or "Курьер",
                        cb_or_number=ord_row["cb"] or f"№ {ord_row['number']}",
                        address=ord_row["address"],
                        channel=ord_row["channel"],
                        entity_id=row["order_id"],
                        link_tab="delivery",
                    )
        except psycopg.Error:
            courier026.logger.warning("Delivery notification lookup failed")
    return updated


@app.post("/api/tasks",status_code=201,response_model=out.TaskDetails)
def create_task(body:m.Task,s:User):
    return details(s,"tasks",assignments.assign(s,body))


@app.patch("/api/tasks/{key}",response_model=out.TasksRow)
def update_task(key:UUID,body:m.TaskState,s:User):
    return assignments.edit(s,key,body)


@app.post("/api/shipments/{key}/depart",response_model=out.ShipmentsRow)
def depart(key:UUID,s:User):
    s.require(*OFFICE,"courier")
    row=get(s,"shipments",key,True)
    if not ("courier" in s.roles and row["courier_id"]==s.id):
        manage_order(s,row["order_id"])
    planned(row)
    event(s,"order_id",row["order_id"],"shipment.departed")
    updated=patch(s,"shipments",key,{"state":"in_transit"})
    bridge.enqueue(s.db,row["order_id"],"shipment.status_changed",shipment=updated)
    return updated


@app.get("/api/warehouses",response_model=list[out.WarehousesRow])
def warehouses(s:User):
    if s.roles.intersection((*OFFICE,"sales")):
        return s.db.execute("SELECT * FROM warehouses ORDER BY code").fetchall()
    return s.db.execute("SELECT * FROM warehouses WHERE id=ANY(%s::uuid[]) ORDER BY code",(s.warehouses,)).fetchall()


@app.get("/api/staff",response_model=list[out.StaffOption])
def staff_options(s:User,role:str,warehouse_code:str|None=None):
    s.require(*LEADS,"coordinator","sales","courier")
    allowed={"director","director_assistant","operations","sales","coordinator","warehouse","courier"}
    if not s.roles.intersection(LEADS):
        allowed={"coordinator","courier","warehouse"} if s.roles.intersection(("sales","coordinator")) else {"courier"}
    if role not in allowed:
        raise HTTPException(403,"role_forbidden")
    assistant = role == "director_assistant"
    return s.db.execute("""SELECT s.id,s.display_name FROM staff s JOIN staff_roles r ON s.id=r.staff_id
                           WHERE s.active AND r.role=%s AND (NOT %s OR r.director_assistant)
                           AND (%s::text IS NULL OR EXISTS(
                             SELECT FROM warehouse_staff w JOIN warehouses h ON h.id=w.warehouse_id
                             WHERE w.staff_id=s.id AND h.code=%s))
                           ORDER BY s.display_name,s.id""",
                        ("director" if assistant else role,assistant,warehouse_code,warehouse_code)).fetchall()


# Keep API and health routes ahead of the root mount. Web is maintained separately.
if (ROOT / "web").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
