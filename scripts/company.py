"""Альтернативная точка входа «Алмалы Доставка». Без изменения работающих приложений."""

import argparse
import hashlib
import os
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg.conninfo import make_conninfo
from pydantic import Field, TypeAdapter
from starlette.middleware.trustedhost import TrustedHostMiddleware

from scripts.company_dispatch import page
from scripts.local import ROOT, Cluster

DELIVERY = ROOT.parent / "ozon-unit-calc" / "pages"
WEB = ROOT / "web"
TRAINING = ROOT / ".local" / "company-training"
Channel = Literal["Авито", "Ozon", "Яндекс Маркет", "Дилер", "Обычный", "Опт", "Шоурум"]
UNIFIED = ROOT / "unified"
TRAINING_UI = ROOT / "scripts/training"
ChannelMap = dict[UUID, Annotated[list[Channel], Field(min_length=1)]]


def channel_rules(training, connect):
    """Resolve training aliases only on the private cluster. Configured staff IDs are immutable."""
    if training:
        fixtures = {
            "tel": ["Авито"],
            "yunus": ["Ozon"],
            "coordinator": ["Дилер", "Обычный"],
            "office": ["Дилер", "Обычный"],
        }
        with connect() as db:
            rows = db.execute(
                "SELECT id,identity_subject FROM staff WHERE identity_subject=ANY(%s)",
                (list(fixtures),),
            ).fetchall()
        return {r["id"]: fixtures[r["identity_subject"]] for r in rows}
    rules = TypeAdapter(ChannelMap).validate_json(
        os.getenv("CRM_COMPANY_CHANNELS", "{}")
    )
    if rules:
        with connect() as db:
            existing = db.execute(
                "SELECT id FROM staff WHERE id=ANY(%s::uuid[])", (list(rules),)
            ).fetchall()
        if len(existing) != len(rules):
            raise RuntimeError("В CRM_COMPANY_CHANNELS указан неизвестный сотрудник")
    return {k: list(dict.fromkeys(v)) for k, v in rules.items()}


def ui_directory(unified):
    if unified:
        return UNIFIED
    # Training has its own sign-in flow and never calls the production board.
    delivery_ui = DELIVERY / "company"
    return delivery_ui if (delivery_ui / "head.html").is_file() else TRAINING_UI


def shell(training, unified=False):
    # The original CRM components need the panes, forms and dialog IDs in this template.
    html = (WEB / "index.html").read_text()
    html = "\n".join(line for line in html.splitlines() if "unpkg.com/" not in line)
    folder = ui_directory(unified)
    head = (folder / "head.html").read_text()
    assets = (folder / "modules.html").read_text()
    for marker in (
        "</head>",
        "</body>",
        'id="sideNav"',
        'id="mainWrap"',
        'id="mobNav"',
    ):
        if html.count(marker) != 1:
            raise RuntimeError(
                f"Проверьте шаблон программы, изменился элемент {marker}"
            )
    return (
        html.replace(
            "<title>Алмали Керамик</title>", "<title>Алмалы · Доставка</title>"
        )
        .replace("</head>", head + "</head>")
        .replace("<body ", f'<body data-training="{int(training)}" ')
        .replace(
            '<script src="app.js">',
            '<script src="/company/boot.js"></script>\n<script src="app.js">',
        )
        .replace("</body>", assets + "</body>")
    )


