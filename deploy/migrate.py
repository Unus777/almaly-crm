"""Apply immutable SQL migrations to the configured VPS database before serving."""

import hashlib
import os

from api.access import connect
from scripts.local import MIGRATIONS


def migrate():
    if not os.getenv("CRM_DATABASE_URL"):
        raise RuntimeError("Set CRM_DATABASE_URL explicitly")
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(27010416)")
        db.execute("""CREATE TABLE IF NOT EXISTS public.schema_migrations (
            name text PRIMARY KEY, digest text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())""")
        applied = {
            r["name"]: r["digest"]
            for r in db.execute("SELECT name,digest FROM public.schema_migrations")
        }
        files = sorted(MIGRATIONS.glob("[0-9]*.sql"))
        if not files or applied.keys() - {file.name for file in files}:
            raise RuntimeError("Incomplete migration set or newer database")
        for file in files:
            data = file.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if file.name in applied:
                if applied[file.name] != digest:
                    raise RuntimeError(f"Modified migration {file.name}")
                continue
            db.execute(data.decode("utf-8"))
            db.execute(
                "INSERT INTO public.schema_migrations(name,digest) VALUES(%s,%s)", (file.name, digest)
            )


if __name__ == "__main__":
    migrate()
