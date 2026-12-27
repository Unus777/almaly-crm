"""Explicit, single-use commands for the unified CRM. No network calls in API transactions."""

import hashlib
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StrictBool

from api import packing022, routes025, sources020
from api.access import LEADS, Session
from api.rest import User
from scripts.access019 import DRIVER
from scripts.company_read import identifier

router = APIRouter(prefix="/api/company")
HELD = ("queued", "sending", "verifying", "review")
STALE = "Нет свежего обновления. Дождитесь синхронизации с источником."
PUBLIC = "id,state,action,detail,posting,created_at"
DRAFT = {"cb", "packs", "phone", "address", "day"}
SOURCES = {
    "coordinator": {"Дилер", "Дилеры", "Заявки"},
    "yunus": {"Ozon", "Яндекс Маркет"},
}
SOURCES["office"] = SOURCES["coordinator"]


def initialize(db):
    # This queue is deliberately empty at rollout. Never replay the old bridge outbox.
    db.execute("""CREATE TABLE IF NOT EXISTS crm.exchange_jobs021(
        id uuid PRIMARY KEY, actor_id uuid NOT NULL REFERENCES crm.staff,
        target text NOT NULL, revision text NOT NULL, fingerprint text NOT NULL,
        action text NOT NULL CHECK(action IN ('take','ship','draft','assign')),
        state text NOT NULL CHECK(state IN ('queued','sending','verifying','confirmed','conflict','rejected','review')),
        detail text NOT NULL, posting text, payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS exchange_held021 ON crm.exchange_jobs021(target)
        WHERE state IN ('queued','sending','verifying','review')""")
    db.execute(
        """CREATE INDEX IF NOT EXISTS exchange_history021 ON crm.exchange_jobs021(target,created_at DESC)"""
    )
    db.execute("""CREATE TABLE IF NOT EXISTS crm.exchange_couriers021(
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        drivers jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())""")
    packing022.initialize(db)
    routes025.initialize(db)


def registry(db, couriers):
    db.execute(
        """INSERT INTO exchange_couriers021(drivers) VALUES(%s)
        ON CONFLICT(singleton) DO UPDATE SET drivers=excluded.drivers,updated_at=now()""",
        (Jsonb(couriers),),
    )


class Command(BaseModel, extra="forbid"):
    request_id: UUID
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: Literal[
        "take",
        "ship",
        "draft",
        "assign",
        "auto",
        "reschedule",
        "tariff",
        "unassign",
        "cancel",
    ]
    reason: str | None = Field(default=None, max_length=32)
    delivery_rub: int | None = Field(default=None, ge=0, le=999999, strict=True)
    lift_rub: int | None = Field(default=None, ge=0, le=999999, strict=True)
    confirmed: StrictBool
    courier_id: str | None = Field(default=None, max_length=20)
    cb: str | None = Field(default=None, max_length=32)
    address: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, max_length=40)
    packs: str | None = Field(default=None, max_length=20)
    day: str | None = Field(default=None, max_length=10)


def _require(ok, code=409):
    if not ok:
        raise HTTPException(
            code,
            {
                403: "exchange_forbidden",
                404: "resource_not_found",
                409: "exchange_conflict",
                422: "invalid_command",
                503: "exchange_disabled",
            }[code],
        )


def _digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str).encode()
    ).hexdigest()


def _fresh(stamp):
    try:
        dt = datetime.fromisoformat(stamp.replace(" UTC", "+00:00"))
        return -timedelta(minutes=1) <= datetime.now(UTC) - dt <= timedelta(minutes=25)
    except (AttributeError, ValueError, TypeError):
        return False


def _invoice(cb):
    m = re.fullmatch(r"((?:УУ)?ЦБ)[\s–—-]*0*([0-9]+)", (cb or "").strip().upper())
    return "-".join(m.groups()) if m else ""