def create_app(*, training=False, unified=False, auto_sync=False):
    if unified and training:
        raise RuntimeError("Training cannot share a working database")
    if not os.environ.get("CRM_DATABASE_URL"):
        raise RuntimeError(
            "Укажите отдельную CRM_DATABASE_URL или запустите --training"
        )
    if training and os.environ["CRM_DATABASE_URL"] != training_dsn():
        raise RuntimeError("Выбор профиля доступен только на учебной базе")
    from api import rest
    from api.access import connect
    from api.assignments import lifespan
    from api.models import Handoff, Order
    from api.responses import HandoffsRow, OrderDetails
    from api.rest import User

    # Preserve the CRM routes and exception handlers. CORS isn't needed on this origin.
    @asynccontextmanager
    async def running(app):
        async with lifespan(rest.app):
            if unified and auto_sync:
                from scripts.company020 import polling

                with polling():
                    yield
            else:
                yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=running)
    hosts = ["127.0.0.1", "localhost"]
    if unified and os.getenv("CRM_DOMAIN"):
        hosts.append(os.environ["CRM_DOMAIN"])
        public = os.getenv("CRM_PUBLIC_DOMAIN", "").strip().lower()
        if public:
            if not all(
                label
                and label.isascii()
                and label.replace("-", "").isalnum()
                and not label.startswith("-")
                and not label.endswith("-")
                for label in public.split(".")
            ):
                raise ValueError("CRM_PUBLIC_DOMAIN must be a single DNS name")
            hosts.append(public)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    for kind, handler in rest.app.exception_handlers.items():
        app.add_exception_handler(kind, handler)

    @app.middleware("http")
    async def private(request, call_next):
        request.state.unified_crm = unified
        # Block writes even on routes without a Session dependency (e.g. login).
        if "X-CRM-Preview" in request.headers and (not unified or request.method != "GET"):
            return JSONResponse({"detail": "preview_read_only"}, 403)
        if unified and request.url.path.startswith(("/api/bridge", "/training")):
            return Response(status_code=404)
        origin = request.headers.get("origin")
        # Apps Script calls only the two MAX intake routes, both protected by a bearer token.
        max_request = (
            unified
            and request.method == "POST"
            and origin == "https://script.google.com"
            and request.url.path in {"/api/integrations/max/events", "/api/integrations/max/documents"}
        )
        if (
            request.method not in ("GET", "HEAD")
            and origin not in (None, str(request.base_url).rstrip("/"))
            and not max_request
        ):
            return JSONResponse({"detail": "origin_forbidden"}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        if unified:
            # Live map (MapLibre GL from unpkg with SRI, OpenFreeMap tiles, OSRM routes).
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "connect-src 'self' https://tiles.openfreemap.org https://router.project-osrm.org; "
                "script-src 'self' 'unsafe-inline' https://unpkg.com; "
                "style-src 'self' 'unsafe-inline' https://unpkg.com; "
                "worker-src 'self' blob:; child-src 'self' blob:; "
                "font-src 'self' data: https://tiles.openfreemap.org; "
                "img-src 'self' data: blob: https://tiles.openfreemap.org; "
                "frame-src 'self' blob:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'"
            )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "connect-src 'self' https://tiles.openfreemap.org https://router.project-osrm.org; "
            "script-src 'self' 'unsafe-inline' https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' https://unpkg.com; "
            "worker-src 'self' blob:; child-src 'self' blob:; "
            "font-src 'self' data: https://tiles.openfreemap.org; "
            "img-src 'self' data: blob: https://tiles.openfreemap.org; "
            "frame-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'",
        )
        return response

    @app.get("/")
    @app.get("/index.html")
    def start():
        return HTMLResponse(shell(training, unified))

    @app.get("/api.js")
    def api_client():
        # Keep each browser tab's staff credentials isolated.
        return Response(
            "(function(localStorage){\n"
            + (WEB / "api.js").read_text()
            + "\n})(sessionStorage);",
            media_type="text/javascript",
        )

    folder = ui_directory(unified)
    if folder == TRAINING_UI:
        @app.get("/training-assets/{asset}")
        def training_assets(asset: str):
            if asset not in ("streets.js", "atlas.js", "atlas.css"):
                raise HTTPException(404)
            return FileResponse(UNIFIED / asset)

    @app.get("/dispatch/")
    def dispatch():
        if unified:
            return FileResponse(UNIFIED / "dispatch/index.html")
        if folder == TRAINING_UI:
            return FileResponse(folder / "dispatch.html")
        return HTMLResponse(page(DELIVERY))

    @app.get("/dispatch/{asset}")
    def delivery_asset(asset: str):
        if asset not in ("style.css", "manager.css", "days.js"):
            raise HTTPException(404)
        return FileResponse((UNIFIED / "dispatch" if folder in (UNIFIED, TRAINING_UI) else DELIVERY) / asset)

    app.mount(
        "/company",
        StaticFiles(directory=folder),
        name="company",
    )
    if unified:
        from api.cabinets import employees
        from api.courier026 import router as courier
        from api.exchange021 import router as exchange
        from api.links020 import router as links
        from api.managers020 import router as managers
        from api.sources020 import router as sources

        app.include_router(courier)
        from api.courier_handoff import router as courier_handoff

        app.include_router(courier_handoff)
        from api.courier_pool import router as pool_router
        from api.max_ingest import router as max_ingest
        app.include_router(pool_router)
        app.include_router(max_ingest)
        from api.ozon_delivering028 import router as ozon_delivering028

        app.include_router(ozon_delivering028)
        app.include_router(exchange)
        app.include_router(links)
        app.include_router(managers)
        app.include_router(sources)
        from api.warehouse027 import router as warehouse027_router

        app.include_router(warehouse027_router)
        from api.warehouse_upload import router as warehouse_upload_router

        app.include_router(warehouse_upload_router)
        from api.transfer_upload import router as transfer_upload_router
        app.include_router(transfer_upload_router)
        from api.staff_location import router as staff_location_router
        app.include_router(staff_location_router)

        @app.get("/api/company/cabinets")
        def cabinets(s: User):
            return employees(s)

        @app.get("/cabinet")
        def cabinet():
            return start()

    if training:
        from scripts.company_seed import profiles

        slugs = {p[0] for p in profiles}

        @app.get("/training/profiles")
        def actors():
            return profiles

        @app.post("/training/enter/{key}")
        def enter(key: str, request: Request):
            if key not in slugs:
                raise HTTPException(404)
            if (
                request.headers.get("origin") != str(request.base_url).rstrip("/")
                or request.headers.get("x-training") != "1"
            ):
                raise HTTPException(403)
            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode()).hexdigest()
            with connect() as db:
                row = db.execute(
                    """INSERT INTO api_tokens(digest,staff_id,expires_at)
                    SELECT %s,id,now()+interval '8 hours' FROM staff
                    WHERE identity_subject=%s AND active AND NOT must_change_password
                    RETURNING staff_id""",
                    (digest, key),
                ).fetchone()
                if not row:
                    raise HTTPException(403)
            return {"token": token}

    # Roles define data access. These optional restrictions only narrow the creation channels.
    channels = channel_rules(training, connect)
    OrderBody = Order
    if unified:
        from api.sources020 import LocalOrder, channel_map

        OrderBody = LocalOrder

        with connect() as db:
            channels.update(channel_map(db))
    # Dedicated one-channel operators do not handle the general coordination inbox.
    dedicated = {
        k: a[0]
        for k, a in channels.items()
        if a and set(a) <= {"Авито", "Ozon", "Яндекс Маркет"}
    }

    def actor_channels(s):
        # A director may still be the designated marketplace coordinator.
        # Keep routing to that employee scoped, independently of who creates the order.
        if unified and "director" in s.roles:
            return []
        return channels.get(s.id, [])

    @app.get("/api/company/access")
    def access(s: User):
        return {
            "channels": actor_channels(s),
            **(
                {"channel_rules": channels}
                if unified and s.roles.intersection({"director", "operations"})
                else {}
            ),
            "dedicated": dedicated
            if s.roles.intersection({"sales", "director", "operations", "coordinator"})
            else {},
        }

    @app.post("/api/deals/{key}/handoff", status_code=201, response_model=HandoffsRow)
    def handoff(key: UUID, body: Handoff, s: User):
        if body.coordinator_id in dedicated:
            raise HTTPException(403, "general_coordinator_required")
        return rest.handoff(key, body, s)

    @app.post("/api/orders", status_code=201, response_model=OrderDetails)
    def create_order(body: OrderBody, s: User):
        allowed = actor_channels(s)
        if (
            unified
            and not allowed
            and not s.roles.intersection({"director", "operations"})
        ):
            raise HTTPException(403, "channel_forbidden")
        if allowed and body.channel not in allowed:
            raise HTTPException(403, "channel_forbidden")
        target = dedicated.get(body.coordinator_id)
        if (
            target or (unified and body.coordinator_id in channels)
        ) and body.channel not in channels[body.coordinator_id]:
            raise HTTPException(403, "channel_forbidden")
        if body.deal_id:
            deal = rest.active(s, "deals", body.deal_id)
            if body.client_id and body.client_id != deal["client_id"]:
                raise HTTPException(409, "order_client_mismatch")
            body.client_id = deal["client_id"]
        if unified:
            from api.sources020 import create_once

            return create_once(body, s)
        return rest.create_order(body, s)

    # StaticFiles("/") of the old front end must be last. No second application
    # or second login, and the same dependency/transaction per request.
    app.mount("/", rest.app)
    return app


def training_dsn():
    return make_conninfo(
        host=str(TRAINING / "socket"), user="crm_local", dbname="postgres"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--training", action="store_true")
    parser.add_argument("--port", type=int, default=8801)
    args = parser.parse_args()
    if args.training:
        os.umask(0o077)
        for key in list(os.environ):
            if key.startswith(("CRM_", "VAPID", "PG")):
                del os.environ[key]
        os.environ["CRM_DATABASE_URL"] = training_dsn()
        from api.access import connect
        from scripts.company_seed import seed

        cluster = Cluster(TRAINING)
        cluster.start()
        cluster.migrate()
        with connect() as db:
            empty = not db.execute("SELECT 1 FROM staff LIMIT 1").fetchone()
        if empty:
            seed()
    uvicorn.run(
        create_app(training=args.training),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
