"""Read the same CRM data as an employee without issuing employee credentials."""

import logging
from uuid import UUID

from fastapi import HTTPException

from api.access import LEADS, Session

# Match resolved routes instead of URL prefixes. New APIs are private by default.
READS = {
    "/api/auth/me",
    "/api/company/access",
    "/api/company/board",
    "/api/company/documents/{key}",
    "/api/company/warehouse/upload-orders",
    "/api/company/warehouse/upload-files/{file_id}",
    "/api/company/transfers/upload-meta",
    "/api/company/transfers/upload-files/{file_id}",
    "/api/staff",
    "/api/warehouses",
    "/api/handoffs",
    "/api/activity",
    "/api/clients/{key}/contacts",
    "/api/clients/{key}/history",
    "/api/clients/{key}/summary",
    "/api/{resource}/{key}/history",
    "/api/{resource}/{key}/files",
    "/api/files/{key}",
    "/api/cashbooks",
    "/api/cashbooks/summary",
    "/api/cashbooks/{code}/entries",
    "/api/cashbook-entries/{key}",
} | {
    "/api/" + name + suffix
    for name in (
        "clients",
        "deals",
        "orders",
        "documents",
        "payments",
        "warehouse-jobs",
        "shipments",
        "transfer-requests",
        "tasks",
        "transfers",
    )
    for suffix in ("", "/{key}")
}


def employees(actor, target=None):
    """Use one eligibility rule for the chooser and each projected request."""
    actor.require(*LEADS)
    return actor.db.execute(
        """SELECT s.id, s.display_name, array_agg(r.role ORDER BY r.role) AS roles,
            ARRAY(SELECT warehouse_id FROM warehouse_staff WHERE staff_id=s.id ORDER BY warehouse_id) AS warehouses
        FROM staff s JOIN staff_roles r ON r.staff_id=s.id
        WHERE s.active AND s.id<>%s AND (%s::uuid IS NULL OR s.id=%s)
        GROUP BY s.id HAVING NOT bool_or(r.role=ANY(%s))
        ORDER BY s.display_name,s.id""",
        (actor.id, target, target, list(LEADS)),
    ).fetchall()


def project(request, actor):
    route = request.scope["route"].path
    if (
        not getattr(request.state, "unified_crm", False)
        or request.method != "GET"
        or route not in READS
    ):
        raise HTTPException(403, "preview_read_only")
    headers = request.headers.getlist("X-CRM-Preview")
    if len(headers) != 1:
        raise HTTPException(403, "preview_unavailable")
    try:
        target = UUID(headers[0])
    except ValueError:
        raise HTTPException(403, "preview_unavailable") from None
    rows = employees(actor, target)
    if not rows:
        raise HTTPException(403, "preview_unavailable")
    if route == "/api/auth/me":
        logging.getLogger("uvicorn.error").info(
            "CRM cabinet view actor=%s subject=%s", actor.id, target
        )
    employee = rows[0]
    return Session(
        actor.db,
        employee["id"],
        set(employee["roles"]),
        employee["warehouses"],
        preview=True,
    )