def _native(s, key, lock):
    result = s.db.execute(
        """SELECT t.id,t.order_id,t.state,t.method,t.scheduled_on AS day,t.phone,t.address,
        t.number_1c AS cb,t.packs_text AS packs,t.courier_locked,t.courier_id,
        o.channel,o.state AS order_state,o.number,o.coordinator_id,
        EXISTS(SELECT FROM shipment_links WHERE shipment_id=t.id) AS linked
        FROM shipments t JOIN orders o ON o.id=t.order_id WHERE t.id=%s AND o.channel='Дилер'"""
        + (" FOR SHARE OF t,o" if lock else ""),
        (UUID(key),),
    ).fetchone()
    _require(
        result and (s.roles.intersection(LEADS) or result["coordinator_id"] == s.id),
        404,
    )
    docs = s.db.execute(
        """SELECT DISTINCT ON (document_key) d.id,number_1c,packs_text,sha256,
            EXISTS(SELECT FROM work_files f WHERE f.document_id=d.id) AS attached
            FROM document_versions d WHERE order_id=%s AND kind='packing'
            ORDER BY document_key,version DESC""",
        (result["order_id"],),
    ).fetchall()
    if len(docs) == 1:
        result["cb"] = result["cb"] or docs[0]["number_1c"]
        result["packs"] = result["packs"] or docs[0]["packs_text"]
        if (
            docs[0]["attached"]
            and not s.db.execute(
                "SELECT FROM shipments WHERE order_id=%s AND id<>%s",
                (result["order_id"], result["id"]),
            ).fetchone()
        ):
            result["saved_id"] = docs[0]["id"]
            result["saved_hash"] = docs[0]["sha256"]
    return result


