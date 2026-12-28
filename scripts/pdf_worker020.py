"""One-way replication of new PDF versions. This container has no HTTP listener."""

import json
import os
import re
import time
from pathlib import Path

import httpx
import psycopg

from api.access import connect
from scripts import live_sources, pdf020

CONFIG = Path("/pdf-credentials/delivery.json")


def reader():
    settings = json.loads(CONFIG.read_bytes())
    url, key = settings["url"], settings["key"]
    if (
        not re.fullmatch(r"https://script.google.com/macros/s/[\w-]+/exec", url)
        or not key
    ):
        raise ValueError("configuration")

    def get_document(number):
        return live_sources.script(
            url, {"action": "get_doc", "posting": number, "key": key}
        )["result"]

    return get_document


def cycle(offset):
    fetch = reader()
    with connect() as db:
        with db.transaction():
            lock = db.execute(
                "SELECT pg_try_advisory_lock(27012003) AS acquired"
            ).fetchone()
        if not lock["acquired"]:
            return None
        return pdf020.sync_missing(db, fetch, limit=10, offset=offset)


def main():
    if os.environ.get("CRM_LEGACY_PDF_020", "1") == "0":
        print(json.dumps({"pdf020": "disabled_by_CRM_LEGACY_PDF_020"}), flush=True)
        while True:
            time.sleep(3600)
    os.umask(0o077)
    if not os.getenv("CRM_DATABASE_URL") or not CONFIG.is_file():
        raise SystemExit("VPS PDF configuration missing")
    offset = 0
    while True:
        try:
            stats = cycle(offset)
            delay = 60
            if stats is not None:
                if stats["failed"]:
                    # Rotate past any inaccessible files. Back off to protect Apps Script.
                    offset += 1
                    delay = 300
                else:
                    offset = 0
                print(
                    json.dumps({"source": "pdf", "ok": not stats["failed"], **stats}),
                    flush=True,
                )
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            httpx.HTTPError,
            psycopg.Error,
        ) as err:
            print(
                json.dumps({"source": "pdf", "ok": False, "error": type(err).__name__}),
                flush=True,
            )
            delay = 300
        time.sleep(delay)


if __name__ == "__main__":
    main()
