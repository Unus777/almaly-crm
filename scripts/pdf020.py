"""Private PDF copies for the unified CRM. Import NDJSON on stdin, one transaction per PDF."""

import base64
import json
import os
import sys
import time
from collections import Counter

import httpx
import psycopg

from api.access import connect

MAX_BYTES = 8 * 1024 * 1024
MAX_ENCODED = ((MAX_BYTES + 2) // 3) * 4
MAX_LINE = MAX_ENCODED + 65536
INVALID = (ValueError, KeyError, TypeError, AttributeError)


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS crm.company_pdfs020 (
        id text PRIMARY KEY, number text NOT NULL, name text NOT NULL, doc_at text NOT NULL,
        data bytea NOT NULL CHECK (octet_length(data) BETWEEN 5 AND 8388608
                                 AND substring(data FROM 1 FOR 5) = '%PDF-'::bytea),
        saved_at timestamptz NOT NULL DEFAULT now())""")


def _version(row):
    key = row["id"], row["number"], row["doc"]["name"], row["doc"]["at"]
    if not all(isinstance(part, str) and part.strip() for part in key):
        raise ValueError("metadata")
    return key


def _versions(db, *, lock=False):
    query = "SELECT data->'rows' AS rows FROM crm.company_sources020 WHERE singleton"
    source = db.execute(query + (" FOR SHARE" if lock else "")).fetchone()
    rows = source["rows"] if source else []
    ids = Counter(row["id"] for row in rows)
    trips = Counter(row["number"] for row in rows if row.get("delivery") is True)
    for row in rows:
        if (
            row.get("delivery") is True
            and row.get("doc")
            and ids[row["id"]] == trips[row["number"]] == 1
        ):
            try:
                yield _version(row)
            except INVALID:
                continue


def _decode(data):
    if not isinstance(data, str) or len(data) > MAX_ENCODED:
        raise ValueError("encoding")
    blob = base64.b64decode(data, validate=True)
    if not blob.startswith(b"%PDF-") or len(blob) > MAX_BYTES:
        raise ValueError("pdf")
    return blob


def fetched(doc, expected):
    # get_doc returns a filename but older deployments do not return a timestamp.
    if (
        doc.get("mime") != "application/pdf"
        or doc["name"] != expected["name"]
        or ("at" in doc and doc["at"] != expected.get("at"))
    ):
        raise ValueError("document")
    return _decode(doc["data"])


def read(db, row):
    """Only for a scoped row from the same locked board snapshot."""
    record = db.execute(
        """SELECT data FROM crm.company_pdfs020
           WHERE id=%s AND number=%s AND name=%s AND doc_at=%s""",
        _version(row),
    ).fetchone()
    if not record:
        raise ValueError("missing")
    return record["data"]


def _store(db, version, blob):
    # Recheck under lock after any network I/O. Don't let a delayed response
    # overwrite a newer copy, or replace bytes under the same version.
    with db.transaction():
        if version not in _versions(db, lock=True):
            raise ValueError("stale")
        result = db.execute(
            """INSERT INTO crm.company_pdfs020 AS p(id,number,name,doc_at,data)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT(id) DO UPDATE SET number=excluded.number, name=excluded.name,
                   doc_at=excluded.doc_at, data=excluded.data, saved_at=now()
               WHERE (p.number,p.name,p.doc_at) IS DISTINCT FROM
                     (excluded.number,excluded.name,excluded.doc_at)""",
            (*version, blob),
        )
        if result.rowcount:
            return "stored"
        same = db.execute(
            "SELECT 1 FROM crm.company_pdfs020 WHERE id=%s AND data=%s",
            (version[0], blob),
        ).fetchone()
        if not same:
            raise ValueError("conflict")
        return "unchanged"


def sync_missing(db, fetch, limit=10, offset=0):
    """Scan missing versions once from a circular offset on a dedicated idle connection."""
    stats = {"stored": 0, "unchanged": 0, "failed": 0}
    with db.transaction():
        saved = {
            (r["id"], r["number"], r["name"], r["doc_at"])
            for r in db.execute("SELECT id,number,name,doc_at FROM crm.company_pdfs020")
        }
        todo = [key for key in _versions(db) if key not in saved]
    for i in range(min(limit, len(todo))):
        version = todo[(offset + i) % len(todo)]
        if i:
            time.sleep(1)
        _, number, name, at = version
        try:
            blob = fetched(fetch(number), {"name": name, "at": at})
            stats[_store(db, version, blob)] += 1
        except (*INVALID, OSError, httpx.HTTPError):
            stats["failed"] += 1
    return stats


def import_stream(db, stream):
    stats = {"stored": 0, "unchanged": 0, "failed": 0}
    while line := stream.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_LINE + 1)
            stats["failed"] += 1
            continue
        try:
            item = json.loads(line)
            stats[_store(db, _version(item), _decode(item["data"]))] += 1
        except (*INVALID, RecursionError):
            stats["failed"] += 1
    return stats


def main():
    if not os.getenv("CRM_DATABASE_URL"):
        raise SystemExit("CRM_DATABASE_URL required")
    try:
        with connect() as db:
            with db.transaction():
                initialize(db)
            stats = import_stream(db, sys.stdin.buffer)
    except (*INVALID, OSError, psycopg.Error):
        # A driver exception can include connection details or part of the source row.
        raise SystemExit("PDF import interrupted") from None
    print(json.dumps(stats))
    if stats["failed"] or not sum(stats.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
