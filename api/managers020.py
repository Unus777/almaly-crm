"""Read-only management views. Ownership is determined by CRM keys, never by names."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from api.access import LEADS
from api.rest import User

router = APIRouter(prefix="/api/company/managers", tags=["managers"])

# This list is intentionally narrow. Other staff (e.g. showroom cashiers) also
# have the sales role. A disabled account must retain its historical attribution.
_MANAGERS = """
    SELECT s.id, s.display_name AS name, s.identity_subject AS code, s.active
    FROM staff s JOIN staff_roles sr ON sr.staff_id=s.id AND sr.role='sales'
    WHERE s.identity_subject IN ('sales2','sales')
"""
# The manager on the originating deal takes precedence over current client
# ownership. Orders with neither link are not attributed to either salesperson.
_ORDERS = """
    SELECT o.id, o.number, o.client_id, c.name AS client, o.channel, o.state,
           o.created_at, o.payment_state, coalesce(d.manager_id,c.manager_id) AS manager_id
    FROM orders o
    JOIN clients c ON c.id=o.client_id
    LEFT JOIN deals d ON d.id=o.deal_id AND d.client_id=c.id
"""


@router.get("")
def managers(s: User):
    s.require(*LEADS)
    return s.db.execute(f"""
        WITH managers AS ({_MANAGERS}), assigned_orders AS ({_ORDERS})
        SELECT m.*,
            (SELECT count(*) FROM clients WHERE manager_id=m.id AND NOT archived) AS clients,
            (SELECT count(*) FROM deals WHERE manager_id=m.id AND NOT archived) AS deals,
            (SELECT count(*) FROM assigned_orders WHERE manager_id=m.id) AS orders,
            (SELECT count(*) FROM activity WHERE actor_id=m.id) AS activity,
            (SELECT max(occurred_at) FROM activity WHERE actor_id=m.id) AS last_action
        FROM managers m ORDER BY m.code DESC
    """).fetchall()


Tab = Literal["clients", "deals", "orders", "activity"]

# Each query defines its own searchable fields. Explicit projection avoids
# returning raw activity payloads, private keys or unrelated client information.
_TABS = {
    "clients": (
        f"""
        WITH assigned_orders AS ({_ORDERS}),
        deals_by_client AS (
            SELECT client_id, count(*) AS deals FROM deals
            WHERE manager_id=%(id)s AND NOT archived GROUP BY client_id
        ), orders_by_client AS (
            SELECT client_id, count(*) AS orders FROM assigned_orders
            WHERE manager_id=%(id)s GROUP BY client_id
        )
        SELECT c.id,c.name,c.contact_person,c.phone,c.city,c.address,c.kind,c.next_contact_at,
               coalesce(d.deals,0) AS deals,coalesce(o.orders,0) AS orders
        FROM clients c
        LEFT JOIN deals_by_client d ON c.id=d.client_id
        LEFT JOIN orders_by_client o ON c.id=o.client_id
        WHERE c.manager_id=%(id)s AND NOT c.archived
        """,
        "name,contact_person,phone,city,address,kind",
        "name, id",
    ),
    "deals": (
        """
        SELECT d.id,c.name AS client, d.requirement,ss.label AS stage,d.amount_rub,
               d.next_step,d.next_contact_at,d.created_at
        FROM deals d JOIN clients c ON d.client_id=c.id
        JOIN sales_stages ss ON ss.code=d.stage
        WHERE d.manager_id=%(id)s AND NOT d.archived
        """,
        "client,requirement,stage,next_step",
        "created_at DESC, id",
    ),
    "orders": (
        f"""
        SELECT o.id,o.number,o.client,o.channel,o.state,o.payment_state,o.created_at,
               (SELECT CASE WHEN count(*)=count(amount) THEN sum(amount) END
                  FROM order_items i WHERE i.order_id=o.id) AS total_rub,
               (SELECT number_1c FROM document_versions v
                  WHERE v.order_id=o.id AND v.number_1c IS NOT NULL
                  ORDER BY v.created_at DESC, v.version DESC, v.id DESC LIMIT 1) AS invoice
        FROM ({_ORDERS}) o WHERE o.manager_id=%(id)s
        """,
        "number,client,channel,invoice",
        "created_at DESC, id",
    ),
    "activity": (
        """
        SELECT a.id, a.event_type, a.occurred_at, o.id AS order_id,o.number,
               CASE WHEN NOT c.archived THEN c.id END AS client_id,c.name AS client,
               CASE WHEN NOT d.archived THEN d.id END AS deal_id,t.title AS task,
               CASE WHEN a.event_type IN ('client.comment','order.comment')
                    THEN a.details->>'comment' END AS comment
        FROM activity a
        LEFT JOIN tasks t ON t.id=a.task_id
        LEFT JOIN orders o ON o.id=coalesce(a.order_id,t.order_id)
        LEFT JOIN deals d ON d.id=a.deal_id
        LEFT JOIN clients c ON c.id=coalesce(a.client_id,o.client_id,d.client_id,t.client_id)
        WHERE a.actor_id=%(id)s
        """,
        "client, number, task, comment, event_type",
        "occurred_at DESC, id DESC",
    ),
}


@router.get("/{manager_id}")
def manager_rows(
    manager_id: UUID,
    s: User,
    tab: Tab = "clients",
    q: str = Query("", max_length=120),
    limit: int = Query(40, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    s.require(*LEADS)
    if not s.db.execute(_MANAGERS + " AND s.id=%s", (manager_id,)).fetchone():
        raise HTTPException(404, "manager_not_found")

    query, fields, ordering = _TABS[tab]
    term = q.strip().lower()
    if "\x00" in term:
        raise HTTPException(422, "invalid_search")
    # Local PostgreSQL clusters may use the C locale without Cyrillic lower().
    text = f"""translate(lower(concat_ws(' ', {fields})),
        'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ',
        'абвгдеёжзийклмнопрстуфхцчшщъыьэюя')"""
    params = {"id": manager_id, "limit": limit, "offset": offset, "term": term}
    where = f"strpos({text}, %(term)s)>0" if term else "true"
    digits = "".join(c for c in term if c.isdigit())
    if (
        tab == "clients"
        and len(digits) >= 4
        and all(c.isdigit() or c in " ()+-" for c in term)
    ):
        where += " OR strpos(regexp_replace(phone,'[^0-9]','','g'), %(phone)s)>0"
        params["phone"] = digits
    result = s.db.execute(
        f"""SELECT r.*, count(*) OVER () AS match_count
            FROM ({query}) r WHERE {where}
            ORDER BY {ordering} LIMIT %(limit)s OFFSET %(offset)s""",
        params,
    ).fetchall()
    total = result[0]["match_count"] if result else 0
    if offset and not result:
        # A previous page may have disappeared while the list was open.
        total = s.db.execute(
            f"SELECT count(*) AS total FROM ({query}) r WHERE {where}", params
        ).fetchone()["total"]
    for row in result:
        del row["match_count"]
    return {"items": result, "total": total, "offset": offset, "limit": limit}