def _source(s, key, lock):
    _require(os.getenv("CRM_EXCHANGE_021") == "1", 503)
    profile = sources020.access_profile(s)
    _require(profile in (*LEADS, *SOURCES), 403)
    board = sources020.scoped(s, lock=lock)
    if re.fullmatch(r"[a-f0-9]{32}", key):
        matches = [r for r in board["rows"] if r["id"] == key]
        _require(len(matches) == 1, 404)
        row = matches[0]
        from api import courier_pool
        _require(not courier_pool.managed(s.db, key))
        _require(identifier(row["channel"], row["number"]) == key)
    else:
        _require(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", key), 404)
        row = _native(s, key, lock)
    _require(profile in LEADS or row["channel"] in SOURCES[profile], 403)
    return row, board


def _drivers(db):
    r = db.execute("""SELECT drivers FROM exchange_couriers021
        WHERE updated_at>now()-interval '10 minutes'""").fetchone()
    return sorted(r["drivers"], key=lambda d: d["id"]) if r else []


def _linked(db, number):
    # For a CRM-created shipment the existing DB dispatch trigger is authoritative.
    return db.execute(
        """SELECT j.state AS exchange_state,j.target,t.state,t.courier_locked,
        p.identity_subject AS driver,t.courier_id,o.state AS order_state
        FROM exchange_jobs021 j LEFT JOIN shipments t ON t.id::text=j.target
        LEFT JOIN orders o ON o.id=t.order_id LEFT JOIN staff p ON p.id=t.courier_id AND p.active
        WHERE j.action='draft' AND j.posting=%s AND j.state NOT IN ('conflict','rejected')""",
        (number,),
    ).fetchall()


def _trip_guard(row, meta, drivers, links):
    num = row["number"]
    if not row.get("delivery") or row["channel"] not in (
        "Дилеры",
        "Ozon",
        "Яндекс Маркет",
    ):
        return ""
    if (
        not row.get("active")
        or row["status"] not in ("Новый", "Согласован")
        or re.search(r"-R[0-9]*$", num)
    ):
        return ""
    if row.get("different") or row.get("market") in (
        "cancelled",
        "delivered",
        "returned",
        "partially_returned",
    ):
        return "Статусы расходятся. Сначала сверьте заказ с площадкой."
    if row.get("invoiceReview"):
        return "Проверьте исходную накладную перед назначением."
    if (
        row.get("fbs")
        or meta.get("blocked") is not False
        or not re.fullmatch(r"[1-9][0-9]{0,11}|0", meta.get("ver", ""))
    ):
        return "Назначение недоступно для FBS или рейса без версии."
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", num):
        return "Проверьте номер рейса в доставке."
    if len(links) > 1 or any(link["exchange_state"] != "confirmed" for link in links):
        return "Сначала дождитесь подтверждения создания рейса."
    cid = meta.get("cid")
    if cid is None or (not cid and row.get("driver") not in ("", "Не назначен", None)):
        return "Сверьте текущего курьера в доставке."
    if cid and not any(
        d["id"] == cid and d["name"] == row.get("driver") for d in drivers
    ):
        return "Сверьте текущего курьера в доставке."
    return None


def has_document(db, row):
    doc = row.get("doc") or {}
    return bool(
        doc.get("name")
        and doc.get("at")
        and db.execute(
            "SELECT 1 FROM company_pdfs020 WHERE id=%s AND number=%s AND name=%s AND doc_at=%s",
            (row["id"], row["number"], doc["name"], doc["at"]),
        ).fetchone()
    )


def _assignment(db, row, meta, drivers, links):
    if row["channel"] == "Дилеры" and not has_document(db, row):
        return "Для назначения прикрепите PDF накладной в «Доставке» и дождитесь синхронизации."
    if links and "-" in links[0]["target"]:
        link = links[0]
        if link["state"] != "in_transit" or link["order_state"] != "open":
            return "Сначала подтвердите отгрузку склада и выезд в заказе CRM."
        if link["courier_id"] or link["courier_locked"]:
            drivers[:] = [d for d in drivers if d["name"] == DRIVER.get(link["driver"])]
    cid = meta.get("cid")
    if not any(d["id"] != cid for d in drivers):
        return "Нет другого доступного курьера. Обновите позже."
    return None


def _defaults(row):
    packs = re.fullmatch(
        r"([1-9][0-9]*)(?:\s*уп\.?(?:\s*·.*)?)?", (row.get("packs") or "").strip()
    )
    return {
        "cb": row.get("cb") or "",
        "address": row.get("address") or "",
        "phone": (row.get("phone") or "").lstrip("'"),
        "day": str(row.get("day") or ""),
        "packs": packs[1] + " уп" if packs else "",
    }


def _context(s, key, lock=False, own=None):
    row, board = _source(s, key, lock)
    db = s.db
    history = db.execute(
        f"""SELECT {PUBLIC},revision FROM exchange_jobs021
        WHERE target=%s AND id IS DISTINCT FROM %s ORDER BY created_at DESC""",
        (key, own),
    ).fetchall()
    last = history[0] if history else None
    status = row.get("status")
    channel = row["channel"]
    actions, drivers, meta, links, hint = [], [], {}, [], None
    market_only = (
        routes025.enabled() and not row.get("delivery") and channel in routes025.MARKETS
    )
    if row.get("delivery") or market_only:
        rec = db.execute(
            """SELECT data->'exchange_versions'->%s::text AS meta,
               (SELECT item->'trip024' FROM jsonb_array_elements(data->'rows') item
                WHERE item->>'id'=%s) AS trip
                    FROM company_sources020 WHERE singleton""",
            (row["number"], key),
        ).fetchone()
        meta = rec["meta"] or {}
        if (
            routes025.enabled()
            and sources020.access_profile(s) == "yunus"
            and rec["trip"]
        ):
            row = {
                **row,
                "trip024": {
                    **row.get("trip024", {}),
                    **{k: v for k, v in rec["trip"].items() if k in ("amount", "lift")},
                },
            }
        drivers = _drivers(db)
        links = _linked(db, row["number"])
    extra025 = {}
    if routes025.enabled() and (market_only or row.get("delivery")):
        extra025 = {
            k: row.get("trip024", {}).get(k)
            for k in ("amount", "lift", "transfer", "onSite", "travel")
        }
    revision = _digest(
        [
            {k: v for k, v in row.items() if k not in ("unit024", "trip024")},
            meta,
            drivers,
            links,
            *([extra025] if extra025 else []),
        ]
    )
    packing = None
    held = last and last["state"] in HELD
    drafted = next(
        (x for x in history if x["action"] == "draft" and x["state"] == "confirmed"),
        None,
    )
    stamp = {"Ozon": "ozonAt", "Яндекс Маркет": "marketAt"}.get(channel)
    guard = "blocked"
    if held:
        pass
    elif not _fresh(board.get("sheetsAt")) or (stamp and not _fresh(board.get(stamp))):
        hint = STALE
    elif channel == "Заявки":
        if status == "new":
            actions = ["take"]
        elif status == "work":
            actions = ["ship"]
            if not drafted and "самовывоз" not in (row.get("method") or "").casefold():
                actions.append("draft")
    elif channel == "Дилер":
        if (
            not drafted
            and not row["linked"]
            and row["method"] == "courier"
            and row["state"] == "planned"
            and row["order_state"] == "open"
        ):
            actions = ["draft"]
    elif (
        row.get("delivery")
        and os.getenv("CRM_COURIER_026") == "1"
        and db.execute(
            "SELECT 1 FROM courier_state026 WHERE board_key=%s AND stage='delivered'",
            (key,),
        ).fetchone()
    ):
        hint = "Курьер подтвердил вручение. Сверьте закрытие в Доставке."
    elif market_only:
        if packing022.enabled() and drivers and routes025.ready(db, row, meta, history):
            actions = ["dispatch"]
            packing = "dispatch"
        elif row.get("active") and not row.get("fbs"):
            hint = "Отправка недоступна. Сверьте статус, контакт, склад и наличие рейса в доставке."
    else:
        guard = hint = _trip_guard(row, meta, drivers, links)
        if hint is None:
            if (
                packing022.enabled()
                and not row.get("doc")
                and not any(
                    x["action"] == "packing" and x["state"] == "confirmed"
                    for x in history
                )
            ):
                packing = "attach"
            hint = _assignment(db, row, meta, drivers, links)
            if (
                row["channel"] == "Дилеры"
                and not row.get("doc")
                and not meta.get("cid")
            ):
                guard = "blocked"
            if packing and channel == "Дилеры":
                hint = "Прикрепите PDF здесь. Назначение курьера откроется после сверки накладной."
        if hint is None:
            actions = ["assign"]
    if any(
        x["state"] == "confirmed"
        and x["action"] in actions
        and x["revision"] == revision
        for x in history
    ):
        actions = []
        hint = "Изменение принято. Дождитесь обновления данных."
    if drafted and not held:
        hint = f"Рейс {drafted['posting']} создан. Для назначения откройте его в «Дилерах»."
    if "draft" in actions and packing022.enabled():
        packing = "draft"
    state = {
        "revision": revision,
        "actions": actions,
        "couriers": drivers if "assign" in actions or packing == "dispatch" else [],
        "current": meta.get("cid") or None,
        "last": {k: last[k] for k in PUBLIC.split(",")} if last else None,
        "hint": hint or None,
        "defaults": _defaults(row) if "draft" in actions else {},
        "packing": packing,
        "driver": row.get("driver") if row.get("delivery") else None,
        "saved_packing": bool(packing == "draft" and row.get("saved_id")),
    }
    if packing == "dispatch":
        state["route"] = {
            k: v
            for k, v in row["route025"].items()
            if k in ("delivery_rub", "lift_rub", "note", "unload", "ext")
        }
        state["route"].update(
            day=row.get("day") or "",
            address=row.get("address"),
            phone=row.get("phone"),
            window=row.get("window"),
        )
    elif (
        not held
        and row.get("delivery")
        and not (
            last
            and last["revision"] == revision
            and last["state"] == "confirmed"
            and last["action"] != "cancel"
        )
    ):
        routes025.add_options(
            state,
            row,
            meta,
            links,
            sources020.access_profile(s),
            guard,
            "assign" in actions,
        )
    return state, row, board, meta


def _invoice_refs(value):
    text = str(value or "").strip()
    if text.isdecimal():
        return ["ЦБ-" + text]
    return re.findall(r"(?:УУ)?ЦБ[\s–—-]*[0-9]+", text, re.IGNORECASE)


def _check_draft(db, board, payload, own):
    invoice = _invoice(payload["cb"])
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,2401))", (invoice,))
    # A coordinator cannot see all channels. Reject duplicate invoices without disclosing the other order.
    saved = db.execute(
        "SELECT data->'rows' AS rows FROM crm.company_sources020 WHERE singleton"
    ).fetchone()
    if saved:
        board = {"rows": saved["rows"]}
    _require(
        not any(
            _invoice(cb) == invoice
            for r in board["rows"]
            if r.get("delivery")
            for cb in _invoice_refs(r.get("cb"))
        )
    )
    _require(
        not db.execute(
            """SELECT 1 FROM exchange_jobs021 j LEFT JOIN exchange_packing022 f ON f.job_id=j.id
        WHERE j.action IN ('draft','dispatch','packing') AND j.state NOT IN ('conflict','rejected') AND j.id IS DISTINCT FROM %s
        AND (j.payload->>'invoice'=%s OR regexp_replace(f.cb,'-0+','-')=%s)""",
            (own, invoice, invoice),
        ).fetchone()
    )


