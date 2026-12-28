"""Local role-scoped mirror. No CRM routes, no database, no integrations with writes."""

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from scripts import live_sources as source
from scripts.access019 import NAMES, project

BASE = source.PROJECT / "live"
COMPANY = source.DELIVERY / "pages/company"
if not COMPANY.is_dir():
    COMPANY = source.PROJECT / "unified"
PORT = 8818
ORIGIN = f"http://127.0.0.1:{PORT}"
KEY_FILE = source.PRIVATE / "Открыть заказы.html"
FINAL = {"доставлен", "отменён", "отменен", "delivered", "cancelled", "done", "cancel"}


def date(value):
    s = str(value or "").strip("' ")[:10]
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


def coords(lat, lon):
    try:
        x, y = [float(str(v).replace(",", ".")) for v in (lon, lat)]
    except ValueError:
        return None
    return [x, y] if abs(x) <= 180 and abs(y) <= 85 and (x or y) else None


def _point(order, address=""):
    """Do not put a manual delivery address at a different marketplace location."""
    pt = order.get("pt")
    if not isinstance(pt, list) or len(pt) != 2:
        return None
    if address:

        def compact(value):
            return re.sub(r"[\W_]", "", (value or "").casefold().replace("ё", "е"))

        saved, original = compact(address), compact(order.get("address"))
        if (
            not saved
            or not original
            or not (saved == original or original.endswith(saved) and len(saved) >= 10)
        ):
            return None
    return coords(pt[1], pt[0])


def identifier(channel, number):
    return hashlib.sha256(f"{channel}/{number}".encode()).hexdigest()[:32]


def compile_view(sheets, ozon):
    postings = {}
    orders = {}
    files = {}
    conflicts = 0
    for o in ozon["orders"]:
        num = o["number"]
        if not num or num in postings:
            raise ValueError("duplicate")
        postings[num] = o
    for o in ozon.get("history", []):
        if o["status"] not in ("delivered", "cancelled") or not o["number"]:
            raise ValueError("archive")
        # A current posting always supersedes the historical copy.
        postings.setdefault(o["number"], o)
    posting_count = len(postings)

    def add(channel, number, status, **fields):
        key = identifier(channel, number)
        if key in orders or not number:
            raise ValueError("duplicate")
        orders[key] = dict(
            id=key,
            channel=channel,
            number=number,
            status=status,
            active=(status or "").lower() not in FINAL,
            **fields,
        )

    for num, name, mime, at in sheets["docs"]:
        files.pop(num, None)
        if mime == "application/pdf":
            files[num] = {"name": name, "at": at}

    seen = set()
    for row in sheets["delivery"]:
        sent, cb, num, status, driver, day, addr, phone, packs, info, lat, lon, src = (
            row
        )
        num = str(num or "").strip()
        meta, window = {}, ""
        for line in (info or "").splitlines():
            if line.startswith("Время доставки: "):
                window = line.split(": ", 1)[1]
            if line.startswith("Ozon: "):
                try:
                    meta = json.loads(line[6:])
                except ValueError:
                    pass
        account = src or meta.get("src")
        if account and account not in ("dealer", "ozon_almaly"):
            continue
        if num.startswith("YM-"):
            continue
        if num in seen:
            raise ValueError("duplicate")
        seen.add(num)
        dealer = num.startswith("DL-") or account == "dealer"
        linked = {} if dealer else postings.pop(num, {})
        ch = (
            "Дилеры"
            if dealer
            else "Ozon"
            if linked or account == "ozon_almaly"
            else "Прочие"
        )
        if re.search(r"-R\d*$", num):
            ch = "Возвраты"
        market = linked.get("status", "")
        mismatch = bool(
            market
            and (
                (market == "delivered") != (status == "Доставлен")
                or (market == "cancelled") != (status in ("Отменён", "Отменен"))
            )
        )
        conflicts += int(mismatch)
        add(
            ch,
            num,
            status,
            driver=driver,
            delivery=True,
            day=date(day),
            cb=cb,
            created=date(sent) or date(linked.get("created")),
            pt=coords(lat, lon) or _point(linked, (addr or "").strip()),
            name=meta.get("customer") or linked.get("name"),
            phone=(phone or "").strip() or linked.get("phone") or "",
            address=(addr or "").strip() or linked.get("address"),
            packs=packs,
            market=market,
            different=mismatch,
            window=window or meta.get("window") or linked.get("window"),
            doc=files.get(num),
            items=linked.get("items") or meta.get("products") or [],
        )
    for num, o in postings.items():
        add(
            "Ozon",
            num,
            o["status"],
            created=date(o.get("created")),
            market=o["status"],
            items=o.get("items", []),
            name=o.get("name"),
            address=o.get("address"),
            phone=o.get("phone"),
            pt=_point(o),
            window=o.get("window"),
        )
    requests = []
    for row in sheets["portal"]:
        (
            no,
            received,
            status,
            submitted,
            customer,
            person,
            phone,
            city,
            method,
            addr,
            payment,
            ship,
            packs,
            area,
            items,
        ) = row
        if not no or no in requests:
            raise ValueError("duplicate")
        requests.append(no)
        add(
            "Заявки",
            str(no),
            status,
            created=date(received) or date(submitted),
            name=customer,
            person=person,
            phone=phone,
            address=addr or city,
            method=method,
            payment=payment,
            day=date(ship),
            packs=f"{packs} уп. · {area} м²",
            items=items,
        )
    return {
        "rows": list(orders.values()),
        "sheetsAt": sheets["asof"],
        "ozonAt": ozon["asof"],
        "matches": posting_count - len(postings),
        "conflicts": conflicts,
    }


