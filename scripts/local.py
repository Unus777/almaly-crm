"""Manage the isolated PostgreSQL cluster used by this project in development."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "db" / "migrations"


class Cluster:
    def __init__(self, directory):
        self.home = Path(directory).resolve()
        self.data = self.home / "pgdata"
        self.socket = self.home / "socket"
        self.connection = ["-h", str(self.socket), "-p", "5432", "-U", "crm_local"]

    def start(self):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.socket.mkdir(mode=0o700, exist_ok=True)
        if not (self.data / "PG_VERSION").exists():
            subprocess.run(["initdb", "-D", self.data, "-U", "crm_local", "-A", "trust",
                            "--encoding=UTF8", "--no-locale"], check=True, stdout=subprocess.DEVNULL)
        if self.running():
            return
        socket_path = str(self.socket).replace("'", "''")
        with (self.data / "postgresql.auto.conf").open("w") as config:
            config.write(f"listen_addresses = ''\nunix_socket_directories = '{socket_path}'\nport = 5432\n")
        subprocess.run(["pg_ctl", "-D", self.data, "-l", self.home / "postgres.log", "-w", "start"], check=True)

    def running(self):
        return subprocess.run(["pg_ctl", "-D", self.data, "status"], capture_output=True).returncode == 0

    def stop(self):
        if self.running():
            subprocess.run(["pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop"], check=True)

    def sql(self, query, db="postgres"):
        return subprocess.run(["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", *self.connection, "-d", db],
                              input=query, text=True, capture_output=True, check=True, timeout=30).stdout.strip()

    def migrate(self):
        statements = ["""BEGIN;
            SELECT pg_advisory_xact_lock(27010416);
            CREATE TABLE IF NOT EXISTS public.schema_migrations (
                name text PRIMARY KEY, digest text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now()
            );"""]
        for file in sorted(MIGRATIONS.glob("[0-9]*.sql")):
            data = file.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            name = file.name.replace("'", "''")
            statements.extend([f"""DO $$ BEGIN
                IF EXISTS (SELECT FROM public.schema_migrations WHERE name='{name}' AND digest<>'{digest}')
                THEN RAISE EXCEPTION 'Applied migration has changed'; END IF;
                END $$;
                SELECT NOT EXISTS (SELECT FROM public.schema_migrations WHERE name='{name}') AS apply_file""",
                r"\gset", r"\if :apply_file", data.decode(),
                f"INSERT INTO public.schema_migrations(name,digest) VALUES ('{name}','{digest}');",
                r"\endif"])
        self.sql("\n".join(statements + ["COMMIT;"]))

    def ready(self):
        try:
            actual = self.sql("SELECT name || ':' || digest FROM public.schema_migrations ORDER BY name;")
        except (OSError, subprocess.SubprocessError):
            return False
        return actual.splitlines() == [f"{p.name}:{hashlib.sha256(p.read_bytes()).hexdigest()}"
                                       for p in sorted(MIGRATIONS.glob("[0-9]*.sql"))]

    def backup(self, path):
        with Path(path).open("xb") as target:
            try:
                subprocess.run(["pg_dump", *self.connection, "-Fc", "postgres"], stdout=target, check=True)
            except BaseException:
                Path(path).unlink(missing_ok=True)
                raise


@contextmanager
def temporary_cluster():
    with tempfile.TemporaryDirectory(prefix="almaly-crm-", dir="/tmp") as directory:
        cluster = Cluster(directory)
        try:
            cluster.start()
            yield cluster
        finally:
            cluster.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["start", "stop", "migrate", "status", "backup"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cluster = Cluster(ROOT / ".local")
    os.umask(0o077)
    if args.command == "status":
        sys.exit(0 if cluster.ready() else 1)
    elif args.command == "backup":
        if not args.output:
            parser.error("backup requires --output")
        cluster.backup(args.output)
    else:
        getattr(cluster, args.command)()


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr or str(error))
