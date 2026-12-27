"""Direct, token-protected intake of MaxBot packing PDFs and cancel/return events.

MaxBot.gs (Google Apps Script) posts here instead of the old delivery program.
PDFs land in crm.company_pdfs020, the same private copies the order card, warehouse
and trip creation read. Because every sync rebuilds the board from the sources,
ingested documents and events are kept in their own tables and re-applied to the
board snapshot on intake and after every sync (company020._install).
"""

import binascii
import hashlib
import hmac
import json
import logging
import os
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StrictBool, ValidationError

from api.access import connect
from scripts import logistics024, pdf020
from scripts.company_read import identifier
from scripts.live_sources import ACTIVE

LOG = logging.getLogger("max_ingest")
ENV = "MAX_BOT_INGEST_TOKEN"
MIN_TOKEN = 32
MAX_BODY = pdf020.MAX_ENCODED + 65536
LOCK = 27012002  # Same advisory lock as company020._install.
PREFIX = "maxbot:"

router = APIRouter(prefix="/api/integrations/max", tags=["maxbot"])

Channel = Literal["Ozon", "Яндекс Маркет"]
ALIASES = {
    "ozon": "Ozon",
    "озон": "Ozon",
    "ozon_almaly": "Ozon",
    "ozon_remi": "Ozon",
    "ym": "Яндекс Маркет",
    "yandex": "Яндекс Маркет",
    "yandex_market": "Яндекс Маркет",
    "market": "Яндекс Маркет",
    "ym_remi": "Яндекс Маркет",
    "яндекс маркет": "Яндекс Маркет",
    "яндекс": "Яндекс Маркет",
}
Key = Annotated[str, Field(min_length=1, max_length=200)]


class Document(BaseModel, extra="forbid"):
    order_number: Key
    pdf_base64: Annotated[str, Field(min_length=8, max_length=pdf020.MAX_ENCODED + 64)]
    channel: Key | None = None
    source: Key | None = None
    cabinet: Key | None = None
    cb_number: Annotated[str, Field(max_length=64)] | None = None
    file_name: Annotated[str, Field(max_length=200)] | None = None
    parsed: dict | None = None
    replace: StrictBool = False
    event_id: Key | None = None