def _payload(db, body, ctx, *, document=None):
    state, row, board, meta = ctx
    _require(body.confirmed, 422)
    _require(body.revision == state["revision"] and body.action in state["actions"])
    extra = body.model_fields_set - {"request_id", "confirmed", "action", "revision"}
    if body.action in routes025.EDIT | {"cancel"}:
        return routes025.edit(body, ctx, extra)
    if body.action in ("take", "ship"):
        _require(not extra, 422)
        return {}
    if body.action == "assign":
        _require(
            extra == {"courier_id"}
            and body.courier_id != state["current"]
            and any(d["id"] == body.courier_id for d in state["couriers"]),
            422,
        )
        return {
            "number": row["number"],
            "ver": meta["ver"],
            "cid": meta["cid"],
            "target": body.courier_id,
        }
    _require(DRAFT - {"day"} <= extra <= DRAFT, 422)
    cb = (body.cb or "").strip().upper()
    address = (body.address or "").strip()
    phone = (body.phone or "").strip()
    day = body.day or ""
    packs = re.fullmatch(
        r"([1-9][0-9]{0,5})(?: *уп\.?)?", (body.packs or "").strip(), re.IGNORECASE
    )
    _require(re.fullmatch(r"(?:УУ)?ЦБ-[0-9]{1,14}", cb) and (packs or document), 422)
    _require(address and address.isprintable() and address[0] not in "=+-@", 422)
    _require(re.fullmatch(r"\+?[0-9() -]+", phone), 422)
    phone = re.sub(r"[^0-9]", "", phone)
    _require(10 <= len(phone) <= 15, 422)
    if day:
        _require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day), 422)
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HTTPException(422, "invalid_day") from None
    if row.get("cb"):
        _require(_invoice(row["cb"]) == _invoice(cb))
    data = {
        "cb": cb,
        "address": address,
        "phone": phone,
        "packs": document["packs"] if document else packs[1] + " уп",
        "day": day,
        "reference": f"CRM-021-{body.request_id}",
        "invoice": _invoice(cb),
    }
    _check_draft(db, board, data, None)
    return data


