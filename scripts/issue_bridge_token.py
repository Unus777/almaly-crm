"""Create a time-limited integration credential. Only its digest is persisted."""

import argparse
import hashlib
import secrets
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.access import connect


def issue(label, permissions, days=30, source=None, account=None):
    token = "bridge_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with connect() as db:
        db.execute(
            """INSERT INTO bridge_tokens(digest,label,permissions,source,account_key,expires_at)
            VALUES(%s,%s,%s,%s,%s,now()+make_interval(days=>%s))""",
            (digest, label, sorted(set(permissions)), source, account, days),
        )
    return token


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument(
        "--permission", action="append", choices=("ingest", "outbox", "status"), required=True
    )
    parser.add_argument("--source", choices=("ozon_almaly", "ozon_remi", "dealers_sheet", "maxbot"))
    parser.add_argument("--account-key")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.days <= 365:
        parser.error("--days must be between 1 and 365")
    if (args.source or args.account_key) and set(args.permission) != {"ingest"}:
        parser.error("Scoped credentials support ingest only")
    print(issue(args.label, args.permission, args.days, args.source, args.account_key))