class Event(BaseModel, extra="forbid"):
    order_number: Key
    event: Literal["cancelled", "returned", "partially_returned"]
    channel: Key | None = None
    source: Key | None = None
    cabinet: Key | None = None
    event_id: Key | None = None
    occurred_at: Annotated[str, Field(max_length=40)] | None = None
    reason: Annotated[str, Field(max_length=500)] | None = None


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.max_bot_pdfs (
        channel text NOT NULL, number text NOT NULL,
        cb text NOT NULL DEFAULT '', name text NOT NULL, doc_at text NOT NULL,
        sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
        data bytea NOT NULL CHECK (octet_length(data) BETWEEN 5 AND 8388608
            AND substring(data FROM 1 FOR 5) = '%PDF-'::bytea),
        parsed jsonb NOT NULL DEFAULT '{}'::jsonb,
        replace boolean NOT NULL DEFAULT false,
        source text NOT NULL DEFAULT '',
        received_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (channel, number))""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.max_bot_events (
        channel text NOT NULL, number text NOT NULL,
        event text NOT NULL CHECK (event IN ('cancelled','returned','partially_returned')),
        event_id text, reason text NOT NULL DEFAULT '', occurred_at text NOT NULL DEFAULT '',
        received_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (channel, number))""")


def _token():
    value = os.environ.get(ENV, "").strip()
    return value if len(value) >= MIN_TOKEN else ""


def authorize(request: Request):
    expected = _token()
    if not expected:
        raise HTTPException(503, "max_ingest_disabled")
    header = request.headers.get("authorization", "")
    scheme, _, given = header.partition(" ")
    given = given.strip()
    if scheme.lower() != "bearer" or not given or not hmac.compare_digest(
        given.encode(), expected.encode()
    ):
        raise HTTPException(401, "invalid_max_token", headers={"WWW-Authenticate": "Bearer"})


async def _body(request: Request, model):
    authorize(request)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "json_required")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "too_large")
        data.extend(chunk)
    try:
        return model.model_validate(json.loads(bytes(data)))
    except (ValueError, ValidationError, RecursionError):
        raise HTTPException(422, "invalid_request") from None


def _channel(body):
    from api import courier_pool

    if courier_pool.enabled():
        expected = "Яндекс Маркет" if body.order_number.strip().upper().startswith("YM-") else "Ozon"
        for raw in (body.channel, body.source, body.cabinet):
            key = (raw or "").strip().casefold()
            if key and (key == "ozon_remi" or ALIASES.get(key) != expected):
                raise HTTPException(422, "unsupported_cabinet")
        return expected
    for raw in (body.channel, body.source, body.cabinet):
        if raw and raw.strip():
            text = raw.strip()
            if text in ("Ozon", "Яндекс Маркет"):
                return text
            found = ALIASES.get(text.casefold())
            if found:
                return found
            raise HTTPException(422, "unknown_channel")
    return "Яндекс Маркет" if body.order_number.strip().upper().startswith("YM-") else "Ozon"


def _decode(value):
    text = "".join(value.split())
    if text.startswith("data:"):
        text = text.partition(",")[2]
    try:
        return pdf020._decode(text)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "invalid_pdf") from None


def _rows(db, lock=False):
    rec = db.execute(
        "SELECT data FROM crm.company_sources020 WHERE singleton" + (" FOR UPDATE" if lock else "")
    ).fetchone()
    return rec["data"] if rec else None


CLOSED_STATUS = {"Доставлен", "Отменён", "Отменен", "Возврат", "Частичный возврат", "delivered", "cancelled", "returned", "partially_returned"}


def _closed_row(row):
    if not row:
        return False
    return (
        row.get("active") is False
        or row.get("market") in DONE
        or str(row.get("status") or "").strip() in CLOSED_STATUS
    )


def _fallback_active(rows, channel, number, blob, cb):
    """PDF came for an order that is missing from the board or already closed.

    Look for exactly one ACTIVE order of the same marketplace channel whose items
    (SKU + packs) match the packing list. Closed/delivered/cancelled orders are never
    candidates, so an old delivered order with the same composition cannot capture a new ЦБ.
    Returns (row, note).
    """
    from scripts import max_pdf

    try:
        text = max_pdf.extract_text(blob)
    except Exception:
        return None, "pdf_unreadable"
    hits = []
    for r in rows:
        if r.get("channel") != channel or _closed_row(r) or r.get("fbs"):
            continue
        if str(r.get("number", "")).strip() == number:
            continue
        items = r.get("items") or []
        if not items:
            continue
        try:
            ok = max_pdf.verify_cb(text, items)["ok"]
        except Exception:
            ok = False
        if not ok:
            continue
        current = logistics024.invoice(str(r.get("cb") or ""))
        if current and cb and current != logistics024.invoice(cb):
            continue  # already has another ЦБ
        hits.append(r)
    trips = [r for r in hits if r.get("delivery") is True]
    pick = trips or hits
    uniq = {str(r.get("number", "")).strip(): r for r in pick}
    if len(uniq) == 1:
        return next(iter(uniq.values())), "matched_active"
    if len(uniq) > 1:
        return None, "ambiguous_active:" + ",".join(sorted(uniq))
    return None, "no_active_match"


def _match(rows, channel, number):
    found = [
        r for r in rows
        if str(r.get("number", "")).strip() == number and r.get("channel") == channel
    ]
    trips = [r for r in found if r.get("delivery") is True]
    pick = trips or found
    return pick[0] if len(pick) == 1 else None, len(pick) > 1


def _stored(db, row):
    doc = row.get("doc") or {}
    if not (doc.get("name") and doc.get("at")):
        return None
    rec = db.execute(
        """SELECT encode(sha256(data),'hex') AS sha FROM crm.company_pdfs020
           WHERE id=%s AND number=%s AND name=%s AND doc_at=%s""",
        (row["id"], row["number"], doc["name"], doc["at"]),
    ).fetchone()
    return rec["sha"] if rec else ""


def _put(db, row, item):
    db.execute(
        """INSERT INTO crm.company_pdfs020 AS p(id,number,name,doc_at,data)
           SELECT %s,%s,name,doc_at,data FROM crm.max_bot_pdfs
           WHERE channel=%s AND number=%s AND sha256=%s
           ON CONFLICT(id) DO UPDATE SET number=excluded.number, name=excluded.name,
               doc_at=excluded.doc_at, data=excluded.data, saved_at=now()""",
        (row["id"], row["number"], item["channel"], item["number"], item["sha256"]),
    )
    row["doc"] = {"name": item["name"], "at": item["doc_at"]}


def _save_board(db, board):
    db.execute(
        "UPDATE crm.company_sources020 SET data=%s, updated_at=now() WHERE singleton",
        (Jsonb(board),),
    )


def _tables(db):
    return bool(
        db.execute("SELECT to_regclass('crm.max_bot_pdfs') AS reg").fetchone()["reg"]
    )


DONE = {"delivered", "cancelled", "returned", "partially_returned"}
CLOSED_RU = {"отменён", "отменен", "доставлен"}
RU = {"cancelled": "Отменён", "returned": "Возврат", "partially_returned": "Частичный возврат"}


def _apply_event(row, event):
    """Mark the board row closed unless the marketplace already closed it."""
    market = str(row.get("market") or "").lower()
    status = str(row.get("status") or "")
    low = status.lower()
    if event in ("returned", "partially_returned"):
        if market in ("returned", "cancelled", event) or low in ("returned", "отменён", "отменен", "cancelled"):
            return False
        if market == "delivered" or low in ("delivered", "доставлен") or market == "partially_returned":
            # A return follows delivery. Preserve the actual handover in the driver's history.
            row.update(market=event, maxEvent=event, active=False)
            if low in ("partially_returned", "частичный возврат"):
                row["status"] = event if low == "partially_returned" else RU[event]
            return True
    if market in DONE or low in DONE or low in CLOSED_RU:
        return False
    latin = row.get("delivery") is not True and bool(re.fullmatch(r"[a-z_]+", low))
    row["market"] = event
    row["status"] = event if latin else RU[event]
    row["active"] = False
    row["maxEvent"] = event
    return True


def _native_route(row):
    route = row.pop("route025", None) or {}
    trip = row.setdefault("trip024", {})
    for key in ("ext", "unload"):
        if route.get(key):
            trip[key] = route[key]
    # Delivery and lift price paid for this posting (courier terms, no store finance).
    for field, key in (("amount", "delivery_rub"), ("lift", "lift_rub")):
        value = route.get(key)
        if isinstance(value, int) and value > 0 and str(trip.get(field) or "").strip() in ("", "0"):
            trip[field] = str(value)


def _activate(db, data, row, item):
    """Rebuild only verified, own-courier deliveries. Keep any existing assignment."""
    from api import courier_pool

    if not courier_pool.enabled() or not row.get("active") or row.get("fbs"):
        return
    number = row["number"]
    parsed = item["parsed"]
    if (
        row["id"] != identifier(row["channel"], number)
        or item["source"] == "ozon_remi" or row.get("source") == "ozon_remi"
        or not isinstance(parsed, dict) or not parsed.get("verified_packing")
        or not logistics024.invoice(item["cb"])
        or row.get("market") in DONE
        or row.get("different")
    ):
        return
    if not row.get("delivery"):
        if (
            row.get("market") not in ACTIVE or not (row.get("route025") or {}).get("eligible")
            or row.get("status_ym") == "PICKUP"
            or not row.get("address") or not row.get("items") or row.get("driver")
            or data.get("exchange_versions", {}).get(number)
            or db.execute(
                """SELECT 1 FROM exchange_jobs021 WHERE target=%s AND action='dispatch'
                   AND state NOT IN ('conflict','rejected')""", (row["id"],)
            ).fetchone()
        ):
            return
        _native_route(row)
        row.update(driver="", status="Новый", delivery=True, nativeDelivery=True)
        data.setdefault("exchange_versions", {})[number] = {
            "cid": "", "ver": "1", "blocked": False, "native": True,
        }
    if row.get("nativeDelivery") or not row.get("cb") or row.get("cb") == number:
        row.update(cb=item["cb"], packs=parsed["packs"], weight=parsed["kg"])


def apply(db, data):
    """Overlay native deliveries, ingested PDFs and events onto a freshly built board. Called by sync."""
    from scripts import max_delivery

    max_delivery.apply_deliveries(db, data)
    if not _tables(db):
        return
    rows = data.get("rows") or []
    for item in db.execute(
        "SELECT channel,number,cb,name,doc_at,sha256,parsed,replace,source FROM crm.max_bot_pdfs"
    ):
        row, ambiguous = _match(rows, item["channel"], item["number"])
        if not row or ambiguous:
            continue
        doc = row.get("doc") or {}
        if doc.get("name") == item["name"] and doc.get("at") == item["doc_at"]:
            if _stored(db, row) != item["sha256"]:
                _put(db, row, item)
            _activate(db, data, row, item)
            continue
        current = _stored(db, row) if doc else None
        if doc and not item["replace"] and current != item["sha256"]:
            continue
        _put(db, row, item)
        _activate(db, data, row, item)
    for ev in db.execute("SELECT channel,number,event FROM crm.max_bot_events").fetchall():
        row, ambiguous = _match(rows, ev["channel"], ev["number"])
        if row and not ambiguous:
            _apply_event(row, ev["event"])


def _parsed(blob):
    from api import packing022

    summary = packing022.parse(blob)
    return {k: summary[k] for k in ("cb", "packs", "kg") if summary.get(k)}


def _pool_conflict(db, rows, channel, number, cb):
    """Caller holds the snapshot lock. Same-channel ЦБ/УУЦБ aliases must name one order."""
    key = identifier(channel, number)
    if db.execute(
        """SELECT 1 FROM max_bot_events WHERE channel=%s AND number=%s
           UNION ALL SELECT 1 FROM courier_state026 WHERE board_key=%s AND stage='delivered'
           UNION ALL SELECT 1 FROM marketplace_warehouse027 m JOIN warehouse_jobs j ON j.id=m.job_id
           WHERE m.board_key=%s AND j.state IN ('shipped','cancelled','returned')""",
        (channel, number, key, key),
    ).fetchone():
        return "trip_closed"
    serial = logistics024.invoice(cb).removeprefix("УУ")
    if not serial:
        return "invoice_mismatch"
    previous = db.execute(
        "SELECT cb FROM max_bot_pdfs WHERE channel=%s AND number<>%s", (channel, number)
    )
    if any(logistics024.invoice(r["cb"]).removeprefix("УУ") == serial for r in previous):
        return "invoice_in_use"
    for r in rows:
        if (r.get("channel") == channel and r.get("number") != number
                and logistics024.invoice(str(r.get("cb") or "")).removeprefix("УУ") == serial):
            return "invoice_in_use"
    return None


@router.post("/documents")
async def documents(request: Request):
    from api import courier_pool

    body = await _body(request, Document)
    channel = _channel(body)
    number = body.order_number.strip()
    blob = _decode(body.pdf_base64)
    sha = hashlib.sha256(blob).hexdigest()
    cb = (body.cb_number or "").strip()
    parsed = body.parsed if isinstance(body.parsed, dict) else {}
    if courier_pool.enabled():
        parsed = _parsed(blob)
        if not parsed.get("packs") or not parsed.get("kg") or not parsed.get("cb"):
            raise HTTPException(422, "unverified_packing")
        if cb and logistics024.invoice(cb) != logistics024.invoice(parsed["cb"]):
            raise HTTPException(409, "invoice_mismatch")
        cb = parsed["cb"]
        parsed["verified_packing"] = True
    else:
        parsed.pop("verified_packing", None)
        if len(json.dumps(parsed, default=str)) > 16384:
            parsed = {}
    with connect() as db:
        with db.transaction():
            initialize(db)
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            db.execute("SELECT pg_advisory_xact_lock(27012102)")
            board = _rows(db, lock=True)
            rows = (board or {}).get("rows") or []
            requested = number
            row, ambiguous = _match(rows, channel, number)
            if ambiguous:
                raise HTTPException(409, "ambiguous_order")
            match_note = "direct"
            if courier_pool.enabled() and (row is None or _closed_row(row)):
                alt, match_note = _fallback_active(rows, channel, number, blob, cb)
                if alt is not None:
                    LOG.warning(
                        "max ingest fallback: requested=%s closed_or_missing=%s -> active order=%s",
                        requested, "closed" if row else "missing", alt.get("number"),
                    )
                    row, number = alt, str(alt.get("number", "")).strip()
                elif row is not None:
                    # Requested order is closed and no single active order matches: never attach to it.
                    LOG.warning("max ingest refused closed order=%s (%s)", requested, match_note)
                    raise HTTPException(409, "trip_closed")
                else:
                    LOG.warning("max ingest pending: order=%s not on board (%s)", requested, match_note)
            prev = db.execute(
                "SELECT sha256 FROM crm.max_bot_pdfs WHERE channel=%s AND number=%s",
                (channel, number),
            ).fetchone()
            if prev and prev["sha256"] == sha:
                outcome = "unchanged"
            else:
                if courier_pool.enabled():
                    if row and (not row.get("active") or row.get("market") in DONE):
                        raise HTTPException(409, "trip_closed")
                    conflict = _pool_conflict(db, rows, channel, number, cb)
                    if conflict:
                        raise HTTPException(409, conflict)
                if prev and not body.replace:
                    raise HTTPException(409, "pdf_conflict")
                if row and not body.replace:
                    current = _stored(db, row) if row.get("doc") else None
                    if row.get("doc") and current != sha:
                        raise HTTPException(409, "pdf_conflict")
                stamp = PREFIX + datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                name = (body.file_name or "").strip() or f"maxbot-{sha[:12]}.pdf"
                db.execute(
                    """INSERT INTO crm.max_bot_pdfs(channel,number,cb,name,doc_at,sha256,data,parsed,replace,source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT(channel,number) DO UPDATE SET cb=excluded.cb, name=excluded.name,
                         doc_at=excluded.doc_at, sha256=excluded.sha256, data=excluded.data,
                         parsed=excluded.parsed, replace=excluded.replace, source=excluded.source,
                         received_at=now()""",
                    (
                        channel, number, cb, name, stamp, sha, blob,
                        Jsonb(parsed), body.replace or bool(prev),
                        (body.source or body.cabinet or "").strip(),
                    ),
                )
                outcome = "replaced" if (prev or (row and row.get("doc"))) else "stored"
            attached = False
            board_id = row["id"] if row else None
            if board is not None and row:
                before = dict(row)
                item = db.execute(
                    "SELECT name,doc_at FROM crm.max_bot_pdfs WHERE channel=%s AND number=%s", (channel, number)
                ).fetchone()
                apply(db, board)
                attached = row.get("doc") == {"name": item["name"], "at": item["doc_at"]}
                if row != before or outcome != "unchanged":
                    if courier_pool.enabled() and row.get("nativeDelivery"):
                        logistics024.reconcile(db, {"rows": [row]})
                    _save_board(db, board)
                    _refresh_summary(db, board)
                    _sync(db, board, row)
            job = None
            if courier_pool.enabled() and attached:
                job = db.execute(
                    """SELECT m.pooled FROM marketplace_warehouse027 m JOIN warehouse_jobs j ON j.id=m.job_id
                       WHERE m.board_key=%s AND m.doc_sha=%s AND j.state NOT IN ('cancelled','returned')""",
                    (board_id, sha),
                ).fetchone()
    LOG.warning(
        "max ingest document requested=%s stored_for=%s match=%s outcome=%s attached=%s",
        requested, number, match_note, outcome, attached,
    )
    return {
        "ok": True,
        "outcome": outcome if row else "pending",
        "channel": channel,
        # Echo the number the bot sent: the Apps Script reader treats a different
        # order_number as an unconfirmed receipt and reports a failure to the group.
        "order_number": requested,
        "board_id": board_id,
        "sha256": sha,
        "attached": attached,
        "warehouse_linked": bool(job),
        "pooled": bool(job and job["pooled"]),
        "cb_number": cb or None,
    }


def _sync(db, board, row):
    from api import courier026, courier_pool, warehouse027

    warehouse027.sync_marketplace_warehouse(
        db, {"rows": [row], "exchange_versions": board.get("exchange_versions", {})}, initial=False
    )
    if courier_pool.enabled():
        courier026.refresh(db, board, initial=False)


def _refresh_summary(db, board):
    try:
        from scripts import logistics024

        if db.execute("SELECT to_regclass('crm.logistics_pdf024') AS reg").fetchone()["reg"]:
            with db.transaction():
                logistics024.pdfs(db, board, limit=4)
            _save_board(db, board)
    except Exception as err:  # Summary is recomputed by the next sync anyway.
        LOG.warning("max ingest summary skipped: %s", type(err).__name__)


@router.post("/events")
async def events(request: Request):
    body = await _body(request, Event)
    channel = _channel(body)
    number = body.order_number.strip()
    with connect() as db:
        with db.transaction():
            initialize(db)
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            db.execute("SELECT pg_advisory_xact_lock(27012102)")
            prev = db.execute(
                "SELECT event FROM crm.max_bot_events WHERE channel=%s AND number=%s", (channel, number)
            ).fetchone()
            event = body.event
            if prev and (prev["event"] == "returned" or
                         (prev["event"] == "partially_returned" and event == "cancelled")):
                event = prev["event"]
            db.execute(
                """INSERT INTO crm.max_bot_events AS existing(channel,number,event,event_id,reason,occurred_at)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(channel,number) DO UPDATE SET event=excluded.event,
                     event_id=excluded.event_id, reason=excluded.reason,
                     occurred_at=excluded.occurred_at, received_at=now()
                   WHERE existing.event IS DISTINCT FROM excluded.event""",
                (channel, number, event, body.event_id, (body.reason or "").strip(), (body.occurred_at or "").strip()),
            )
            board = _rows(db, lock=True)
            row, ambiguous = _match((board or {}).get("rows") or [], channel, number)
            applied = False
            if row and not ambiguous:
                applied = _apply_event(row, event)
                if applied:
                    _save_board(db, board)
                    _sync(db, board, row)
    LOG.info("max ingest event=%s applied=%s", body.event, applied)
    return {
        "ok": True,
        "outcome": ("unchanged" if prev and prev["event"] == event else "recorded") if row else "pending",
        "channel": channel,
        "order_number": number,
        "event": body.event,
        "board_id": row["id"] if row else None,
        "applied": applied,
    }


@router.get("/status")
def status(request: Request):
    authorize(request)
    with connect() as db:
        if not _tables(db):
            return {"ok": True, "documents": 0, "events": 0}
        return {
            "ok": True,
            "documents": db.execute("SELECT count(*) AS n FROM crm.max_bot_pdfs").fetchone()["n"],
            "events": db.execute("SELECT count(*) AS n FROM crm.max_bot_events").fetchone()["n"],
        }
