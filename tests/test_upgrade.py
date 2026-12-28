from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from api.rest import app
from scripts.local import MIGRATIONS, ROOT, temporary_cluster


class UpgradeTest(unittest.TestCase):
    def test_assistant_upgrade_keeps_existing_director_and_other_grants(self):
        with temporary_cluster() as cluster, tempfile.TemporaryDirectory() as directory:
            for source in MIGRATIONS.glob("00[1-9]*.sql"):
                Path(directory, source.name).write_bytes(source.read_bytes())
            with patch("scripts.local.MIGRATIONS", Path(directory)):
                cluster.migrate()
            cluster.sql("""INSERT INTO crm.staff(identity_subject,display_name) VALUES ('old','Staff');
                INSERT INTO crm.staff_roles SELECT id,'director' FROM crm.staff;
                INSERT INTO crm.staff_roles SELECT id,'coordinator' FROM crm.staff;""")
            cluster.migrate()
            cluster.migrate()
            self.assertEqual(cluster.sql(
                "SELECT role, director_assistant FROM crm.staff_roles ORDER BY role"
            ), "coordinator|f\ndirector|f")
            self.assertTrue(cluster.ready())

    def test_existing_foundation_upgrades(self):
        with temporary_cluster() as cluster, tempfile.TemporaryDirectory() as directory:
            for source in sorted(MIGRATIONS.glob("00[12]*.sql")):
                Path(directory,source.name).write_bytes(source.read_bytes())
            with patch("scripts.local.MIGRATIONS",Path(directory)):
                cluster.migrate()
            cluster.sql("""WITH employee AS (INSERT INTO crm.staff(identity_subject,display_name)
                VALUES ('test','Test') RETURNING id),
                dealer AS (INSERT INTO crm.clients(name,kind,manager_id,company_details)
                SELECT 'Store','dealer',id,'{"ИНН":"1234567890"}' FROM employee RETURNING id)
                INSERT INTO crm.contacts(client_id,name,phone) SELECT id,'Test','8 (999) 100-20-30' FROM dealer""")
            cluster.migrate()
            self.assertEqual(cluster.sql("SELECT phone_normalized||'/'||inn FROM crm.clients"),"79991002030/1234567890")
            cluster.migrate()
            self.assertTrue(cluster.ready())

    def test_published_contract_matches_api(self):
        self.assertEqual(app.openapi(), json.loads((ROOT/"docs/openapi.json").read_text()))
