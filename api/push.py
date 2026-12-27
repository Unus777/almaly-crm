"""Personal inbox and transactional per-device Web Push delivery."""

import asyncio
import hashlib
import base64
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated
from urllib.parse import urlparse
from uuid import UUID

import psycopg
import requests
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from py_vapid import Vapid
from pydantic import BaseModel, Field, field_validator
from pywebpush import WebPushException, webpush

from api.access import Session, connect, session
from api.models import Input

router = APIRouter(prefix="/api", tags=["notifications"])
User = Annotated[Session, Depends(session, scope="function")]
logger = logging.getLogger(__name__)
# Never turn a browser-provided URL into an arbitrary HTTP destination.
PUSH_URL = re.compile(
    r"https://(?:[a-z0-9-]+(?:\.[a-z0-9-]+)*\.push\.apple\.com|fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com)/[A-Za-z0-9._~:/?&=%+-]+"
)


def decode(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def settings():
    public = os.getenv("VAPID_PUBLIC_KEY", "")
    private = os.getenv("VAPID_PRIVATE_KEY", "")
    subject = os.getenv("VAPID_SUBJECT", "")
    domain = os.getenv("CRM_PUBLIC_DOMAIN", "")
    contact = re.fullmatch(r"mailto:[^@\s]+@[^@\s]+", subject) or (
        domain and subject == "https://" + domain and re.fullmatch(r"[a-z0-9.-]+", domain)
    )
    if not (public and private and contact):
        return None
    try:
        if len(decode(private)) != 32:
            return None
        key = Vapid.from_string(private)
        if key.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint) == decode(public):
            return public, key, subject
    except (ValueError, TypeError):
        return None
    return None


class WebKeys(Input):
    auth: str = Field(min_length=22, max_length=24, pattern=r"^[A-Za-z0-9_-]+={0,2}$")
    p256dh: str = Field(min_length=87, max_length=88, pattern=r"^[A-Za-z0-9_-]+=?$")

    @field_validator("auth")
    @classmethod
    def validate_secret(cls, value):
        if len(decode(value)) != 16:
            raise ValueError("invalid_auth")
        return value

    @field_validator("p256dh")
    @classmethod
    def validate_public(cls, value):
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(value))
        return value


class Device(Input):
    endpoint: str = Field(max_length=2048)

    @field_validator("endpoint")
    @classmethod
    def validate_url(cls, value):
        if not PUSH_URL.fullmatch(value):
            raise ValueError("invalid_endpoint")
        return value


class Subscription(Device):
    keys: WebKeys
    expirationTime: int | None = None


class SubscriptionInfo(BaseModel):
    id: UUID
    created_at: datetime


class PublicKey(BaseModel):
    enabled: bool
    public_key: str | None


class Notice(BaseModel):
    id: UUID
    kind: str
    message: str
    link_tab: str | None
    entity_id: UUID | None
    created_at: datetime
    read_at: datetime | None
    push_sent_at: datetime | None


class TestResult(BaseModel):
    enabled: bool
    queued: int
    notification_id: UUID
    # Real delivery outcome from the push service (added so the UI can show it).
    sent: bool = False
    http_status: int | None = None
    error: str | None = None
    devices: list[dict] = []
    server_subscriptions: int = 0


@router.get("/push/vapid-public-key", response_model=PublicKey)
def public_key(s: User):
    config = settings()
    return PublicKey(enabled=bool(config), public_key=config[0] if config else None)


