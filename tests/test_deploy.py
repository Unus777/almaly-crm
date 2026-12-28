"""Exercise the container entrypoints against native PostgreSQL without requiring Docker."""

import os
import secrets
import subprocess
import time
import unittest
from unittest.mock import patch

from psycopg.conninfo import make_conninfo

from deploy.migrate import migrate
from scripts.local import MIGRATIONS, ROOT, temporary_cluster


class Deployment(unittest.TestCase):
    def test_migrate_backup_restore(self):
        with temporary_cluster() as cluster:
            cluster.sql("CREATE DATABASE almaly")
            cluster.sql("CREATE ROLE postgres LOGIN SUPERUSER")
            dsn = make_conninfo(host=str(cluster.socket), user="crm_app", dbname="almaly")
            env = {
                "CRM_DATABASE_URL": dsn,
                "PGHOST": str(cluster.socket),
                "PGPORT": "5432",
                "POSTGRES_USER": "postgres",
                "POSTGRES_DB": "almaly",
                "CRM_DB_PASSWORD": secrets.token_hex(12),
            }
            with patch.dict(os.environ, env):
                subprocess.run(["sh", ROOT / "deploy/init-db.sh"], check=True, capture_output=True)
                migrate()
                migrate()
                self.assertEqual(
                    cluster.sql("SELECT rolsuper FROM pg_roles WHERE rolname='crm_app'"), "f"
                )
                self.assertEqual(
                    cluster.sql("SELECT count(*) FROM public.schema_migrations", "almaly"),
                    str(len(list(MIGRATIONS.glob("[0-9]*.sql")))),
                )
                cluster.sql(
                    "INSERT INTO crm.staff(identity_subject,display_name) VALUES ('demo','Demo')",
                    "almaly",
                )
                # Stand in only for 'docker compose exec -T postgres', use real pg_dump and pg_restore.
                docker = cluster.home / "docker"
                docker.write_text(
                    '#!/bin/sh\nset -eu\n[ "$1 $2 $3 $4" = "compose exec -T postgres" ] || exit 2\nshift 4\nexec "$@"\n'
                )
                docker.chmod(0o700)
                folder = cluster.home / "backups"
                folder.mkdir()
                old = folder / "almaly-20000101T010101Z.dump"
                old.touch()
                stale = time.time() - 15 * 86400
                os.utime(old, (stale, stale))
                backup = subprocess.run(
                    [ROOT / "deploy/backup_pg.sh"],
                    check=True,
                    text=True,
                    capture_output=True,
                    env={
                        **os.environ,
                        "PATH": str(cluster.home) + os.pathsep + os.environ["PATH"],
                        "BACKUP_DIR": str(folder),
                    },
                )
                self.assertFalse(old.exists())
                cluster.sql("CREATE DATABASE restored")
                subprocess.run(
                    [
                        "pg_restore",
                        "--exit-on-error",
                        *cluster.connection,
                        "-d",
                        "restored",
                        backup.stdout.strip(),
                    ],
                    check=True,
                )
                self.assertEqual(
                    cluster.sql("SELECT identity_subject FROM crm.staff", "restored"), "demo"
                )
                cluster.sql("UPDATE public.schema_migrations SET digest='modified'", "almaly")
                with self.assertRaises(RuntimeError):
                    migrate()
