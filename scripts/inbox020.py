"""Isolated Sheets upload service. Its only state is the private /inbox mount."""

import asyncio
import fcntl
import hmac
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

INBOX = Path("/inbox")
MAX_BYTES = 19_999_999
TIMEOUT = 30
SOURCES = {
    "delivery",
    "portal",
    "warehouse",
    "tasks",
    "clients",
    "stock",
    "balashikha",
    "office",
    "lyublino",
    "yauza",
    "tver",
}
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
CURRENT = SOURCES - {"yauza", "lyublino"}
ENROLLMENTS = BoundedSemaphore(4)
UPLOADS = BoundedSemaphore(1)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)


@app.exception_handler(HTTPException)
async def rejected(request: Request, exc: HTTPException):
    return JSONResponse({"ok": False}, status_code=exc.status_code, headers=PRIVATE)


@contextmanager
def _slot(gate):
    if not gate.acquire(blocking=False):
        raise HTTPException(429)
    try:
        yield
    finally:
        gate.release()


def _bearer(request):
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not re.fullmatch(r"Bearer [!-~]{1,512}", values[0]):
        raise HTTPException(401)
    return values[0][7:]


def _mapping(value):
    return (
        isinstance(value, dict)
        and value.keys() in (SOURCES, CURRENT)
        and all(isinstance(v, str) and v.strip() for v in value.values())
    )


def _config():
    try:
        config = json.loads((INBOX / "config.json").read_text(encoding="utf-8"))
        ids, secret = config["ids"], config["secret"]
        if not _mapping(ids) or not re.fullmatch(r"[!-~]{1,512}", secret):
            raise ValueError
        return {"ids": ids, "secret": secret}
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise HTTPException(503) from None


def _enroll(token):
    if not re.fullmatch(r"[a-fA-F0-9]{32}", token):
        raise HTTPException(401)
    path = INBOX / "pin"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as pin:
            # A second worker may have opened this inode just before it was unlinked.
            fcntl.flock(pin, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(pin.fileno())
            if (
                not hmac.compare_digest(token.encode(), pin.read(64).rstrip(b"\r\n"))
                or not 0 <= time.time() - info.st_mtime < 1800
            ):
                raise HTTPException(401)
            response = JSONResponse(_config(), headers=PRIVATE)
            if not os.path.samestat(info, path.lstat()):
                raise HTTPException(401)
            path.unlink()
            return response
    except (FileNotFoundError, BlockingIOError):
        raise HTTPException(401) from None
    except OSError:
        raise HTTPException(503) from None


async def _body(request, limit):
    lengths = request.headers.getlist("content-length")
    if lengths and (
        len(lengths) != 1
        or "transfer-encoding" in request.headers
        or not re.fullmatch("[0-9]{1,20}", lengths[0])
    ):
        raise HTTPException(400)
    if lengths and int(lengths[0]) > limit:
        raise HTTPException(413)
    body = bytearray()
    try:
        async with asyncio.timeout(TIMEOUT):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413)
                body.extend(chunk)
    except TimeoutError:
        raise HTTPException(408) from None
    except ClientDisconnect:
        raise HTTPException(400) from None
    if lengths and len(body) != int(lengths[0]):
        raise HTTPException(400)
    return body


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _invalid_constant(value):
    raise ValueError


def _parse(body):
    try:
        return json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_object,
            parse_constant=_invalid_constant,
        )
    except (ValueError, RecursionError):
        raise HTTPException(400) from None


def _save(body):
    raw = _parse(body)
    # Detailed validation and version checks belong to the separate importer.
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("versions"), dict)
        or raw.keys() != set(raw["versions"]) | {"month", "versions", "docs"}
        or not _mapping(raw["versions"])
        or not isinstance(raw["month"], str)
        or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", raw["month"])
        or not all(isinstance(raw[k], list) and raw[k] for k in (*raw["versions"], "docs"))
        or len(raw["stock"]) != 2
        or not all(isinstance(t, list) and t for t in raw["stock"])
    ):
        raise HTTPException(422)
    try:
        with NamedTemporaryFile(dir=INBOX, delete=False) as tmp:
            try:
                os.fchmod(tmp.fileno(), 0o600)
                tmp.write(body)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, INBOX / "pending.json")
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    except OSError:
        raise HTTPException(503) from None


@app.post("/service/enroll020")
async def enroll(request: Request):
    token = _bearer(request)
    with _slot(ENROLLMENTS):
        if _parse(await _body(request, 1024)) != {}:
            raise HTTPException(400)
        return _enroll(token)


@app.post("/service/sheets020")
async def sheets(request: Request):
    token = _bearer(request)
    if not hmac.compare_digest(token, _config()["secret"]):
        raise HTTPException(401)
    with _slot(UPLOADS):
        body = await _body(request, MAX_BYTES)
        await run_in_threadpool(_save, body)
    return JSONResponse({"ok": True}, status_code=202, headers=PRIVATE)
