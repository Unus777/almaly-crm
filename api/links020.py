"""Manual reconciliation of dealer deliveries. All changes stay inside the CRM."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Path
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from api.access import LEADS
from api.managers020 import _MANAGERS
from api.rest import User

router = APIRouter(prefix="/api/company", tags=["manager-deliveries"])


class Confirmation(BaseModel, extra="forbid"):
    client_id: UUID


def initialize(db):
    # Remember the minimum needed to display/revoke a confirmed link after
    # a delivery falls outside the source window. No copy of recipient details.
    db.execute("""CREATE TABLE IF NOT EXISTS crm.company_delivery_links020 (
        id text PRIMARY KEY, client_id uuid NOT NULL REFERENCES crm.clients,
        manager_id uuid NOT NULL REFERENCES crm.staff,
        actor_id uuid NOT NULL REFERENCES crm.staff,
        confirmed_at timestamptz NOT NULL DEFAULT now(),
        number text NOT NULL, cb text, status text, day text
    )""")


# 1. Only real dealer deliveries, never requests, returns or marketplace rows.
# 2. A single full Russian number is required on both sides. Do not turn
#    extensions, partial numbers, placeholders or free text into matches.
# 3. Count owners across *all* active CRM clients before filtering by manager.
#    Repeating the primary number in the same client's contacts is harmless.
# 4. A confirmed delivery may never resurface as another client's suggestion.
_MATCHES = rf"""
WITH managers AS ({_MANAGERS}),
source AS (
    SELECT r, count(*) OVER (PARTITION BY r->>'id') AS copies
    FROM crm.company_sources020 b CROSS JOIN LATERAL
        jsonb_array_elements(b.data->'rows') r WHERE b.singleton
), dealers AS (
    SELECT r->>'id' AS id, r->>'number' AS number, r->>'cb' AS cb,
           r->>'status' AS status,r->>'day' AS day,r->>'phone' AS phone,
           copies, count(*) OVER (PARTITION BY r->>'number') AS trips
    FROM source WHERE r->>'channel'='Дилеры' AND r->'delivery'='true'::jsonb
), deliveries AS (
    SELECT * FROM dealers WHERE copies=1 AND trips=1 AND length(id) BETWEEN 1 AND 128
        AND btrim(number)<>''
), phones AS (
    SELECT id AS client_id, NULL::text AS delivery_id, phone FROM clients
        WHERE phone IS NOT NULL AND NOT archived AND merged_into IS NULL
    UNION ALL
    SELECT c.id, NULL, p.phone FROM contacts p JOIN clients c ON c.id=p.client_id
        WHERE p.phone IS NOT NULL AND NOT c.archived AND c.merged_into IS NULL
    UNION ALL
    SELECT NULL, id, phone FROM deliveries WHERE phone IS NOT NULL
), cleaned AS (
    SELECT client_id,delivery_id,translate(phone,E' ()-.\t\r\n\u00a0\u202f','') AS digits
    FROM phones
), normalized AS (
    SELECT DISTINCT client_id,delivery_id,crm.normalize_phone(digits) AS phone
    FROM cleaned WHERE digits ~ '^(\+?7|8)?[3489][0-9]{{9}}$'
        AND digits !~ '([0-9])\1{{9}}$'
), owners AS (
    SELECT client_id,phone,count(*) OVER (PARTITION BY phone) AS owners
    FROM normalized WHERE client_id IS NOT NULL
), candidates AS (
    SELECT d.id,c.id AS client_id,c.name AS client,c.manager_id,
           d.number,d.cb,d.status,d.day,false AS confirmed
    FROM deliveries d JOIN normalized n ON n.delivery_id=d.id
    JOIN owners o ON o.phone=n.phone AND o.owners=1
    JOIN clients c ON c.id=o.client_id JOIN managers m ON m.id=c.manager_id
    WHERE NOT EXISTS (SELECT FROM crm.company_delivery_links020 l WHERE l.id=d.id)
)
"""


@router.get("/manager-deliveries/{manager_id}")
def list_deliveries(manager_id: UUID, s: User):
    s.require(*LEADS)
    if not s.db.execute(_MANAGERS + " AND s.id=%s", (manager_id,)).fetchone():
        raise HTTPException(404, "manager_not_found")
    items = s.db.execute(
        _MATCHES
        + """
        SELECT id,client_id,client,number,cb,status,day,confirmed
        FROM candidates WHERE manager_id=%s
        UNION ALL
        SELECT l.id,l.client_id,c.name,l.number,coalesce(d.cb,l.cb),
            coalesce(d.status,l.status),coalesce(d.day,l.day),true
        FROM crm.company_delivery_links020 l JOIN clients c ON c.id=l.client_id
        LEFT JOIN deliveries d ON d.id=l.id AND d.number=l.number
        WHERE l.manager_id=%s
        ORDER BY confirmed DESC,day DESC NULLS LAST,id
        """,
        (manager_id, manager_id),
    ).fetchall()
    confirmed = sum(row["confirmed"] for row in items)
    return {
        "items": items,
        "confirmed": confirmed,
        "candidates": len(items) - confirmed,
    }


def _current(s, key, client_id, manager_id=None):
    s.require(*LEADS)
    # A row lock alone cannot serialize concurrent first confirmations.
    s.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,27012003))", (key,))
    current = s.db.execute(
        "SELECT client_id,manager_id FROM crm.company_delivery_links020 WHERE id=%s",
        (key,),
    ).fetchone()
    if current and (
        current["client_id"] != client_id
        or (manager_id and manager_id != current["manager_id"])
    ):
        raise HTTPException(409, "delivery_link_conflict")
    return current


def _audit(s, key, client_id, action):
    s.db.execute(
        """INSERT INTO crm.activity(actor_id,client_id,event_type,details)
        VALUES(%s,%s,%s,%s)""",
        (s.id, client_id, action, Jsonb({"delivery_id": key})),
    )


@router.put("/delivery-links/{id}")
def confirm(
    body: Confirmation,
    s: User,
    id: str = Path(min_length=1, max_length=128),
    manager_id: UUID | None = None,
):
    if not _current(s, id, body.client_id, manager_id):
        # Re-evaluate the full candidate and insert it in the same statement.
        result = s.db.execute(
            _MATCHES
            + """
            INSERT INTO crm.company_delivery_links020
                (id,client_id,manager_id,actor_id,number,cb,status,day)
            SELECT id,client_id,manager_id,%s,number,cb,status,day FROM candidates
            WHERE id=%s AND client_id=%s AND (%s::uuid IS NULL OR manager_id=%s)
            RETURNING id
            """,
            (s.id, id, body.client_id, manager_id, manager_id),
        ).fetchone()
        if not result:
            raise HTTPException(409, "delivery_candidate_changed")
        _audit(s, id, body.client_id, "client.delivery_linked")
    return {"id": id, "client_id": body.client_id, "confirmed": True}


@router.delete("/delivery-links/{id}")
def revoke(client_id: UUID, s: User, id: str = Path(min_length=1, max_length=128)):
    if _current(s, id, client_id):
        s.db.execute("DELETE FROM crm.company_delivery_links020 WHERE id=%s", (id,))
        _audit(s, id, client_id, "client.delivery_unlinked")
    return {"id": id, "client_id": client_id, "confirmed": False}