@router.get("/exchange/{key}")
def describe(key: str, s: User):
    return _context(s, key)[0]


@router.post("/packing/inspect")
def preview(s: User, content: packing022.PDF):
    _require(sources020.access_profile(s) in (*LEADS, *SOURCES), 403)
    return packing022.read(content)


@router.get("/exchange/{key}/packing")
def saved_file(key: str, s: User):
    state, row, _, _ = _context(s, key, lock=True)
    _require(state["saved_packing"], 404)
    blob = s.db.execute(
        """SELECT content FROM work_files WHERE document_id=%s AND mime='application/pdf'""",
        (row["saved_id"],),
    ).fetchone()
    _require(
        blob and hashlib.sha256(blob["content"]).hexdigest() == row["saved_hash"], 404
    )
    return Response(
        blob["content"],
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="packing.pdf"'},
    )


def _validate_invoice(db, row, document, own=None):
    cb = _invoice(document["cb"])
    _require(cb)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,2401))", (cb,))
    _require(
        not db.execute(
            """SELECT 1 FROM exchange_jobs021 WHERE action IN ('draft','dispatch')
        AND state NOT IN ('conflict','rejected') AND id IS DISTINCT FROM %s AND payload->>'invoice'=%s
        AND posting IS DISTINCT FROM %s""",
            (own, cb, str(row["number"])),
        ).fetchone()
    )
    current = (row.get("cb") or "").strip()
    if (
        current
        and current != row["number"]
        and ("ЦБ" in current.upper() or current.isdecimal())
    ):
        _require(
            (
                _invoice(current)
                if not current.isdecimal()
                else _invoice("ЦБ-" + current)
            )
            == cb
        )
    # A number can be used by only one trip, even across role projections.
    # Do not expose the conflicting order, number or channel.
    source = db.execute(
        "SELECT data->'rows' AS rows FROM company_sources020 WHERE singleton"
    ).fetchone()
    _require(
        not any(
            _invoice(part) == cb
            for other in source["rows"]
            if other.get("delivery") and other["id"] != row["id"]
            for part in _invoice_refs(other.get("cb"))
        )
    )
    _require(
        not db.execute(
            """SELECT FROM exchange_jobs021 j JOIN exchange_packing022 f ON f.job_id=j.id
        WHERE j.state NOT IN ('conflict','rejected') AND j.id IS DISTINCT FROM %s
        AND (f.sha256=%s OR regexp_replace(f.cb,'-0+','-')=%s)""",
            (own, document["sha256"], cb),
        ).fetchone()
    )