def view():
    def read(name):
        return json.loads((source.PRIVATE / name).read_text())

    sheets = read("sheets.json")
    data = compile_view(sheets, read("ozon.json"))
    for k in ("books", "month", "tasks", "warehouse", "clients", "stock"):
        if k in sheets:
            data[k] = sheets[k]
    return data


def write_ticket(token, role="owner"):
    target = KEY_FILE
    if role != "owner":
        folder = source.PRIVATE / "Кабинеты"
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / (NAMES[role] + ".html")
    path = target.with_suffix(".tmp")
    with path.open("w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(
            '<meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            f'<meta http-equiv="refresh" content="0;url={ORIGIN}/#{token}">'
            "<title>Алмалы · Просмотр заказов</title>"
        )
    path.replace(target)


FAILURES = (ValueError, TypeError, KeyError, AttributeError, OSError, httpx.HTTPError)


class AutoRefresh:
    def __init__(self):
        self.guard = threading.Lock()
        self.last = None
        self.error = False

    def run(self, manual=False):
        if not self.guard.acquire(blocking=False):
            return False
        try:
            if self.last is not None and time.monotonic() - self.last < (
                60 if manual else 900
            ):
                return False
            self.last = time.monotonic()
            try:
                source.refresh_ozon()
            except FAILURES:
                self.error = True
                if manual:
                    raise
            else:
                self.error = False
            return True
        finally:
            self.guard.release()

    def loop(self, stop):
        while not stop.is_set():
            self.run()
            stop.wait(30)


