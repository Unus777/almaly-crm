"""Native internal CRM delivery & Web Push for MaxBot (replaces legacy createRow/updateRow/remind)."""

from datetime import UTC, datetime
import hashlib
import json
import logging
import os
from uuid import UUID

from psycopg.types.json import Jsonb

from api import max_ingest, push
from scripts.access019 import DRIVER
from scripts.company_read import coords, date, identifier
from scripts import logistics024
from scripts.max_pdf import cb_same, packs_str, row_total

LOG = logging.getLogger("max_delivery")
PREFIX = "maxbot:"


def initialize(db):
    max_ingest.initialize(db)
    db.execute("""CREATE TABLE IF NOT EXISTS crm.max_bot_deliveries (
        channel text NOT NULL,
        number text NOT NULL,
        board_key text NOT NULL,
        cb text NOT NULL DEFAULT '',
        source text NOT NULL DEFAULT 'ozon_almaly',
        driver text NOT NULL DEFAULT 'Рашад',
        status text NOT NULL DEFAULT 'Новый',
        address text NOT NULL DEFAULT '',
        lat double precision,
        lon double precision,
        phone text NOT NULL DEFAULT '',
        ext text NOT NULL DEFAULT '',
        packs text NOT NULL DEFAULT '',
        weight double precision,
        customer text NOT NULL DEFAULT '',
        unload text NOT NULL DEFAULT 'Нет',
        delivery_fee double precision NOT NULL DEFAULT 0,
        lift_fee double precision NOT NULL DEFAULT 0,
        window_text text NOT NULL DEFAULT '',
        address_comment text NOT NULL DEFAULT '',
        note text NOT NULL DEFAULT '',
        fbs boolean NOT NULL DEFAULT false,
        updated_at timestamptz NOT NULL DEFAULT now(),
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (channel, number))""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.max_bot_state (
        key text PRIMARY KEY,
        value jsonb NOT NULL DEFAULT '{}'::jsonb,
        updated_at timestamptz NOT NULL DEFAULT now())""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.max_bot_updlog (
        id bigserial PRIMARY KEY,
        entry jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""")


def _tables_exist(db) -> bool:
    rec = db.execute("SELECT to_regclass('crm.max_bot_deliveries') AS reg").fetchone()
    return bool(rec and rec["reg"])


def _courier_uid(db, driver_name: str):
    if not driver_name:
        return None
    subjects = [k for k, v in DRIVER.items() if v == driver_name]
    if not subjects:
        return None
    rec = db.execute(
        """SELECT s.id FROM staff s JOIN staff_roles t ON t.staff_id=s.id
           WHERE s.active AND t.role='courier' AND s.identity_subject=ANY(%s::text[])
           LIMIT 1""",
        (subjects,),
    ).fetchone()
    return rec["id"] if rec else None


def _ensure_logistics_order(db, row: dict):
    """Ensure crm.logistics_orders024 has a mapping for board_key (FK for courier_state026)."""
    if not db.execute("SELECT to_regclass('crm.logistics_orders024') AS reg").fetchone()["reg"]:
        return
    logistics024.reconcile(db, {"rows": [row]})


def _board_load(db, *, lock: bool = False) -> dict:
    rec = db.execute(
        "SELECT data FROM crm.company_sources020 WHERE singleton" + (" FOR UPDATE" if lock else "")
    ).fetchone()
    if rec and isinstance(rec["data"], dict):
        return rec["data"]
    return {
        "rows": [],
        "sheetsAt": datetime.now(UTC).isoformat(),
        "ozonAt": datetime.now(UTC).isoformat(),
        "marketAt": datetime.now(UTC).isoformat(),
        "exchange_versions": {},
    }


def _board_save(db, board: dict):
    db.execute(
        """INSERT INTO crm.company_sources020(singleton, data) VALUES(true, %s)
           ON CONFLICT(singleton) DO UPDATE SET data=excluded.data, updated_at=now()""",
        (Jsonb(board),),
    )


def _native_row(d: dict) -> dict:
    """Create a clean courier-safe board row when marketplace sync hasn't added it yet."""
    is_fbs = bool(d["fbs"])
    status = d["status"]
    return {
        "id": d["board_key"],
        "channel": d["channel"],
        "number": d["number"],
        "cb": d["cb"],
        "source": d["source"],
        "delivery": not is_fbs,
        "fbs": is_fbs,
        "nativeDelivery": not is_fbs,
        "driver": "" if is_fbs else d["driver"],
        "status": status,
        "active": status not in ("Отменён", "Доставлен"),
        "address": d["address"],
        "lat": d["lat"],
        "lon": d["lon"],
        "phone": d["phone"],
        "packs": d["packs"],
        "weight": d["weight"],
        "customer": d["customer"],
        "doc": None,
    }