@router.post("/exchange/{key}/packing", status_code=202)
def submit_packing(key: str, request: Request, s: User, content: packing022.PDF):
    cmd = packing022.command(request)
    _source(s, key, False)
    _require(hashlib.sha256(content).hexdigest() == cmd.sha256, 422)
    document = packing022.read(content)
    if isinstance(document, Response):
        return document
    db = s.db
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    ctx = _context(s, key, lock=True)
    state, row, _, meta = ctx
    fingerprint = _digest(["packing", s.id, key, cmd.model_dump(mode="json")])
    prev = db.execute(
        f"SELECT {PUBLIC},fingerprint FROM exchange_jobs021 WHERE id=%s",
        (cmd.request_id,),
    ).fetchone()
    if prev:
        _require(prev.pop("fingerprint") == fingerprint)
        return prev
    _require(state["revision"] == cmd.revision and state["packing"])
    _validate_invoice(db, row, document)
    if state["packing"] != "dispatch":
        _require(
            not cmd.model_fields_set.intersection(
                {"courier_id", "delivery_rub", "lift_rub"}
            ),
            422,
        )
    if state["packing"] == "dispatch":
        action = "dispatch"
        payload = routes025.dispatch(cmd, state, row, _invoice(document["cb"]))
        _check_draft(db, ctx[2], {**payload, "cb": document["cb"]}, None)
    elif state["packing"] == "draft":
        action = "draft"
        if state["saved_packing"]:
            _require(row["saved_hash"] == cmd.sha256)
        body = Command(
            **cmd.model_dump(
                exclude={"sha256", "delivery_rub", "lift_rub", "courier_id"}
            ),
            action=action,
            cb=document["cb"],
            packs="",
        )
        payload = _payload(db, body, ctx, document=document)
    else:
        action = "packing"
        _require(
            not cmd.model_fields_set.intersection({"day", "phone", "address"}), 422
        )
        payload = {"number": row["number"], "ver": meta["ver"], "cid": meta["cid"]}
    job = _enqueue(
        db, cmd.request_id, s.id, key, cmd.revision, fingerprint, action, payload
    )
    db.execute(
        """INSERT INTO exchange_packing022(job_id,sha256,cb,packs,content) VALUES(%s,%s,%s,%s,%s)""",
        (cmd.request_id, cmd.sha256, document["cb"], document["packs"], content),
    )
    return job


@router.post("/exchange/{key}", status_code=202)
def submit(key: str, body: Command, s: User):
    db = s.db
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    ctx = _context(s, key, lock=True)
    fingerprint = _digest([s.id, key, body.model_dump(mode="json")])
    prev = db.execute(
        f"SELECT {PUBLIC},fingerprint FROM exchange_jobs021 WHERE id=%s",
        (body.request_id,),
    ).fetchone()
    if prev:
        _require(prev.pop("fingerprint") == fingerprint)
        return prev
    payload = _payload(db, body, ctx)
    job = _enqueue(
        db, body.request_id, s.id, key, body.revision, fingerprint, body.action, payload
    )
    if body.action == "cancel":
        reason = {
            "client": "Клиент отказался",
            "market": "Отмена на площадке",
            "mistake": "Ошибка оформления",
            "other": "Другое",
        }[payload["reason"]]
        # The old update route ignores ver. Never overwrite a courier's handover.
        job = db.execute(
            f"""UPDATE exchange_jobs021 SET state='verifying',posting=%s,
            detail=%s
            WHERE id=%s RETURNING {PUBLIC}""",
            (
                payload["number"],
                f"Запрос на отмену · {reason}. Подтвердите отмену в Доставке. До сверки рейс действует.",
                body.request_id,
            ),
        ).fetchone()
    return job