@router.post("/push/subscribe", response_model=SubscriptionInfo)
def subscribe(body: Subscription, s: User, request: Request):
    # Serialize with deactivation and cap the fanout per employee.
    if not s.db.execute("SELECT id FROM staff WHERE id=%s AND active FOR UPDATE", (s.id,)).fetchone():
        raise HTTPException(403, "inactive")
    count = s.db.execute(
        """SELECT count(*) AS n FROM web_push_subscriptions
        WHERE staff_id=%s AND endpoint<>%s""",
        (s.id, body.endpoint),
    ).fetchone()["n"]
    if count >= 20:
        raise HTTPException(429, "subscription_limit")
    row = s.db.execute(
        """INSERT INTO web_push_subscriptions(staff_id,endpoint,p256dh,auth,user_agent)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(endpoint) DO UPDATE SET
        p256dh=excluded.p256dh,auth=excluded.auth,user_agent=excluded.user_agent
        WHERE web_push_subscriptions.staff_id=excluded.staff_id RETURNING id,created_at""",
        (
            s.id,
            body.endpoint,
            body.keys.p256dh,
            body.keys.auth,
            request.headers.get("user-agent", "")[:512],
        ),
    ).fetchone()
    if not row:
        raise HTTPException(409, "subscription_in_use")
    return row


@router.get("/push/subscriptions")
def my_subscriptions(s: User):
    """Endpoints registered on the server for the current employee (hashes only)."""
    rows = s.db.execute(
        "SELECT endpoint FROM web_push_subscriptions WHERE staff_id=%s", (s.id,)
    ).fetchall()
    return {
        "count": len(rows),
        "endpoints": [hashlib.sha256(r["endpoint"].encode()).hexdigest()[:16] for r in rows],
    }


@router.delete("/push/subscribe", status_code=204)
def unsubscribe(body: Device, s: User):
    s.db.execute(
        "DELETE FROM web_push_subscriptions WHERE endpoint=%s AND staff_id=%s", (body.endpoint, s.id)
    )
    return Response(status_code=204)