def _closed(row):
    return (
        row.get("active") is False
        or str(row.get("market") or "").lower() in max_ingest.DONE
        or str(row.get("status") or "").lower() in max_ingest.DONE | max_ingest.CLOSED_RU
        or bool((row.get("trip024") or {}).get("closedAt"))
    )


def apply_deliveries(db, data: dict):
    """Overlay native CRM deliveries onto a board snapshot (called by max_ingest.apply)."""
    if not _tables_exist(db):
        return
    rows = data.setdefault("rows", [])
    versions = data.setdefault("exchange_versions", {})
    by_key = {(r.get("channel"), str(r.get("number", "")).strip()): r for r in rows}

    for d in db.execute(
        """SELECT d.*, p.parsed->'items' AS items FROM crm.max_bot_deliveries d
           LEFT JOIN crm.max_bot_pdfs p USING(channel, number)"""
    ):
        pair = (d["channel"], d["number"])
        row = by_key.get(pair)
        if row is None:
            row = _native_row(d)
            rows.append(row)
            by_key[pair] = row
        meta = versions.get(d["number"]) or {}
        if _closed(row) or row.get("fbs") or meta.get("blocked"):
            continue
        # A legacy assignment remains authoritative, even if MAX replays a PDF.
        if not (row.get("nativeDelivery") or meta.get("native")) and (
            row.get("delivery") or row.get("driver") or meta.get("cid")
        ):
            continue
        if d["fbs"]:
            row["fbs"] = True
            row["delivery"] = False
            row["driver"] = ""
            if d["cb"]:
                row["cb"] = d["cb"]
            continue

        row["delivery"] = True
        row["fbs"] = False
        row["nativeDelivery"] = True
        max_ingest._native_route(row)
        if d["cb"]:
            row["cb"] = d["cb"]
        if d["driver"]:
            row["driver"] = d["driver"]
        if d["address"] and not row.get("address"):
            row["address"] = d["address"]
        if not row.get("pt") and row.get("address") == d["address"]:
            row["pt"] = coords(d["lat"], d["lon"])
        if not row.get("window"):
            row["window"] = d["window_text"]
        if not row.get("day"):
            row["day"] = date(row["window"])
        if not row.get("items") and isinstance(d["items"], list):
            row["items"] = [
                {"offer": it["offer"], "qty": it["qty"]}
                for it in d["items"] if isinstance(it, dict) and isinstance(it.get("offer"), str)
                and isinstance(it.get("qty"), int) and it["qty"] > 0
            ]
        if d["lat"] is not None and row.get("lat") is None:
            row["lat"] = d["lat"]
        if d["lon"] is not None and row.get("lon") is None:
            row["lon"] = d["lon"]
        if d["phone"] and not row.get("phone"):
            row["phone"] = d["phone"]
        if d["packs"]:
            row["packs"] = d["packs"]
        if d["weight"] is not None and not row.get("weight"):
            row["weight"] = d["weight"]
        if d["customer"] and not row.get("customer"):
            row["customer"] = d["customer"]
        if d["customer"] and not row.get("name"):
            row["name"] = d["customer"]

        cur_status = str(row.get("status") or "")
        if d["status"] == "Отменён" and cur_status != "Доставлен":
            row["status"] = "Отменён"
            row["active"] = False
            row["market"] = "cancelled"
        elif d["status"] == "Доставлен":
            row["status"] = "Доставлен"
            row["active"] = False
        elif cur_status not in ("Отменён", "Доставлен", "Согласован"):
            row["status"] = d["status"]
            row["active"] = True

        # Safe courier-only trip metadata (ZERO store financials)
        trip = dict(row.get("trip024") or {})
        if d["unload"]:
            trip["unload"] = d["unload"]
        if d["ext"]:
            trip["ext"] = d["ext"]
        instr = "\n".join(x for x in (d["address_comment"], d["note"]) if x).strip()
        if instr:
            trip["instruction"] = instr[:1500]
        if trip:
            row["trip024"] = trip

        if not meta or meta.get("native"):
            versions[d["number"]] = {
                "cid": f"native:{row['driver']}" if row.get("driver") else "",
                "ver": meta.get("ver", "1"),
                "blocked": False,
                "native": True,
            }