class Stop(BaseModel, extra="forbid"):
    job_id: UUID
    confirmed: StrictBool


@router.post("/exchange/{key}/withdraw")
def withdraw(key: str, body: Stop, s: User):
    _require(routes025.enabled() and body.confirmed, 422)
    s.db.execute("SELECT pg_advisory_xact_lock(27012102)")
    _source(s, key, False)
    result = s.db.execute(
        f"""UPDATE exchange_jobs021 SET state='rejected',updated_at=now(),
        detail='Запрос отозван. Внешней записи не было.',payload='{{}}'
        WHERE target=%s AND id=%s AND (actor_id=%s OR %s) AND
        ((action='cancel' AND state='verifying') OR
        (state='queued' AND action IN ('dispatch','auto','reschedule','tariff','unassign','assign')))
        RETURNING {PUBLIC}""",
        (key, body.job_id, s.id, bool(s.roles.intersection(LEADS))),
    ).fetchone()
    _require(result)
    return result


def _enqueue(db, request_id, actor_id, key, revision, fingerprint, action, payload):
    return db.execute(
        f"""INSERT INTO exchange_jobs021(id,actor_id,target,revision,fingerprint,action,
          state,detail,payload) VALUES(%s,%s,%s,%s,%s,%s,'queued','Ожидает отправки.',%s)
          RETURNING {PUBLIC}""",
        (
            request_id,
            actor_id,
            key,
            revision,
            fingerprint,
            action,
            Jsonb(payload),
        ),
    ).fetchone()


def _actor(db, uid):
    _require(
        db.execute(
            "SELECT id FROM staff WHERE id=%s AND active AND NOT must_change_password FOR SHARE",
            (uid,),
        ).fetchone(),
        403,
    )
    roles = {
        r["role"]
        for r in db.execute(
            "SELECT role FROM staff_roles WHERE staff_id=%s FOR SHARE", (uid,)
        )
    }
    return Session(db, uid, roles, [])