@router.get("/notifications", response_model=list[Notice])
def inbox(
    s: User,
    unread: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return s.db.execute(
        """SELECT * FROM notifications WHERE staff_id=%s AND (NOT %s OR read_at IS NULL)
        ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s""",
        (s.id, unread, limit, offset),
    ).fetchall()


@router.post("/notifications/{id}/read", response_model=Notice)
def read(id: UUID, s: User):
    row = s.db.execute(
        """UPDATE notifications SET read_at=coalesce(read_at,now())
        WHERE id=%s AND staff_id=%s RETURNING *""",
        (id, s.id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "notification_not_found")
    return row


def notify(db, kind, message, tab, entity_id, *, recipient=None, roles=(), queue_devices=False):
    """Write inbox + delivery jobs on the caller's connection, before commit."""
    rows = db.execute(
        """INSERT INTO notifications(staff_id,kind,message,link_tab,entity_id)
        SELECT s.id,%s,%s,%s,%s FROM staff s WHERE s.active AND
        (s.id=%s OR EXISTS (SELECT FROM staff_roles r WHERE r.staff_id=s.id AND r.role=ANY(%s::text[])))
        RETURNING id,staff_id""",
        (kind, message, tab, entity_id, recipient, list(roles)),
    ).fetchall()
    queued = 0
    enabled = bool(settings())
    if (enabled or queue_devices) and rows:
        queued = db.execute(
            """INSERT INTO web_push_deliveries(notification_id,subscription_id)
            SELECT n.id,d.id FROM notifications n JOIN web_push_subscriptions d USING(staff_id)
            WHERE n.id=ANY(%s::uuid[])""",
            ([r["id"] for r in rows],),
        ).rowcount
    return rows, queued, enabled


@router.post("/push/test", response_model=TestResult)
def test_push(s: User):
    """Send a test push right now to the caller's own devices and report the push service answer."""
    s.db.execute("SELECT id FROM staff WHERE id=%s FOR UPDATE", (s.id,))
    if s.db.execute(
        """SELECT id FROM notifications WHERE staff_id=%s AND kind='push.test'
        AND created_at>now()-interval '10 seconds'""",
        (s.id,),
    ).fetchone():
        raise HTTPException(429, "push_test_rate_limit")
    rows, queued, enabled = notify(
        s.db, "push.test", "Проверка уведомлений CRM", None, None, recipient=s.id
    )
    if not rows:
        raise HTTPException(403, "inactive")
    nid = rows[0]["id"]
    devices = s.db.execute(
        """SELECT d.id, d.endpoint, d.p256dh, d.auth FROM web_push_subscriptions d
        WHERE d.staff_id=%s""",
        (s.id,),
    ).fetchall()
    # Take ownership of the queued jobs so the background worker does not send duplicates.
    s.db.execute("DELETE FROM web_push_deliveries WHERE notification_id=%s", (nid,))
    s.db.commit()
    config = settings()
    results = []
    if config:
        for d in devices:
            job = {
                "endpoint": d["endpoint"],
                "p256dh": d["p256dh"],
                "auth": d["auth"],
                "message": "Проверка уведомлений CRM",
                "notification_id": nid,
                "kind": "push.test",
                "link_tab": None,
                "entity_id": None,
            }
            try:
                code, detail = send(job, config)
            except Exception as exc:  # noqa: BLE001
                code, detail = 0, type(exc).__name__
            host = urlparse(d["endpoint"]).hostname or "?"
            ok = 200 <= code < 300
            logger.warning(
                "Push test staff=%s host=%s status=%s ok=%s detail=%s",
                s.id, host, code, ok, (detail or "")[:200],
            )
            if code in (404, 410):
                s.db.execute("DELETE FROM web_push_subscriptions WHERE id=%s", (d["id"],))
            elif ok:
                s.db.execute(
                    "UPDATE web_push_subscriptions SET last_sent_at=now(),failed_count=0 WHERE id=%s",
                    (d["id"],),
                )
            else:
                s.db.execute(
                    "UPDATE web_push_subscriptions SET failed_count=failed_count+1 WHERE id=%s",
                    (d["id"],),
                )
            results.append({
                "host": host,
                "http_status": code,
                "sent": ok,
                "error": None if ok else (detail or f"HTTP {code}")[:300],
            })
    sent = bool(results) and all(r["sent"] for r in results)
    if sent:
        s.db.execute(
            "UPDATE notifications SET push_sent_at=coalesce(push_sent_at,now()) WHERE id=%s", (nid,)
        )
    first = results[0] if results else None
    error = None
    if not config:
        error = "vapid_not_configured"
    elif not devices:
        error = "no_server_subscription"
    elif not sent:
        error = "; ".join(r["error"] or "" for r in results if not r["sent"])[:300]
    return TestResult(
        enabled=enabled,
        queued=len(devices),
        notification_id=nid,
        sent=sent,
        http_status=first["http_status"] if first else None,
        error=error,
        devices=results,
        server_subscriptions=len(devices),
    )


class PushSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(*args, **kwargs)


PUSH_TTL = 86400  # keep undelivered pushes for up to 24h while the device is offline


def send(job, config):
    """Return (http_status, error_detail). error_detail is None on success."""
    if not PUSH_URL.fullmatch(job["endpoint"]):
        return 400, "invalid_endpoint"
    payload = {
        "title": "Алмали Керамик",
        "body": job["message"],
        "notification_id": job["notification_id"],
        "kind": job["kind"],
        "link_tab": job["link_tab"],
        "entity_id": job["entity_id"],
    }
    with PushSession() as client:
        client.trust_env = False
        try:
            response = webpush(
                subscription_info={
                    "endpoint": job["endpoint"],
                    "keys": {"p256dh": job["p256dh"], "auth": job["auth"]},
                },
                data=json.dumps(payload, ensure_ascii=False, default=str),
                vapid_private_key=config[1],
                vapid_claims={"sub": config[2]},
                requests_session=client,
                timeout=8,
                ttl=PUSH_TTL,
                headers={"urgency": "high"},
            )
            return response.status_code, None
        except WebPushException as exc:
            resp = getattr(exc, "response", None)
            code = getattr(resp, "status_code", 0) or 0
            body = ""
            if resp is not None:
                try:
                    body = (resp.text or "").strip().replace("\n", " ")
                except Exception:  # noqa: BLE001
                    body = ""
            return code, (f"HTTP {code}: {body}" if body else f"HTTP {code}: {str(exc)[:160]}")[:300]


def deliver_one(config):
    # Lease one job, then release all DB locks before network I/O.
    with connect() as db:
        job = db.execute("""WITH due AS (
            SELECT q.notification_id,q.subscription_id FROM web_push_deliveries q
            WHERE next_attempt_at<=now() ORDER BY next_attempt_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            UPDATE web_push_deliveries q SET next_attempt_at=now()+interval '2 minutes',attempts=q.attempts+1
            FROM due,notifications n,web_push_subscriptions d,staff s
            WHERE q.notification_id=due.notification_id AND q.subscription_id=due.subscription_id
            AND n.id=q.notification_id AND d.id=q.subscription_id AND s.id=d.staff_id
            RETURNING q.*,d.endpoint,d.p256dh,d.auth,n.message,n.kind,n.link_tab,n.entity_id,
              s.active AND n.staff_id=d.staff_id AND
              n.created_at>now()-interval '1 day' AS eligible""").fetchone()
    if not job:
        return False
    code = None
    detail = None
    host = urlparse(job["endpoint"]).hostname or "?"
    if job["eligible"]:
        try:
            code, detail = send(job, config)
        except Exception as exc:  # noqa: BLE001 - isolate exceptions from the push provider
            # Provider exceptions may include the secret endpoint.
            logger.warning("Push delivery failed (%s)", type(exc).__name__)
            code, detail = 0, type(exc).__name__
        logger.warning(
            "Push delivery kind=%s host=%s status=%s attempt=%s%s",
            job["kind"], host, code, job["attempts"],
            "" if code and 200 <= code < 300 else " error=" + (detail or "")[:200],
        )
    else:
        logger.warning(
            "Push delivery skipped kind=%s host=%s reason=not_eligible attempt=%s",
            job["kind"], host, job["attempts"],
        )
    with connect() as db:
        # Unsubscribe may have cancelled this job or the device may have refreshed its keys.
        if not db.execute(
            "SELECT id FROM web_push_subscriptions WHERE id=%s AND p256dh=%s AND auth=%s FOR UPDATE",
            (job["subscription_id"], job["p256dh"], job["auth"]),
        ).fetchone():
            return True
        key = (job["notification_id"], job["subscription_id"], job["attempts"])
        if not db.execute(
            """SELECT attempts FROM web_push_deliveries WHERE notification_id=%s
            AND subscription_id=%s AND attempts=%s FOR UPDATE""",
            key,
        ).fetchone():
            return True
        if code in (404, 410):
            db.execute("DELETE FROM web_push_subscriptions WHERE id=%s", (job["subscription_id"],))
        elif code is not None and 200 <= code < 300:
            db.execute(
                "UPDATE web_push_subscriptions SET last_sent_at=now(),failed_count=0 WHERE id=%s",
                (job["subscription_id"],),
            )
            db.execute(
                "UPDATE notifications SET push_sent_at=coalesce(push_sent_at,now()) WHERE id=%s",
                (job["notification_id"],),
            )
        elif code is not None:
            db.execute(
                "UPDATE web_push_subscriptions SET failed_count=failed_count+1 WHERE id=%s",
                (job["subscription_id"],),
            )
            if job["attempts"] < 5 and (code in (0, 408, 429) or code >= 500):
                db.execute(
                    """UPDATE web_push_deliveries SET next_attempt_at=now()+make_interval(secs=>%s)
                    WHERE notification_id=%s AND subscription_id=%s AND attempts=%s""",
                    (30 * 2 ** (job["attempts"] - 1), *key),
                )
                return True
        db.execute(
            """DELETE FROM web_push_deliveries WHERE notification_id=%s
            AND subscription_id=%s AND attempts=%s""",
            key,
        )
    return True


async def worker(config):
    while True:
        try:
            if await asyncio.to_thread(deliver_one, config):
                continue
        except psycopg.Error as exc:
            logger.warning("Push queue unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(app):
    config = settings()
    if not config:
        yield
        return
    task = asyncio.create_task(worker(config))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