def create_app(ticket, issue=None, staff_tickets=None, automatic=False):
    auto = AutoRefresh()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        stop = threading.Event()
        if automatic:
            threading.Thread(target=auto.loop, args=(stop,), daemon=True).start()
        try:
            yield
        finally:
            stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    lock = threading.Lock()
    sessions = {}
    tickets = {"owner": ticket, **(staff_tickets or {})}

    @app.middleware("http")
    async def private(req: Request, call_next):
        if (
            req.headers.get("host") != f"127.0.0.1:{PORT}"
            or req.headers.get("origin", ORIGIN) != ORIGIN
        ):
            return Response(status_code=403)
        if req.method != "GET":
            return Response(status_code=405)
        response = await call_next(req)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            }
        )
        return response

    def check(req):
        bearer = req.headers.get("Authorization", "").encode()
        with lock:
            for role, (token, until) in sessions.items():
                if time.monotonic() < until and secrets.compare_digest(
                    bearer, ("Bearer " + token).encode()
                ):
                    return role
        raise HTTPException(401)

    def scoped(req):
        role = check(req)
        requested = req.query_params.get("profile", role)
        if (role != "owner" and requested != role) or (
            requested != "owner" and requested not in NAMES
        ):
            raise HTTPException(403)
        snapshot = view()
        if auto.error:
            snapshot["ozonError"] = True
        if requested == "owner":
            return snapshot
        return project(snapshot, requested)

    @app.get("/enter")
    def enter(req: Request):
        raw = req.headers.get("X-Launch", "").encode()
        with lock:
            for role, saved in tickets.items():
                if saved and secrets.compare_digest(raw, saved.encode()):
                    new = secrets.token_urlsafe(32)
                    if issue:
                        if role == "owner":
                            issue(new)
                        else:
                            issue(new, role)
                    tickets[role] = new
                    session = secrets.token_urlsafe(32)
                    sessions[role] = (session, time.monotonic() + 8 * 3600)
                    return {"session": session}
        raise HTTPException(401)

    @app.get("/session")
    def alive(req: Request):
        role = check(req)
        return {
            "role": role,
            "profiles": NAMES if role == "owner" else {role: NAMES[role]},
        }

    @app.get("/lock")
    def logout(req: Request):
        with lock:
            # Revoke the supplied session only.
            auth = req.headers.get("Authorization", "").encode()
            for role, (token, _) in list(sessions.items()):
                if secrets.compare_digest(auth, ("Bearer " + token).encode()):
                    del sessions[role]
                    return Response(status_code=204)
        raise HTTPException(401)

    @app.get("/data")
    def data(req: Request):
        try:
            return scoped(req)
        except FAILURES:
            raise HTTPException(503, "snapshot_unavailable") from None

    @app.get("/refresh")
    def refresh(req: Request):
        if check(req) not in {"owner", "director", "operations", "yunus"}:
            raise HTTPException(403)
        try:
            if not auto.run(manual=True):
                raise HTTPException(429)
        except FAILURES:
            raise HTTPException(502, "source_unavailable") from None
        return data(req)

    @app.get("/pdf/{key}")
    def pdf(key: str, req: Request):
        row = next(
            (
                x
                for x in data(req)["rows"]
                if x["id"] == key and x.get("delivery") and x.get("doc")
            ),
            None,
        )
        if not row:
            raise HTTPException(404)
        try:
            doc = source.document(row["number"])
            blob = base64.b64decode(doc["data"], validate=True)
            if (
                doc.get("mime") != "application/pdf"
                or not blob.startswith(b"%PDF-")
                or len(blob) > 8 * 1024 * 1024
                or doc["name"] != row["doc"]["name"]
            ):
                raise ValueError
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
            httpx.HTTPError,
        ):
            raise HTTPException(502, "document_unavailable") from None
        return Response(
            blob,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="almaly.pdf"'},
        )

    @app.get("/")
    def index():
        return FileResponse(BASE / "index.html")

    @app.get("/{asset}")
    def assets(asset: str):
        if asset in ("read.js", "read.css"):
            return FileResponse(BASE / asset)
        if asset in ("streets.js", "atlas.css", "atlas.js"):
            return FileResponse(COMPANY / asset)
        raise HTTPException(404)

    return app


def main():
    os.umask(0o077)
    view()
    ticket = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", PORT))
        write_ticket(ticket)
        staff = {k: secrets.token_urlsafe(32) for k in NAMES}
        for role, secret in staff.items():
            write_ticket(secret, role)
        config = uvicorn.Config(
            create_app(ticket, write_ticket, staff, automatic=True),
            access_log=False,
            log_level="warning",
        )
        uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