def get_delivery(db, channel: str, number: str) -> dict | None:
    if not _tables_exist(db):
        return None
    rec = db.execute(
        "SELECT * FROM crm.max_bot_deliveries WHERE channel=%s AND number=%s",
        (channel, number),
    ).fetchone()
    if not rec:
        return None
    out = dict(rec)
    if db.execute("SELECT to_regclass('crm.courier_state026') AS reg").fetchone()["reg"]:
        st = db.execute(
            "SELECT stage FROM crm.courier_state026 WHERE board_key=%s",
            (rec["board_key"],),
        ).fetchone()
        if st and st["stage"] == "delivered":
            out["status"] = "Доставлен"
    return out


def find_by_cb(db, cb_forms: list[str]) -> list[dict]:
    if not cb_forms or not _tables_exist(db):
        return []
    return list(
        db.execute(
            "SELECT * FROM crm.max_bot_deliveries WHERE cb = ANY(%s::text[])",
            (cb_forms,),
        ).fetchall()
    )


def _store_pdf(db, *, channel: str, number: str, cb: str, name: str, blob: bytes, parsed: dict, source: str, replace: bool):
    sha = hashlib.sha256(blob).hexdigest()
    stamp = PREFIX + datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    fname = (name or "").strip() or f"{cb or 'cb'}-{sha[:8]}.pdf"
    db.execute(
        """INSERT INTO crm.max_bot_pdfs(channel,number,cb,name,doc_at,sha256,data,parsed,replace,source)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(channel,number) DO UPDATE SET cb=excluded.cb, name=excluded.name,
             doc_at=excluded.doc_at, sha256=excluded.sha256, data=excluded.data,
             parsed=excluded.parsed, replace=excluded.replace, source=excluded.source,
             received_at=now() WHERE crm.max_bot_pdfs.sha256<>excluded.sha256""",
        (channel, number, cb, fname, stamp, sha, blob, Jsonb(parsed or {}), replace, source),
    )
    return fname, stamp, sha


