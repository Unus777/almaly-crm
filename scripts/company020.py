"""Unified CRM entry points. Only the Mac launcher provisions local users."""

import json
import logging
import os
import socket
import subprocess
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import uvicorn
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api.access import connect
from scripts import company, live_sources, market020
from scripts.bootstrap020 import archive_closed_points, bootstrap, import_clients
from scripts.company_read import compile_view
from scripts.local import ROOT, Cluster

HOME = ROOT / ".local" / "company-020"
HOST = "127.0.0.1"
PORT = 8820
INTERVAL = 60
MAX_AGE = timedelta(minutes=15)
LOG = logging.getLogger("company020")
READ_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    OSError,
    httpx.HTTPError,
)
SYNC_ERRORS = (*READ_ERRORS, psycopg.Error)


def local_dsn():
    return make_conninfo(
        host=str(HOME / "socket"), port=5432, user="crm_local", dbname="postgres"
    )


def _stamp(value):
    stamp = datetime.fromisoformat(value.replace(" UTC", "+00:00"))
    if stamp.tzinfo is None or stamp > datetime.now(UTC) + timedelta(minutes=1):
        raise ValueError("Invalid source timestamp")
    return stamp


def _read(name, directory=None):
    result = json.loads(
        ((directory or live_sources.PRIVATE) / name).read_text(encoding="utf-8")
    )
    _stamp(result["asof"])
    return result


def snapshot(directory=None):
    sheets = _read("sheets.json", directory)
    ozon = _read("ozon.json", directory)
    market = _read("market.json", directory)
    if not all(
        isinstance(sheets[k], list) and sheets[k]
        for k in ("delivery", "portal", "clients")
    ):
        raise ValueError("Missing sheet rows")
    if not ozon["orders"] or not isinstance(market["orders"], list):
        raise ValueError("Missing postings")
    data = compile_view(sheets, ozon)
    ym = market020.market_rows(sheets, market)
    data["rows"].extend(ym)
    data["marketAt"] = market["asof"]
    data["conflicts"] += sum(bool(row.get("different")) for row in ym)
    data["matches"] += sum(
        bool(row.get("delivery") and row.get("market")) for row in ym
    )
    for k in ("clients", "books", "month", "tasks", "stock", "warehouse"):
        data[k] = sheets[k]
    if "exchange_versions" in sheets:
        data["exchange_versions"] = sheets["exchange_versions"]
    if os.getenv("CRM_REPORTS_021") == "1":
        data["books"] = {
            k: v for k, v in data["books"].items() if k not in ("lyublino", "yauza")
        }
    if not data["rows"] or len({r["id"] for r in data["rows"]}) != len(data["rows"]):
        raise ValueError("Invalid board")
    from scripts import economy036, logistics024

    logistics024.project(data, sheets, ozon)
    economy036.project(data, ozon, market)
    options = {
        (ch, r["number"]): r["route025"]
        for ch, feed in (("Ozon", ozon), ("Яндекс Маркет", market))
        for r in feed["orders"]
        if r.get("route025")
    }
    for row in data["rows"]:
        extra = options.get((row["channel"], row["number"]))
        if (
            extra
            and row.get("active")
            and not row.get("delivery")
            and not row.get("fbs")
        ):
            row["route025"] = extra
    # Courier terms of marketplace deliveries created from a packing list: the
    # route options (unloading, delivery and lift price) are otherwise dropped
    # once the row becomes a delivery. Sheet values always win.
    for row in data["rows"]:
        if row.get("channel") != "Ozon" or not row.get("delivery") or row.get("fbs"):
            continue
        extra = options.get(("Ozon", row["number"]))
        if not extra:
            continue
        trip = dict(row.get("trip024") or {})
        changed = False
        if not str(trip.get("unload") or "").strip() and extra.get("unload"):
            trip["unload"] = str(extra["unload"])[:80]
            changed = True
        for field, key in (("amount", "delivery_rub"), ("lift", "lift_rub")):
            if str(trip.get(field) or "").strip() in ("", "0") and extra.get(key):
                trip[field] = str(int(extra[key]))
                changed = True
        if changed:
            row["trip024"] = trip
    return sheets, data


