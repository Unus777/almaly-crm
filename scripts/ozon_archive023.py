"""Extend the live 90-day feed with a minimal, read-only record of closed postings."""

from datetime import UTC, datetime, timedelta

import httpx

from scripts import live_sources


def _closed(orders):
    # Older contacts may no longer be shared by Ozon. Never reconstruct them
    # from stale snapshots or copy them from another order for the same buyer.
    return {
        row["number"]: {
            "number": row["number"],
            "created": row.get("created"),
            "status": row["status"],
            **{k: True for k in ("fbs", "conditional") if row.get(k)},
            "items": [
                {key: item.get(key) for key in ("offer", "name", "qty", "price")}
                for item in row.get("items") or []
            ],
        }
        for row in orders
        if row["status"] in ("delivered", "cancelled")
    }


def supplement(current, previous, config):
    """Keep archived orders across refreshes. Backfill once, in bounded windows."""
    now = datetime.now(UTC).replace(microsecond=0)
    existing = _closed(previous.get("history", []))
    existing.update(_closed(previous["orders"]))
    complete = previous.get("history_since") if previous.get("metadata024") else None
    attempted = previous.get("history_attempt") if "metadata024" in previous else None
    if not complete and (
        not attempted or now - datetime.fromisoformat(attempted) >= timedelta(hours=1)
    ):
        attempted = now.isoformat()
        start = now - timedelta(days=365)
        end = now - timedelta(days=89)
        older = {}
        try:
            while end > start:
                since = max(start, end - timedelta(days=90))
                rows = live_sources.ozon(config, since=since, to=end)
                projected = [live_sources.order_ozon(r) for r in rows]
                if len({r["number"] for r in projected}) != len(projected):
                    raise ValueError("duplicate historical posting")
                for n, record in _closed(projected).items():
                    older.setdefault(n, record)
                end = since
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            OSError,
            AttributeError,
        ) as error:
            # A failed history API must not freeze the live logistics board.
            print("Ozon history deferred", type(error).__name__, flush=True)
        else:
            existing = {**existing, **older}
            complete = start.isoformat()
    for row in current["orders"]:
        existing.pop(row["number"], None)
    current.update(
        metadata024=bool(complete),
        history=list(existing.values()),
        history_since=complete,
        history_attempt=attempted,
    )