def accept_cb(
    db,
    *,
    payload: dict,
    pdf_bytes: bytes | None,
    file_name: str,
    parsed_items: list[dict],
    default_courier: str = "Рашад",
    replace: bool = False,
) -> dict:
    """Attach PDF ЦБ directly in CRM and create native internal delivery + Web Push (non-FBS)."""
    from api import courier_pool

    initialize(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (max_ingest.LOCK,))
    if courier_pool.enabled():
        db.execute("SELECT pg_advisory_xact_lock(27012102)")
    d = payload["data"]
    fbs = bool(payload["excluded"])
    channel = d["channel"]
    number = d["number"]
    cb = d["cb"]
    board_key = identifier(channel, number)

    existing = db.execute(
        "SELECT * FROM crm.max_bot_deliveries WHERE channel=%s AND number=%s FOR UPDATE",
        (channel, number),
    ).fetchone()
    if existing and existing["cb"] and not cb_same(existing["cb"], cb) and not replace:
        return {"ok": False, "conflict": existing["cb"]}

    board = _board_load(db, lock=True)
    legacy = False
    if courier_pool.enabled():
        old, ambiguous = max_ingest._match(board["rows"], channel, number)
        if (d["source"] not in ("ozon_almaly", "ym_remi") or ambiguous
                or not pdf_bytes or (old and _closed(old)) or (existing and _closed(existing))
                or max_ingest._pool_conflict(db, board["rows"], channel, number, cb)):
            return {"ok": False}
        if old and logistics024.invoice(old.get("cb")) and not cb_same(old["cb"], cb) and not replace:
            return {"ok": False, "conflict": old["cb"]}
        legacy = old and old.get("delivery") and not old.get("nativeDelivery")
        if legacy and old.get("doc") and not replace and max_ingest._stored(db, old) != hashlib.sha256(pdf_bytes).hexdigest():
            return {"ok": False}

    if pdf_bytes:
        _store_pdf(
            db,
            channel=channel,
            number=number,
            cb=cb,
            name=file_name,
            blob=pdf_bytes,
            parsed={"cb": cb, "items": parsed_items},
            source=d["source"],
            replace=replace or bool(existing),
        )

    if legacy:
        # A second native delivery here would reappear as free if a sheet row goes missing.
        if not old.get("cb") or old["cb"] == number:
            old["cb"] = cb
        max_ingest.apply(db, board)
        _ensure_logistics_order(db, old)
        _board_save(db, board)
        max_ingest._sync(db, board, old)
        return {"ok": True, "board_key": old["id"], "fbs": fbs, "already": True, "pushed": False}

    driver = "" if fbs or courier_pool.enabled() else default_courier
    status = existing["status"] if existing else "Новый"
    db.execute(
        """INSERT INTO crm.max_bot_deliveries(
               channel, number, board_key, cb, source, driver, status,
               address, lat, lon, phone, ext, packs, weight, customer,
               unload, delivery_fee, lift_fee, window_text, address_comment, fbs)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (channel, number) DO UPDATE SET
               cb=excluded.cb, source=excluded.source,
               driver=CASE WHEN excluded.fbs THEN '' ELSE COALESCE(NULLIF(crm.max_bot_deliveries.driver,''), excluded.driver) END,
               address=COALESCE(NULLIF(excluded.address,''), crm.max_bot_deliveries.address),
               lat=COALESCE(excluded.lat, crm.max_bot_deliveries.lat),
               lon=COALESCE(excluded.lon, crm.max_bot_deliveries.lon),
               phone=COALESCE(NULLIF(excluded.phone,''), crm.max_bot_deliveries.phone),
               ext=COALESCE(NULLIF(excluded.ext,''), crm.max_bot_deliveries.ext),
               packs=COALESCE(NULLIF(excluded.packs,''), crm.max_bot_deliveries.packs),
               weight=COALESCE(excluded.weight, crm.max_bot_deliveries.weight),
               customer=COALESCE(NULLIF(excluded.customer,''), crm.max_bot_deliveries.customer),
               unload=excluded.unload, delivery_fee=excluded.delivery_fee, lift_fee=excluded.lift_fee,
               window_text=excluded.window_text, address_comment=excluded.address_comment,
               fbs=excluded.fbs, updated_at=now()""",
        (
            channel, number, board_key, cb, d["source"], driver, status,
            d["address"], d["lat"], d["lon"], d["phone"], d["ext"], d["packs"],
            d["weight"], d["customer"], d["unload"], d["delivery_fee"], d["lift_fee"],
            d["window_text"], d["address_comment"], fbs,
        ),
    )

    max_ingest.apply(db, board)
    row = next((r for r in board["rows"] if r["channel"] == channel and str(r["number"]).strip() == number), None)
    if row:
        _ensure_logistics_order(db, row)
        _board_save(db, board)
        max_ingest._sync(db, board, row)

    pushed = False
    if not fbs and row and not courier_pool.enabled():
        from api import courier026

        if courier026.enabled():
            before_n = db.execute(
                "SELECT count(*) AS n FROM notifications WHERE entity_id=%s AND kind='courier.assigned'",
                (UUID(row["id"]),),
            ).fetchone()["n"]
            courier026.refresh(db, board, initial=False)
            after_n = db.execute(
                "SELECT count(*) AS n FROM notifications WHERE entity_id=%s AND kind='courier.assigned'",
                (UUID(row["id"]),),
            ).fetchone()["n"]
            pushed = after_n > before_n
        else:
            # Even if CRM_COURIER_026 flag is off, still notify assigned courier via push.notify
            uid = _courier_uid(db, driver)
            if uid:
                push.notify(
                    db,
                    "courier.assigned",
                    f"Вам назначен рейс {number} ({cb}). Откройте «Мои рейсы».",
                    "routes",
                    UUID(row["id"]),
                    recipient=uid,
                    queue_devices=True,
                )
                pushed = True

    return {
        "ok": True,
        "board_key": row["id"] if row else board_key,
        "fbs": fbs,
        "already": bool(existing and cb_same(existing["cb"], cb)),
        "pushed": pushed,
    }