def claim(db):
    if os.getenv("CRM_EXCHANGE_021") != "1":
        return None
    job = db.execute("""SELECT * FROM exchange_jobs021 WHERE state='queued'
             ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
    if not job:
        return None
    uid, action, data = job["id"], job["action"], dict(job["payload"])
    try:
        _require(datetime.now(UTC) - job["created_at"] < timedelta(minutes=3))
        user = _actor(db, job["actor_id"])
        state, row, board, meta = _context(user, job["target"], lock=True, own=uid)
        _require(state["revision"] == job["revision"])
        document = packing022.load(db, uid)
        if document:
            _require(
                state["packing"]
                == {"draft": "draft", "packing": "attach", "dispatch": "dispatch"}.get(
                    action
                )
            )
            _require(
                hashlib.sha256(document["content"]).hexdigest() == document["sha256"]
            )
            _validate_invoice(db, row, document, uid)
        if action == "packing":
            _require(
                document
                and data
                == {"number": row["number"], "ver": meta["ver"], "cid": meta["cid"]}
            )
        else:
            _require(action in state["actions"])
        if action == "dispatch":
            _require(
                document
                and data["number"] == row["number"]
                and data["target"] in {"auto", *(c["id"] for c in state["couriers"])}
            )
            _require(data["invoice"] == _invoice(document["cb"]))
            routes025.day(data["day"])
            _check_draft(db, board, {**data, "cb": document["cb"]}, uid)
        if action in routes025.EDIT:
            _require(
                data["number"] == row["number"]
                and data["ver"] == meta["ver"]
                and data["cid"] == meta["cid"]
            )
            if action == "reschedule":
                routes025.day(data["day"])
        if action == "draft":
            _check_draft(db, board, data, uid)
            data.pop("invoice")
        if action == "assign":
            _require(
                data["number"] == row["number"]
                and data["ver"] == meta["ver"]
                and data["cid"] == meta["cid"]
                and data["target"] in {c["id"] for c in state["couriers"]}
            )
    except HTTPException:
        db.execute(
            """UPDATE exchange_jobs021 SET state='conflict',detail='Данные или права изменились. Обновите заказ.',
            payload='{}',updated_at=now() WHERE id=%s""",
            (uid,),
        )
        return None
    db.execute(
        """UPDATE exchange_jobs021 SET state='sending',detail='Запрос отправляется.',
         updated_at=now(),payload=payload-'address'-'phone' WHERE id=%s""",
        (uid,),
    )
    job = {"id": uid, "action": action, "row": row, "payload": data}
    if document:
        job["packing"] = document
    return job


def finish(db, job_id, state, detail, posting, assigned=None):
    _require(state in ("review", "conflict", "rejected", "verifying", "confirmed"))
    if assigned:
        db.execute(
            """UPDATE exchange_jobs021 SET payload=jsonb_set(payload,'{target}',to_jsonb(%s::text))
            WHERE id=%s AND action IN ('auto','dispatch') AND state='sending' AND payload->>'target'='auto'""",
            (assigned, job_id),
        )
    result = db.execute(
        """UPDATE exchange_jobs021 SET state=%s,detail=%s,posting=%s,updated_at=now()
        WHERE id=%s AND state='sending' AND (CASE WHEN action IN ('draft','assign','packing','dispatch','auto','reschedule','tariff','unassign')
        THEN %s::text<>'confirmed' ELSE %s::text<>'verifying' END)""",
        (state, detail, posting, job_id, state, state),
    )
    _require(result.rowcount == 1)


def _confirmed(job, source):
    num = job["posting"]
    matches = [r for r in source["rows"] if r.get("delivery") and r["number"] == num]
    if len(matches) != 1:
        return False
    row = matches[0]
    meta = source.get("exchange_versions", {}).get(num, {})
    payload = job["payload"]
    if job["action"] in routes025.EDIT | {"cancel", "dispatch"}:
        return routes025.confirmed(job, row, meta)
    if job["action"] == "draft":
        return (
            row["channel"] == "Дилеры"
            and meta.get("ref") == payload["reference"]
            and meta.get("cid") == ""
            and row.get("driver") == "Не назначен"
            and _invoice(row.get("cb")) == payload["invoice"]
        )
    return (
        row["id"] == job["target"]
        and meta.get("cid")
        == (payload["cid"] if job["action"] == "packing" else payload["target"])
        and meta.get("ver", "").isdecimal()
        and int(meta["ver"]) > int(payload["ver"])
    )


def reconcile(db):
    db.execute("""UPDATE exchange_jobs021 SET state='review',updated_at=now(),
        detail='Ответ не подтверждён. Сверьте результат в исходной программе. Повтора не будет.'
        WHERE (state='sending' AND updated_at<now()-interval '5 minutes')
           OR (state='verifying' AND action<>'cancel' AND updated_at<now()-interval '35 minutes')""")
    pending = db.execute(
        "SELECT * FROM exchange_jobs021 WHERE state='verifying' FOR UPDATE SKIP LOCKED"
    ).fetchall()
    if not pending:
        return
    rec = db.execute("SELECT data FROM company_sources020 WHERE singleton").fetchone()
    if not rec or not _fresh(rec["data"].get("sheetsAt")):
        return
    for job in pending:
        if job["action"] == "cancel" and any(
            r["id"] == job["target"] and r.get("status") == "Доставлен"
            for r in rec["data"]["rows"]
        ):
            db.execute(
                "UPDATE exchange_jobs021 SET state='conflict',detail='Заказ уже доставлен. Отмена не выполнена.',updated_at=now() WHERE id=%s",
                (job["id"],),
            )
            continue
        if _confirmed(job, rec["data"]) and packing022.confirmed(db, job, rec["data"]):
            db.execute(
                """UPDATE exchange_jobs021 SET state='confirmed',updated_at=now(),
                detail='Подтверждено по данным доставки.' WHERE id=%s""",
                (job["id"],),
            )