def _install(db, first_run=False, *, directory=None):
    # Serialize the reader and startup. Both imports commit or roll back together.
    db.execute("SELECT pg_advisory_xact_lock(27012002)")
    db.execute("SELECT pg_advisory_xact_lock(27012102)")
    previous = db.execute(
        "SELECT data FROM crm.company_sources020 WHERE singleton"
    ).fetchone()
    old = previous["data"] if previous else {}
    sheets, data = snapshot() if directory is None else snapshot(directory)
    if any(
        _stamp(data[k]) < _stamp(old[k])
        for k in ("sheetsAt", "ozonAt", "marketAt")
        if old.get(k)
    ):
        raise ValueError("Source older than saved snapshot")
    from scripts import logistics024

    if db.execute("SELECT to_regclass('crm.logistics_orders024') AS reg").fetchone()[
        "reg"
    ]:
        logistics024.reconcile(db, data)
        from api import max_ingest

        max_ingest.apply(db, data)
        logistics024.pdfs(db, data)
    stats = {}
    if first_run and not old:
        stats = bootstrap(db, sheets, HOME)
    elif data["clients"] != old.get("clients"):
        stats = import_clients(db, sheets)
    if data != old:
        db.execute(
            """INSERT INTO crm.company_sources020(singleton,data) VALUES(true,%s)
          ON CONFLICT(singleton) DO UPDATE SET data=excluded.data,updated_at=now()""",
            (Jsonb(data),),
        )
    from api import courier026, warehouse027

    warehouse027.sync_marketplace_warehouse(db, data, initial=not old.get("rows"))
    if courier026.enabled():
        courier026.refresh(db, data, initial=not old.get("rows"))
    return {"rows": len(data["rows"]), **stats}


def initialize_local():
    """Initialize 020 without starting HTTP or invoking external endpoints."""
    from api.sources020 import initialize

    os.umask(0o077)
    for k in list(os.environ):
        if k.startswith(("CRM_", "PG", "VAPID")):
            del os.environ[k]
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if HOME.is_symlink() or HOME.stat().st_mode & 0o077:
        raise ValueError("Unsafe workspace permissions")
    for folder in (HOME / "pgdata", HOME / "socket"):
        if folder.is_symlink() or (folder.exists() and folder.stat().st_mode & 0o077):
            raise ValueError("Unsafe PostgreSQL folder")
    cluster = Cluster(HOME)
    if not subprocess.check_output(["pg_ctl", "--version"], text=True).startswith(
        "pg_ctl (PostgreSQL) 16."
    ):
        raise ValueError("PostgreSQL 16 required")
    cluster.start()
    cluster.migrate()
    os.environ["CRM_DATABASE_URL"] = local_dsn()
    os.environ["CRM_REPORTS_021"] = "1"
    with connect() as db:
        if db.info.server_version // 10000 != 16:
            raise ValueError("PostgreSQL 16 required")
        initialize(db)
        archive_closed_points(db)
        try:
            with db.transaction():
                return _install(db, first_run=True)
        except SYNC_ERRORS:
            previous = db.execute(
                "SELECT jsonb_array_length(data->'rows') AS n FROM crm.company_sources020 WHERE singleton"
            ).fetchone()
            if not previous or not previous["n"]:
                raise
            LOG.warning("Обновление недоступно. Сохранены предыдущие данные CRM.")
            return {"rows": previous["n"], "previous": True}


def _viewer_active():
    try:
        with socket.create_connection((HOST, 8818), timeout=1):
            return True
    except OSError:
        return False


def _refresh_file(name, fetch):
    try:
        if datetime.now(UTC) - _stamp(_read(name)["asof"]) < MAX_AGE:
            return
    except READ_ERRORS:
        pass
    try:
        fetch()
    except READ_ERRORS:
        LOG.warning("Нет обновления %s. Используется последний снимок.", name)


def sync_once():
    if os.environ.get("CRM_DATABASE_URL") != local_dsn():
        raise ValueError("Local polling only")
    if not _viewer_active():
        _refresh_file("ozon.json", live_sources.refresh_ozon)
    _refresh_file("market.json", market020.refresh_market)
    with connect() as db:
        return _install(db)


@contextmanager
def polling():
    """One reader per local process. Never schedule writes to external systems."""
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            try:
                sync_once()
            except SYNC_ERRORS:
                LOG.warning("Новый снимок не принят. Предыдущий снимок сохранён.")
            stop.wait(INTERVAL)

    thread = threading.Thread(target=worker, daemon=True, name="company-020-reader")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


def server():
    """uvicorn scripts.company020:server --factory on a preconfigured CRM database."""
    from api.sources020 import initialize

    if not os.environ.get("CRM_DATABASE_URL"):
        raise RuntimeError("CRM_DATABASE_URL required")
    with connect() as db:
        initialize(db)
        archive_closed_points(db)
    return company.create_app(unified=True, auto_sync=False)


def main():
    try:
        initialize_local()
        app = company.create_app(unified=True, auto_sync=True)
    except (*SYNC_ERRORS, RuntimeError, subprocess.SubprocessError):
        raise SystemExit(
            "Не удалось открыть CRM. Проверьте PostgreSQL 16 и локальные снимки 019/020."
        ) from None
    uvicorn.run(app, host=HOST, port=PORT, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
