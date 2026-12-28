"""Private VPS reader. One instance, no external updates, no user provisioning."""

import fcntl
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from api.access import connect
from scripts import company020, google020, live_sources, market020, ozon_archive023

STATE = Path("/state")
PENDING = Path("/inbox/pending.json")
KEYS = Path("/credentials/markets.json")
FILES = ("sheets.json", "market.json", "ozon.json")
PERIOD = 300


def _orders(current, previous):
    # Reject partial pages. Let old orders leave a rolling 90-day window naturally.
    since = (datetime.now(UTC) - timedelta(days=88)).date().isoformat()
    recent = {
        r["number"]
        for r in previous["orders"]
        if (r.get("created") or "")[:10] >= since
    }
    numbers = {r["number"] for r in current["orders"]}
    if not recent.issubset(numbers) or len(numbers) != len(current["orders"]):
        raise ValueError("incomplete orders")


def _sheets(directory):
    with PENDING.open("rb") as stream:
        generation = os.fstat(stream.fileno()).st_mtime_ns
        if STATE.joinpath("applied").exists() and generation <= int(
            STATE.joinpath("applied").read_text()
        ):
            return None
        raw = json.load(stream)
    old = company020._read("sheets.json", directory)
    new = google020.prepare(raw, old, company020._read("ozon.json", directory))
    if old.get("docs") and not new.get("docs"):
        raise ValueError("empty documents")
    live_sources.save_private(directory / "sheets.json", new)
    return generation


def update(name):
    target = name + ".json"
    if target not in FILES:
        raise ValueError("source")
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        stage = Path(folder)
        for filename in FILES:
            shutil.copyfile(STATE / filename, stage / filename)
        if name == "sheets":
            generation = _sheets(stage)
            if generation is None:
                return None
        else:
            config = json.loads(KEYS.read_bytes())
            fetch = {
                "ozon": live_sources.refresh_ozon,
                "market": market020.refresh_market,
            }[name]
            fetch(stage, config)
            current, previous = (
                company020._read(target, stage),
                company020._read(target, STATE),
            )
            _orders(current, previous)
            if name == "ozon":
                from scripts import logistics024

                ozon_archive023.supplement(current, previous, config)
                logistics024.add_prices(current, config)
                live_sources.save_private(stage / target, current)
        # Never publish an invalid snapshot. If the process dies after rename and
        # before commit, the next successful cycle will recover the staged data.
        with connect() as db:
            stats = company020._install(db, directory=stage)
            os.replace(stage / target, STATE / target)
        if name == "sheets":
            live_sources.save_private(STATE / "applied", generation)
        return stats


def cycle(markets=True):
    names = ["ozon", "market"] if markets else []
    if os.environ.get("CRM_LEGACY_SHEETS_SYNC", "1") != "0" and PENDING.exists():
        names.append("sheets")
    for name in names:
        try:
            stats = update(name)
            if stats is not None:
                print(json.dumps({"source": name, "ok": True, **stats}), flush=True)
        except (*company020.SYNC_ERRORS, RecursionError, OverflowError) as err:
            # A network or SQL exception can contain credentials and customer data.
            print(
                json.dumps({"source": name, "ok": False, "error": type(err).__name__}),
                flush=True,
            )
    (STATE / "heartbeat").touch()


def main():
    os.umask(0o077)
    if not os.environ.get("CRM_DATABASE_URL") or not KEYS.is_file():
        raise SystemExit("VPS reader configuration missing")
    with (STATE / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        due = 0
        while True:
            markets = time.monotonic() >= due
            cycle(markets)
            if markets:
                due = time.monotonic() + PERIOD
            time.sleep(20)


if __name__ == "__main__":
    main()
