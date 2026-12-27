import hashlib
import os
from dataclasses import dataclass
from uuid import UUID

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from scripts.local import ROOT

DEVICE_COOKIE = "__Host-almaly-crm"


def device_session(request: Request):
    """Only the company app accepts a device cookie, never a cookie on its own."""
    if not getattr(request.state, "unified_crm", False):
        return ""
    value = request.cookies.get(DEVICE_COOKIE, "")
    return value if value.startswith("device.") and value.count(".") == 2 else ""


def connect():
    dsn = os.environ.get("CRM_DATABASE_URL") or make_conninfo(host=str(ROOT/".local/socket"), user="crm_local", dbname="postgres")
    return psycopg.connect(dsn, row_factory=dict_row, options="-c search_path=crm,pg_catalog", connect_timeout=3)


@dataclass
class Session:
    db: psycopg.Connection
    id: UUID
    roles: set
    warehouses: list
    preview: bool = False

    def require(self, *roles):
        if not self.roles.intersection(roles):
            raise HTTPException(403, "role_forbidden")


def session(request: Request, token=Depends(HTTPBearer(auto_error=False))):
    if not token:
        raise HTTPException(401, "token_required")
    credential = token.credentials
    if credential.startswith("device."):
        # A stale tab must never act on the profile most recently selected in another tab.
        pair = device_session(request)
        if not pair or pair.rpartition(".")[0] != credential:
            raise HTTPException(401, "invalid_token")
        credential = pair
        request.state.device_session = True
    digest = hashlib.sha256(credential.encode()).hexdigest()
    preview = "X-CRM-Preview" in request.headers
    with connect() as db:
        if preview:
            # One snapshot covers both identities, warehouse membership and the requested rows.
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        user = db.execute("""SELECT s.id,s.must_change_password FROM staff s JOIN api_tokens t ON s.id=t.staff_id
            WHERE t.digest=%s AND t.expires_at>now() AND s.active""", (digest,)).fetchone()
        if not user:
            raise HTTPException(401, "invalid_token")
        if user["must_change_password"] and (preview or request.scope["route"].path not in (
            "/api/auth/change-password", "/api/auth/logout", "/api/auth/me"
        )):
            raise HTTPException(403,"password_change_required")
        uid = user["id"]
        roles = {r["role"] for r in db.execute("SELECT role FROM staff_roles WHERE staff_id=%s",(uid,))}
        warehouses = [r["warehouse_id"] for r in db.execute("SELECT warehouse_id FROM warehouse_staff WHERE staff_id=%s",(uid,))]
        actor = Session(db, uid, roles, warehouses)
        if preview:
            from api.cabinets import project
            yield project(request, actor)
        else:
            db.execute("SELECT set_config('crm.cashbook_token', %s, true)", (digest,))
            yield actor


LEADS = ("director","operations")
SALES = (*LEADS,"sales")
OFFICE = (*LEADS,"coordinator")
# Every predicate uses the resource alias r. Nested reads repeat the parent's scope.
def scope(table, s):
    if s.roles.intersection(LEADS):
        return "true"
    conditions = []
    if table in ("clients","deals") and "sales" in s.roles:
        conditions.append("r.manager_id=%(me)s")
    if table in ("clients","deals") and "coordinator" in s.roles:
        related = "d.client_id=r.id" if table=="clients" else "d.id=r.id"
        conditions.append(f"EXISTS(SELECT FROM deals d JOIN handoffs h ON h.deal_id=d.id WHERE {related} AND h.coordinator_id=%(me)s             AND h.id=(SELECT hh.id FROM handoffs hh WHERE hh.deal_id=d.id ORDER BY hh.sent_at DESC, hh.id DESC LIMIT 1))")
    if table=="orders":
        if "coordinator" in s.roles:
            conditions.append("r.coordinator_id=%(me)s")
        if "sales" in s.roles:
            conditions.append("EXISTS(SELECT FROM clients c WHERE c.id=r.client_id AND c.manager_id=%(me)s)")
    if table in ("warehouse_jobs","shipments","document_versions","payments"):
        order_scope = scope("orders",s)
        conditions.append(f"r.order_id IN (SELECT r.id FROM orders r WHERE {order_scope})")
    if table=="warehouse_jobs" and "warehouse" in s.roles:
        conditions.append("r.warehouse_id=ANY(%(warehouses)s::uuid[])")
    if table=="shipments" and "courier" in s.roles:
        conditions.append("r.courier_id=%(me)s")
    if table=="document_versions":
        if "warehouse" in s.roles:
            conditions.append("r.id IN (SELECT document_version_id FROM warehouse_jobs WHERE warehouse_id=ANY(%(warehouses)s::uuid[]))")
        if "courier" in s.roles:
            conditions.append("r.kind='packing' AND r.order_id IN (SELECT order_id FROM shipments WHERE courier_id=%(me)s)")
    if table=="transfers":
        if "coordinator" in s.roles:
            return "true"
        if "warehouse" in s.roles:
            conditions.append("(r.origin_id=ANY(%(warehouses)s::uuid[]) OR r.destination_id=ANY(%(warehouses)s::uuid[]))")
    if table=="tasks":
        conditions.append("(r.owner_id=%(me)s OR r.author_id=%(me)s OR EXISTS(SELECT FROM task_assignees a WHERE a.task_id=r.id AND a.staff_id=%(me)s))")
    if table=="activity":
        for parent,column in [('transfers','transfer_id'),('orders','order_id'),('tasks','task_id'),('clients','client_id'),('deals','deal_id')]:
            conditions.append(f"r.{column} IN (SELECT r.id FROM {parent} r WHERE {scope(parent,s)})")
    if table=="shipment_transfer_requests":
        conditions.append(f"r.shipment_id IN (SELECT r.id FROM shipments r WHERE {scope('shipments',s)})")
    return "("+" OR ".join(conditions or ["false"])+")"


def rows(s, table, where="true", *, lock=False, limit=100, offset=0, **params):
    sql = f"SELECT r.* FROM {table} r WHERE {scope(table,s)} AND ({where}) ORDER BY r.id LIMIT %(limit)s OFFSET %(offset)s"
    return s.db.execute(sql+(" FOR UPDATE" if lock else ""), dict(me=s.id, warehouses=s.warehouses, limit=limit, offset=offset, **params)).fetchall()


def get(s, table, key, lock=False):
    result=rows(s,table,"r.id=%(key)s",key=key,lock=lock)
    if not result:
        raise HTTPException(404,"resource_not_found")
    return result[0]


def insert(s, table, data):
    columns=", ".join(data)
    return s.db.execute(f"INSERT INTO {table} ({columns}) VALUES ({','.join(['%s']*len(data))}) RETURNING *",tuple(data.values())).fetchone()


def patch(s,table,key,data):
    if not data:
        raise HTTPException(422,"empty_update")
    assignments=", ".join(f"{k}=%s" for k in data)
    return s.db.execute(f"UPDATE {table} SET {assignments} WHERE id=%s RETURNING *", (*data.values(),key)).fetchone()


def event(s, column, key, action):
    insert(s,"activity",{column:key,"actor_id":s.id,"event_type":action})


def check_role(s,key,role):
    if not s.db.execute("SELECT 1 FROM staff_roles JOIN staff ON staff.id=staff_id WHERE staff.active AND staff_id=%s AND role=%s",(key,role)).fetchone():
        raise HTTPException(422,"invalid_assignee")
