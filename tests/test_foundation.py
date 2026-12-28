import subprocess
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from api.server import app
from scripts.local import ROOT, temporary_cluster


class FoundationTest(unittest.TestCase):
    def test_database_lifecycle(self):
        with temporary_cluster() as cluster:
            self.assertFalse(cluster.ready())
            cluster.migrate()
            cluster.migrate()
            self.assertTrue(cluster.ready())
            cluster.sql((ROOT / "tests/invariants.sql").read_text())
            backup = cluster.home / "sample.dump"
            cluster.backup(backup)
            cluster.sql("CREATE DATABASE restore_check")
            subprocess.run(["pg_restore", "--exit-on-error", *cluster.connection,
                            "-d", "restore_check", backup], check=True)
            self.assertEqual(cluster.sql("SELECT sum(planned) FROM crm.shipment_items", "restore_check"), "10.000")
            cluster.sql("UPDATE public.schema_migrations SET digest='changed'")
            self.assertFalse(cluster.ready())
            with self.assertRaises(subprocess.CalledProcessError):
                cluster.migrate()

    def test_health_contract(self):
        with TestClient(app) as http:
            self.assertEqual(http.get("/health/live").json(), {"status": "alive"})
            with patch("api.rest.connect") as db:
                db.return_value.__enter__.return_value.execute.return_value = []
                self.assertEqual(http.get("/health/ready").status_code, 503)
            self.assertEqual(http.get("/api/orders").status_code, 401)