def update_cb(
    db,
    *,
    channel: str,
    number: str,
    cb: str,
    pdf_bytes: bytes,
    file_name: str,
    parsed_items: list[dict],
    diff_head: str,
    diff_detail: str,
    stamp_text: str,
    source: str = "ozon_almaly",
) -> dict:
    """Apply modified/corrected ЦБ to internal CRM delivery + send courier-safe Web Push."""
    from api import courier_pool

    initialize(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (max_ingest.LOCK,))
    if courier_pool.enabled():
        db.execute("SELECT pg_advisory_xact_lock(27012102)")
    rec = get_delivery(db, channel, number)
    if not rec:
        return {"status": "missing"}
    if rec["status"] == "Отменён":
        return {"status": "cancelled"}
    if rec["status"] == "Доставлен":
        return {"status": "delivered"}

    board = _board_load(db, lock=True)
    if courier_pool.enabled():
        conflict = max_ingest._pool_conflict(db, board["rows"], channel, number, cb)
        if conflict:
            return {"status": conflict}

    new_packs = packs_str(parsed_items)
    new_total = sum(int(x["qty"]) for x in parsed_items)
    cur_total = row_total(rec.get("packs"))
    note_line = f"Изменение {cb} ({stamp_text}): {diff_head}."
    old_note = (rec.get("note") or "").strip()
    updated_note = f"{old_note}\n{note_line}".strip() if old_note else note_line

    _store_pdf(
        db,
        channel=channel,
        number=number,
        cb=cb,
        name=file_name,
        blob=pdf_bytes,
        parsed={"cb": cb, "items": parsed_items},
        source=source,
        replace=True,
    )
    db.execute(
        """UPDATE crm.max_bot_deliveries
           SET packs=%s, note=%s, updated_at=now()
           WHERE channel=%s AND number=%s""",
        (new_packs, updated_note, channel, number),
    )

    max_ingest.apply(db, board)
    row = next((r for r in board["rows"] if r["channel"] == channel and str(r["number"]).strip() == number), None)
    if row:
        _ensure_logistics_order(db, row)
        _board_save(db, board)
        max_ingest._sync(db, board, row)

    pushed = False
    if row and not rec["fbs"] and cur_total != new_total and not courier_pool.enabled():
        uid = _courier_uid(db, rec["driver"])
        if uid:
            msg = f"Изменение {cb}: {diff_head}" + (f" [{diff_detail}]" if diff_detail else "")
            push.notify(
                db,
                "courier.changed",
                msg,
                "routes",
                UUID(rec["board_key"]),
                recipient=uid,
                queue_devices=True,
            )
            pushed = True

    return {
        "status": "updated",
        "already_manual": cur_total == new_total,
        "pushed": pushed,
        "row_total": cur_total,
    }


def cancel_order(db, *, channel: str, number: str, cb: str = "", reason: str = "") -> dict:
    """Mark order cancelled in CRM delivery, cancel warehouse job, retire courier trip + send Web Push."""
    from api import courier_pool

    initialize(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (max_ingest.LOCK,))
    rec = get_delivery(db, channel, number)
    if rec and rec["status"] == "Доставлен":
        return {"status": "delivered"}
    db.execute(
        """INSERT INTO crm.max_bot_events(channel, number, event, reason, occurred_at)
           VALUES (%s, %s, 'cancelled', %s, %s)
           ON CONFLICT (channel, number) DO UPDATE SET
             event='cancelled', reason=excluded.reason, occurred_at=excluded.occurred_at, received_at=now()""",
        (channel, number, reason[:500], datetime.now(UTC).isoformat()),
    )
    already_cancelled = bool(rec and rec["status"] == "Отменён")
    if rec and not already_cancelled:
        db.execute(
            "UPDATE crm.max_bot_deliveries SET status='Отменён', updated_at=now() WHERE channel=%s AND number=%s",
            (channel, number),
        )
    board = _board_load(db, lock=True)
    max_ingest.apply(db, board)
    row = next((r for r in board["rows"] if r["channel"] == channel and str(r["number"]).strip() == number), None)
    if row:
        _board_save(db, board)
        from api import courier026, warehouse027

        warehouse027.sync_marketplace_warehouse(db, {"rows": [row]}, initial=False)
        if courier026.enabled():
            courier026.refresh(db, board, initial=False)

    pushed = False
    if rec and not rec["fbs"] and not already_cancelled and not courier_pool.enabled():
        uid = _courier_uid(db, rec["driver"])
        if uid:
            label = f"{number} ({cb or rec['cb']})" if (cb or rec["cb"]) else number
            push.notify(
                db,
                "courier.cancelled",
                f"❌ Заказ {label} отменён, не везти",
                "routes",
                UUID(rec["board_key"]),
                recipient=uid,
                queue_devices=True,
            )
            pushed = True

    return {
        "status": "already_cancelled" if already_cancelled else ("cancelled" if rec else "recorded"),
        "pushed": pushed,
    }


def record_return(db, *, channel: str, number: str, partial: bool = False, reason: str = "") -> dict:
    """Record marketplace return event in CRM (does not alter delivered trip)."""
    initialize(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (max_ingest.LOCK,))
    ev = "partially_returned" if partial else "returned"
    db.execute(
        """INSERT INTO crm.max_bot_events(channel, number, event, reason, occurred_at)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (channel, number) DO UPDATE SET
             event=excluded.event, reason=excluded.reason, occurred_at=excluded.occurred_at, received_at=now()""",
        (channel, number, ev, reason[:500], datetime.now(UTC).isoformat()),
    )
    board = _board_load(db, lock=True)
    max_ingest.apply(db, board)
    row = next((r for r in board["rows"] if r["channel"] == channel and str(r["number"]).strip() == number), None)
    if row:
        _board_save(db, board)
        max_ingest._sync(db, board, row)
    return {"status": "recorded", "event": ev}
