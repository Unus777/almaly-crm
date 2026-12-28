import unittest
import hashlib
import tempfile
from pathlib import Path
from unittest.mock import patch

from test_api import APIFixture

from api.access import connect
from api.assignments import tick
from scripts.local import MIGRATIONS, temporary_cluster


class Operations(APIFixture):
    def test_transfer(self):
        a, b = map(str, self.warehouses)
        row = self.call(
            "coordinator",
            "POST",
            "transfers",
            201,
            origin_id=b,
            destination_id=a,
            origin_owner=self.ids["warehouse2"],
            destination_owner=self.ids["warehouse"],
            scheduled_on="2026-12-19",
            document_ref="ПМ-1",
            items=[{"name": "Керамогранит", "sku": "A", "quantity": 5}],
        )
        url = "transfers/" + row["id"]
        self.call("sales", "GET", url, 404)
        self.call("warehouse", "POST", url + "/send", 403)
        self.call("warehouse", "POST", url + "/receive", 409)
        self.call("warehouse2", "POST", url + "/send")
        self.call("warehouse2", "POST", url + "/send", 409)
        self.call("warehouse2", "POST", url + "/receive", 403)
        self.call("warehouse", "POST", url + "/comments", 201, comment="Проверено")
        self.assertEqual(
            self.call("warehouse", "POST", url + "/receive")["state"], "received"
        )
        self.assertEqual(self.call("warehouse", "GET", "transfers?pending=true"), [])
        self.assertEqual(len(self.call("coordinator", "GET", url + "/history")), 4)
        for role in ["warehouse", "coordinator", "director"]:
            self.assertIn(
                "transfer.sent",
                [n["kind"] for n in self.call(role, "GET", "notifications")],
            )
        self.assertGreater(
            self.call("warehouse", "POST", "notifications/read-all")["updated"], 0
        )
        self.assertEqual(
            self.call("warehouse", "GET", "notifications/unread-count")["count"], 0
        )
        self.assertGreater(
            self.call("director", "GET", "notifications/unread-count")["count"], 0
        )

    def upload(self, role, path, data, mime="application/pdf", expected=201):
        res = self.http.post(
            "/api/" + path + "/files",
            content=data,
            headers={"Authorization": "Bearer " + role, "Content-Type": mime},
        )
        self.assertEqual(res.status_code, expected, res.text)
        return res.json()

    def test_files_and_dispatch(self):
        o = self.call(
            "coordinator",
            "POST",
            "orders",
            201,
            channel="dealer",
            coordinator_id=self.ids["coordinator"],
            items=[
                {
                    "sku": "X",
                    "name": "Tile",
                    "unit": "pack",
                    "quantity": 2,
                    "unit_price": 20,
                }
            ],
        )
        root = "orders/" + o["id"] + "/"
        for i in [1, 2]:
            data = b"%PDF-1.4 " + str(i).encode() + b" %%EOF"
            doc = self.call(
                "coordinator",
                "POST",
                root + "documents",
                201,
                document_key="packing",
                kind="packing",
                storage_key="pack",
                sha256=hashlib.sha256(data).hexdigest(),
            )
            path = "documents/" + doc["id"]
            self.assertEqual(doc["version"], i)
            self.upload("coordinator", path, b"%PDF-1.7 %%EOF", expected=422)
            info = self.upload("coordinator", path, data)
            self.upload("coordinator", path, data, expected=409)
        item = o["items"][0]["id"]
        plan = [{"item_id": item, "planned": 2}]
        j = self.call(
            "coordinator",
            "POST",
            root + "warehouse-jobs",
            201,
            warehouse_id=str(self.warehouses[0]),
            document_version_id=doc["id"],
            ship_on="2026-12-19",
            items=plan,
        )
        job = "warehouse-jobs/" + j["id"]
        self.assertEqual(
            self.call("warehouse2", "GET", "warehouse-jobs?warehouse_code=balashikha"),
            [],
        )
        self.assertEqual(
            self.call("warehouse", "GET", "warehouse-jobs?warehouse_code=balashikha")[
                0
            ]["id"],
            j["id"],
        )
        self.assertEqual(
            self.call("coordinator", "GET", "staff?role=warehouse&warehouse_code=tver")[
                0
            ]["id"],
            self.ids["warehouse2"],
        )
        self.call("warehouse2", "GET", job + "/history", 404)
        self.call("warehouse2", "PATCH", job, 404, state="issue")
        self.call("warehouse", "PATCH", job, state="issue", comment="Бой")
        self.assertEqual(
            self.call("warehouse", "GET", job + "/history")[-1]["comment"], "Бой"
        )
        self.upload("warehouse", job, b"bad", "image/png", 415)
        self.upload("warehouse", job, b"x" * 8388609, expected=413)
        photo = self.upload(
            "warehouse", job, bytes.fromhex("ffd8ff00ffd9"), "image/jpeg"
        )
        for f in (info, photo):
            self.call("warehouse2", "GET", "files/" + f["id"], 404)
            self.assertEqual(
                self.http.get(
                    "/api/files/" + f["id"],
                    headers={"Authorization": "Bearer warehouse"},
                ).status_code,
                200,
            )
        trip = self.call(
            "coordinator",
            "POST",
            root + "shipments",
            201,
            method="courier",
            courier_id=self.ids["courier"],
            items=plan,
        )
        url = "shipments/" + trip["id"]
        self.call("courier", "POST", url + "/receipt", 409, delivered={item: 2})
        for state in ("accepted", "picking", "packed", "shipped"):
            self.call("courier", "POST", url + "/depart", 409)
            self.call("warehouse", "PATCH", job, state=state)
        self.call("courier", "POST", url + "/depart")
        with patch("api.courier026.YUNUS_ID", self.ids["director"]):
            receipt = self.call("courier", "POST", url + "/receipt", delivered={item: 2})
        self.assertEqual(receipt["state"], "delivered")
        # A caught notification SQL error must not roll back an acknowledged receipt.
        with connect() as db:
            row = db.execute(
                """SELECT s.state, i.delivered FROM shipments s JOIN shipment_items i
                   ON i.shipment_id=s.id WHERE s.id=%s AND i.item_id=%s""", (trip["id"], item),
            ).fetchone()
            self.assertEqual((row["state"], row["delivered"]), ("delivered", 2))
            self.assertEqual(db.execute(
                """SELECT COUNT(*) AS n FROM notifications
                   WHERE staff_id=%s AND kind='courier.delivered' AND entity_id=%s""",
                (self.ids["director"], o["id"]),
            ).fetchone()["n"], 1)
        self.assertEqual(
            float(
                self.call(
                    "director",
                    "GET",
                    "reports/managers?start=2000-01-01&end=2099-12-31",
                )[0]["revenue"]
            ),
            40,
        )

    def test_delivery_notice_failure_preserves_open_transaction(self):
        from api import courier026

        def fail_in_db(db, *args, **kwargs):
            db.execute("SELECT 1 / 0")

        with connect() as db:
            db.execute("CREATE TEMP TABLE pending_receipt AS SELECT 2 AS quantity")
            with (
                patch.object(courier026.push, "notify", side_effect=fail_in_db) as notify,
                self.assertLogs(courier026.logger, level="ERROR"),
            ):
                result = courier026.notify_yunus_delivered(
                    db, courier_name="Курьер", cb_or_number="ЦБ-9901", address="Тест",
                    channel="dealer", entity_id=None,
                )
            notify.assert_called_once()
            self.assertEqual(result, ([], 0, False))
            self.assertEqual(db.execute("SELECT quantity FROM pending_receipt").fetchone()["quantity"], 2)

    def test_management(self):
        task = self.call(
            "operations",
            "POST",
            "tasks",
            201,
            owner_id=self.ids["sales"],
            assignees=[self.ids["sales2"]],
            title="Задача",
            department="Отдел",
            steps=["Проверить"],
            due_at="2020-01-01T10:00:00Z",
            recurrence_rule="weekly",
        )
        url = "tasks/" + task["id"]
        self.assertTrue(task["overdue"])
        self.call("courier", "POST", url + "/delay", 404, comment="x")
        self.call("sales", "POST", url + "/delay", comment="Задержка")
        self.call("sales", "PATCH", url, 409, state="review")
        self.call(
            "sales2", "PATCH", url + "/steps/" + task["steps"][0]["id"], done=True
        )
        self.call("sales", "PATCH", url, state="review")
        for state in ["done", "cancelled"]:
            self.call("sales", "PATCH", url, 403, state=state)
        self.assertEqual((tick(), tick()), (1, 0))
        self.assertTrue(self.call("sales", "GET", url)["overdue"])
        self.assertTrue(self.call("director", "PATCH", url, state="done")["late"])
        new = self.call("sales2", "GET", "tasks?state=new")[0]
        self.assertFalse(new["overdue"])
        self.call("director", "PATCH", "tasks/" + new["id"], state="cancelled")
        for role in ("operations", "sales2", "sales"):
            self.assertTrue(
                {"task.created", "task.review", "task.delay"}
                <= {r["kind"] for r in self.call(role, "GET", "notifications")}
            )

    def test_merge_and_handoff(self):
        def client(**kw):
            return self.call(
                "sales", "POST", "clients", 201, name="Организация", kind="dealer", **kw
            )["id"]

        dest = client(inn="1111111111")
        second = client(inn="2222222222")
        src = client(phone="8 999 888 22 33")
        deal = self.call("sales", "POST", "deals", 201, client_id=src)["id"]
        self.call(
            "sales",
            "POST",
            "deals/" + deal + "/handoff",
            201,
            coordinator_id=self.ids["coordinator"],
        )
        self.assertEqual(
            self.call("coordinator", "GET", "handoffs?pending=true")[0]["deal_id"], deal
        )
        self.call("coordinator", "POST", "deals/" + deal + "/accept")
        self.assertFalse(self.call("coordinator", "GET", "handoffs?pending=true"))
        self.call(
            "coordinator",
            "POST",
            "orders",
            201,
            channel="dealer",
            coordinator_id=self.ids["coordinator"],
            deal_id=deal,
            client_id=src,
            items=[
                {"sku": "x", "unit": "уп", "name": "x", "quantity": 1, "unit_price": 50}
            ],
        )
        self.call(
            "director",
            "POST",
            "tasks",
            201,
            client_id=src,
            title="Звонок",
            owner_id=self.ids["sales"],
        )
        self.call("sales", "DELETE", "clients/" + src, 204)
        path = "clients/duplicates?phone=79998882233"
        self.assertFalse(self.call("sales2", "GET", path))
        self.assertTrue(self.call("sales", "GET", path)[0]["archived"])
        url = "clients/" + dest + "/merge"
        self.call("sales", "POST", url, 403, source_id=src, confirm=True)
        self.call("director", "POST", url, 409, source_id=second, confirm=True)
        self.call("director", "POST", url, 422, source_id=src, confirm=False)
        self.call("director", "POST", url, source_id=src, confirm=True)
        for table in ["tasks", "deals", "orders", "activity", "contacts"]:
            with connect() as db:
                self.assertTrue(
                    db.execute(
                        f"SELECT 1 FROM {table} WHERE client_id=%s", (dest,)
                    ).fetchone()
                )
        self.assertEqual(self.call("sales", "GET", path)[0]["id"], dest)

    def test_conversion_and_period(self):
        with connect() as db:
            cid = db.execute(
                "INSERT INTO clients(name,kind,manager_id,first_contact) VALUES('Demo','dealer',%s,'2019-01-01') RETURNING id",
                (self.ids["sales"],),
            ).fetchone()["id"]
            for stage in ("won", "lost"):
                db.execute(
                    "INSERT INTO deals(client_id,manager_id,stage,created_at) VALUES(%s,%s,%s,'2019-01-01')",
                    (cid, self.ids["sales"], stage),
                )
        period = "?start=2019-01-01&end=2019-02-28"
        result = self.call("director", "GET", "reports/funnel" + period)
        self.assertEqual(len(result), 2)
        self.assertEqual(float(result[0]["conversion_pct"]), 50)
        self.assertEqual(
            self.call("director", "GET", "reports/inactive" + period)[0]["id"], str(cid)
        )
        self.call(
            "director", "GET", "reports/funnel?start=2019-02-28&end=2019-01-01", 422
        )

    def test_reports(self):
        with connect() as db:
            db.execute(
                "INSERT INTO tasks(title,author_id,owner_id,department) SELECT 'a',id,id,' =SUM(1)' FROM staff LIMIT 1"
            )
        period = "?start=2000-01-01&end=2099-12-31"
        for kind in (
            "customers",
            "managers",
            "funnel",
            "refusals",
            "inactive",
            "departments",
            "employees",
            "orders",
            "transfers",
        ):
            path = "reports/" + kind
            self.call("director", "GET", path + period)
            self.call("warehouse", "GET", path + period, 403)
            res = self.http.get(
                "/api/" + path + "/csv" + period,
                headers={"Authorization": "Bearer operations"},
            )
            self.assertEqual(res.status_code, 200)
            if kind == "departments":
                self.assertIn("' =SUM", res.text)

    def test_cash_link(self):
        entry = self.call(
            "director",
            "POST",
            "cashbooks/yauza/entries",
            201,
            entry_date="2026-12-19",
            category="Продажа",
            op_type="income",
            income_rub=20,
        )
        url = "cashbook-entries/" + entry["id"]
        self.call("sales", "GET", url, 404)
        self.assertEqual(
            self.call("operations", "GET", url),
            {"cashbook_code": "yauza", "year": 2026, "month": 12},
        )


# Upgrade tests create their own cluster. Avoid nesting it inside the API fixture.
class UpgradeOperations(unittest.TestCase):
    def test_upgrade_007(self):
        with temporary_cluster() as cluster, tempfile.TemporaryDirectory() as d:
            for file in MIGRATIONS.glob("00[1-7]*.sql"):
                Path(d, file.name).write_bytes(file.read_bytes())
            with patch("scripts.local.MIGRATIONS", Path(d)):
                cluster.migrate()
            cluster.sql("""INSERT INTO crm.staff(identity_subject,display_name) VALUES('u','U');
    INSERT INTO crm.tasks(author_id,owner_id,title) SELECT id,id,'legacy' FROM crm.staff;
    INSERT INTO crm.notifications(staff_id,message) SELECT id,'legacy' FROM crm.staff""")
            cluster.migrate()
            cluster.migrate()
            self.assertEqual(
                cluster.sql(
                    "SELECT title||message FROM crm.tasks CROSS JOIN crm.notifications"
                ),
                "legacylegacy",
            )
            self.assertTrue(cluster.ready())
