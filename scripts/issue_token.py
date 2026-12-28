"""Issue an expiring credential for an existing local staff account."""
import argparse
import hashlib
import secrets
from uuid import UUID

from api.access import connect

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staff_id",type=UUID)
    args=parser.parse_args()
    token=secrets.token_urlsafe(32)
    with connect() as db:
        db.execute("INSERT INTO api_tokens VALUES (%s,%s,now()+interval '8 hours')",
                   (hashlib.sha256(token.encode()).hexdigest(),args.staff_id))
    print(token)
