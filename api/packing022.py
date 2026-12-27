"""Private 1C PDF previews, persisted only with an explicit exchange command."""

import hashlib
import json
import os
import subprocess
import sys
import threading
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, ValidationError

from api import operations
from scripts.local import ROOT

SLOTS = threading.BoundedSemaphore(2)


def enabled():
    return os.getenv("CRM_PACKING_022") == "1" and os.getenv("CRM_EXCHANGE_021") == "1"


def initialize(db):
    db.execute("""DO $upgrade$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='crm.exchange_jobs021'::regclass
            AND conname IN ('exchange_action022','exchange_action025')) THEN
            ALTER TABLE crm.exchange_jobs021 DROP CONSTRAINT IF EXISTS exchange_jobs021_action_check;
            ALTER TABLE crm.exchange_jobs021 ADD CONSTRAINT exchange_action022
              CHECK(action IN ('take','ship','draft','assign','packing'));
        END IF;
    END $upgrade$""")
    db.execute("""CREATE TABLE IF NOT EXISTS crm.exchange_packing022(
        job_id uuid PRIMARY KEY REFERENCES crm.exchange_jobs021 ON DELETE CASCADE,
        sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
        cb text NOT NULL, packs text NOT NULL, content bytea NOT NULL
        CHECK (octet_length(content) BETWEEN 8 AND 8388608 AND substring(content FROM 1 FOR 5) = '%PDF-'::bytea)
    )""")


class Confirmation(BaseModel, extra="forbid"):
    request_id: UUID
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: StrictBool
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    courier_id: str | None = Field(default=None, max_length=20)
    delivery_rub: int | None = Field(default=None, ge=0, le=999999, strict=True)
    lift_rub: int | None = Field(default=None, ge=0, le=999999, strict=True)
    day: str = Field(default="", max_length=10)
    address: str = Field(default="", max_length=500)
    phone: str = Field(default="", max_length=40)


def command(request: Request):
    parts = request.headers.getlist("X-CRM-Command")
    if len(parts) == 1 and len(parts[0]) <= 8192:
        try:
            cmd = Confirmation.model_validate_json(unquote(parts[0], errors="strict"))
            if cmd.confirmed:
                return cmd
        except (ValidationError, UnicodeError):
            pass
    raise HTTPException(422, "invalid_confirmation")


async def upload(request: Request):
    if not enabled():
        raise HTTPException(503, "packing_disabled")
    if request.headers.get("content-type", "").split(";")[0] != "application/pdf":
        raise HTTPException(415, "pdf_required")
    try:
        _, data = await operations.upload(request)
    except HTTPException as exc:
        if exc.status_code == 415:
            raise HTTPException(422, "invalid_pdf") from None
        raise
    return data


PDF = Annotated[bytes, Depends(upload)]


def parse(content, *, warehouse=False):
    if not SLOTS.acquire(blocking=False):
        raise HTTPException(503, "packing_busy")
    try:
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/packing022.py")]
        if warehouse:
            cmd.append("--warehouse")
        result = subprocess.run(
            cmd,
            env={},
            cwd="/",
            input=content,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=9,
            check=True,
        )
        return json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}
    finally:
        SLOTS.release()


def read(content):
    summary = parse(content)
    if not summary.get("packs"):
        return JSONResponse(
            {"detail": "packing_incomplete", "cb": summary.get("cb")}, status_code=422
        )
    return {**summary, "sha256": hashlib.sha256(content).hexdigest()}


def load(db, job_id):
    return db.execute(
        """SELECT cb,packs,sha256,content FROM exchange_packing022
        WHERE job_id=%s""",
        (job_id,),
    ).fetchone()


def confirmed(db, job, source):
    saved = load(db, job["id"])
    if not saved:
        return job["action"] not in ("packing", "dispatch")
    matches = [
        row
        for row in source["rows"]
        if row.get("delivery") and row["number"] == job["posting"]
    ]
    if len(matches) != 1:
        return False
    row = matches[0]
    doc = row.get("doc") or {}
    if (
        row.get("cb") != saved["cb"]
        or row.get("sheetPacks", row.get("packs")) != saved["packs"]
        or not doc
    ):
        return False
    # The independent PDF reader must have seen the version from the new Sheets snapshot.
    return bool(
        db.execute(
            """SELECT 1 FROM company_pdfs020 p JOIN exchange_packing022 f ON f.content=p.data
        WHERE f.job_id=%s AND p.id=%s AND p.number=%s AND p.name=%s AND p.doc_at=%s""",
            (job["id"], row["id"], row["number"], doc.get("name"), doc.get("at")),
        ).fetchone()
    )
