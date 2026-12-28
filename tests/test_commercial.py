import unittest
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from test_api import APIFixture

from api.access import connect
from scripts.local import MIGRATIONS, temporary_cluster

PERIOD = "?start=2000-01-01&end=2099-12-31"


class Commercial(APIFixture):
    def customer(self, **fields):
        return self.call(
            "sales", "POST", "clients", 201, name="Фирма", kind="dealer", **fields
        )["id"]

    def order(self, **fields):
        return self.call(
            "director",
            "POST",
            "orders",
            201,
            channel="showroom",
            coordinator_id=self.ids["coordinator"],
            items=[
                {
                    "name": "Плитка",
                    "sku": "T",
                    "unit": "уп.",
                    "quantity": 4,
                    "unit_price": 25,
                }
            ],
            **fields,
        )

    def test_clients(self):
        cid = self.customer(
            contact_person="А",
            email="a@example.org",
            region="МО",
            address="ул.",
            company_details={"ИНН": "1234567890"},
            first_contact="2026-01-01",
            next_contact_at="2026-02-01T10:00:00Z",
            comment="Звонок",
        )
        path = "clients/" + cid
        r = self.call("sales", "PATCH", path, comment="Запрос")
        self.assertEqual(r["inn"], "1234567890")
        self.assertEqual(r["contact_person"], "А")
        self.call(
            "sales", "PATCH", path, company_details={"inn": "1234567891"}, status=409
        )
        other = self.customer()
        contact = self.call(
            "sales", "POST", path + "/contacts", 201, name="Б", phone="79991234567"
        )
        sub = "/contacts/" + contact["id"]
        self.call("sales", "DELETE", "clients/" + other + sub, 404)
        self.call("sales2", "PATCH", path + sub, 404, name="В")
        self.call("sales", "PATCH", path + sub, name="В")
        self.assertEqual(self.call("sales", "GET", path + "/contacts")[0]["name"], "В")
        self.call("sales", "POST", path + "/comments", 201, comment="Ждём ответ")
        self.assertEqual(
            self.call("sales", "GET", path + "/history")[0]["details"]["comment"],
            "Ждём ответ",
        )
        for suffix in ("contacts", "history", "summary"):
            self.call("sales2", "GET", path + "/" + suffix, 404)
        self.call("sales", "DELETE", path + sub, 204)
        self.assertEqual(self.call("sales", "GET", path + "/contacts"), [])
        self.call(
            "sales", "GET", path + "/summary?start=2027-01-01&end=2026-01-01", 422
        )

    def test_totals(self):
        order = self.order()
        self.assertEqual(Decimal(order["total_rub"]), 100)
        oid = order["id"]
        with connect() as db:
            db.execute(
                "INSERT INTO order_items(order_id,sku,name,unit,quantity) VALUES(%s,'x','Клей','кг',7)",
                (oid,),
            )
        page = self.call("director", "GET", "orders?channel=showroom")
        r = next(i for i in page if i["id"] == oid)
        self.assertEqual(Decimal(r["packs_count"]), 4)
        self.assertEqual(r["items_count"], 2)
        self.assertIn("Клей", r["items_summary"])
        self.assertTrue(r["has_unpriced"])
        self.assertIsNone(r["remaining_rub"])
        self.assertIsNone(r["total_rub"])

    def test_cashbook_order(self):
        oid = self.order()["id"]
        url = "cashbooks/yauza/entries"
        body = {
            "entry_date": "2026-03-07",
            "op_type": "income",
            "category": "Продажа",
            "pay_method": "Наличные",
            "order_id": oid,
            "income_rub": 40,
        }
        self.call("director", "POST", url, 201, **body)
        self.assertEqual(self.call("director", "GET", "payments?order_id=" + oid), [])
        body.update(record_order_payment=True)
        self.call("director", "POST", url, 422, **body)
        body["idempotency_key"] = str(uuid4())
        self.call("sales", "POST", url, 404, **body)
        with ThreadPoolExecutor(2) as pool:
            receipts = list(
                pool.map(
                    lambda _: self.call("director", "POST", url, 201, **body), range(2)
                )
            )
        self.assertEqual(receipts[0]["id"], receipts[1]["id"])
        self.call("director", "POST", url, 409, **(body | {"income_rub": 80}))
        key = receipts[0]["id"]
        payments = self.call("director", "GET", "payments?order_id=" + oid)
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["cashbook_entry_id"], key)
        self.assertEqual(
            Decimal(self.call("director", "GET", "orders/" + oid)["remaining_rub"]), 60
        )
        self.call("director", "PATCH", "cashbook-entries/" + key, 409, order_id=None)
        self.call("director", "PATCH", "cashbook-entries/" + key, 409, income_rub=120)
        self.call("director", "PATCH", "cashbook-entries/" + key, income_rub=60)
        self.call(
            "director", "POST", url, 201, **(body | {"idempotency_key": str(uuid4())})
        )
        result = self.call("director", "GET", "orders/" + oid)
        self.assertEqual(result["payment_state"], "paid")
        self.assertEqual(Decimal(result["paid_rub"]), 100)
        self.call(
            "director",
            "POST",
            "orders/" + oid + "/payments",
            409,
            amount=40,
            method="cash",
            paid_on=body["entry_date"],
        )
        self.call(
            "director", "POST", url, 409, **(body | {"idempotency_key": str(uuid4())})
        )
        with connect() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) n FROM cashbook_entries WHERE order_id=%s", (oid,)
                ).fetchone()["n"],
                3,
            )

    def test_task_edit(self):
        task = self.call(
            "director",
            "POST",
            "tasks",
            201,
            owner_id=self.ids["sales"],
            title="Задача",
            assignees=[self.ids["warehouse"]],
            due_at="2090-01-01T12:00:00Z",
            recurrence_rule="daily",
        )
        path = "tasks/" + task["id"]
        self.call("sales", "PATCH", path, 403, priority=1)
        self.call("director", "PATCH", path, 422, assignees=[str(uuid4())])
        self.call(
            "operations",
            "PATCH",
            path,
            title="Изменение",
            department="Розница",
            priority=1,
            expected_result="Отчёт",
            due_at="2091-02-01T12:00:00Z",
            assignees=[self.ids["courier"]],
        )
        self.call("warehouse", "GET", path, 404)
        row = self.call("courier", "GET", path)
        self.assertEqual(row["title"], "Изменение")
        self.assertEqual(row["assignees"], [{"staff_id": self.ids["courier"]}])
        self.assertEqual(
            self.call("director", "GET", path + "/history")[-1]["action"], "edited"
        )
        with connect() as db:
            self.assertTrue(
                db.execute(
                    "SELECT next_run=due_at ok FROM tasks WHERE id=%s", (task["id"],)
                ).fetchone()["ok"]
            )
        self.call("director", "PATCH", path, state="cancelled")
        self.call("director", "PATCH", path, 409, title="Снова")

    def test_move(self):
        r = self.call(
            "coordinator",
            "POST",
            "transfers",
            201,
            origin_id=str(self.warehouses[0]),
            destination_id=str(self.warehouses[1]),
            origin_owner=self.ids["warehouse"],
            destination_owner=self.ids["warehouse2"],
            scheduled_on="2026-12-20",
            document_ref="009",
            items=[{"sku": "T", "name": "Плитка", "quantity": 5}],
        )
        for move in [
            r,
            self.call("warehouse", "GET", "transfers")[0],
            self.call("warehouse2", "GET", "transfers/" + r["id"]),
        ]:
            self.assertEqual(move["origin_name"], "Балашиха")
            self.assertEqual(move["destination_code"], "tver")
            self.assertEqual(move["destination_owner_name"], "warehouse2")
        self.assertEqual(len(self.call("warehouse", "GET", "warehouses")), 1)

    def test_warehouse_trip_and_sales(self):
        cid = self.customer()
        order = self.order(client_id=cid)
        root = "orders/" + order["id"] + "/"
        item = order["items"][0]["id"]
        plan = [{"item_id": item, "planned": 4}]
        doc = self.call(
            "coordinator",
            "POST",
            root + "documents",
            201,
            document_key="packing",
            kind="packing",
            sha256="b" * 64,
            storage_key="test/v1",
        )
        payload = {
            "warehouse_id": str(self.warehouses[0]),
            "instructions": "Две палеты",
            "ship_on": "2026-03-01",
            "document_version_id": doc["id"],
            "items": plan,
        }
        self.call(
            "coordinator",
            "POST",
            root + "warehouse-jobs",
            422,
            assignee_id=self.ids["warehouse2"],
            **payload,
        )
        job = self.call(
            "coordinator",
            "POST",
            root + "warehouse-jobs",
            201,
            assignee_id=self.ids["warehouse"],
            **payload,
        )
        self.assertEqual(job["instructions"], "Две палеты")
        for state in ("issue", "accepted", "picking", "packed", "shipped"):
            self.call("warehouse", "PATCH", "warehouse-jobs/" + job["id"], state=state)
        for role, expected in [
            ("warehouse", {"warehouse.created"}),
            ("warehouse2", set()),
            ("coordinator", {"warehouse.issue", "warehouse.shipped"}),
        ]:
            events = self.call(role, "GET", "notifications")
            self.assertEqual(
                {e["kind"] for e in events if e["entity_id"] == job["id"]}, expected
            )
        sh = self.call(
            "coordinator",
            "POST",
            root + "shipments",
            201,
            method="courier",
            items=plan,
            courier_id=self.ids["courier"],
            delivery_window="10–12",
            comment="Звонить",
            address="A",
            lat=55,
            lng=37,
        )
        path = "shipments/" + sh["id"]
        self.call("courier", "PATCH", path, 403, comment="B")
        self.call("director", "PATCH", path, 422, courier_locked=False)
        r = self.call(
            "coordinator",
            "PATCH",
            path,
            address="B",
            delivery_window="11–13",
            comment="За час",
        )
        self.assertIsNone(r["lat"])
        self.assertTrue(r["courier_locked"])
        self.assertEqual(r["delivery_window"], "11–13")
        self.call("courier", "POST", path + "/receipt", delivered={item: 3})
        self.call("coordinator", "PATCH", path, 409, address="C")
        url = "clients/" + cid + "/summary"
        self.assertEqual(
            Decimal(self.call("sales", "GET", url + PERIOD)["revenue"]), 75
        )
        self.assertEqual(
            self.call("sales", "GET", url + "?end=1999-01-01")["orders"], 0
        )
        for report in ("managers", "customers"):
            results = self.call("director", "GET", "reports/" + report + PERIOD)
            self.assertEqual(results[0]["new_clients"], 1)
            self.assertEqual(Decimal(results[0]["avg_check_rub"]), 75)
        wh = self.call("director", "GET", "reports/warehouse_times" + PERIOD)
        self.assertEqual(wh[0]["shipped_jobs"], 1)
        self.assertIsNotNone(wh[0]["avg_assembly_minutes"])

    def test_reports(self):
        cid = self.customer()
        for i in range(2):
            did = self.call("sales", "POST", "deals", 201, client_id=cid)["id"]
            self.call(
                "sales", "PATCH", "deals/" + did, stage="contact" if i else "lost"
            )
        rows = self.call("director", "GET", "reports/funnel" + PERIOD)
        self.assertEqual(rows[0]["next_stage"], "contact")
        self.assertEqual(Decimal(rows[0]["step_conversion_pct"]), 50)
        self.assertEqual(rows[0]["advanced"], 1)
        self.order(client_id=cid)
        for kind in ("active_clients", "order_statuses", "warehouse_times"):
            path = "reports/" + kind
            self.call("sales", "GET", path + PERIOD, 403)
            self.assertTrue(self.call("operations", "GET", path + PERIOD))
            response = self.http.get(
                "/api/" + path + "/csv" + PERIOD,
                headers={"Authorization": "Bearer director"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))

    def test_scoped_cashier(self):
        order = self.order(client_id=self.customer())
        with connect() as db:
            db.execute(
                "INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code='tver'",
                (self.ids["sales"],),
            )
        url = "cashbooks/tver/entries"
        body = {
            "entry_date": "2026-03-07",
            "op_type": "income",
            "category": "Продажа",
            "pay_method": "Наличные",
            "order_id": order["id"],
            "income_rub": 35,
            "record_order_payment": True,
            "idempotency_key": str(uuid4()),
        }
        self.call(
            "sales", "POST", url, 404, **(body | {"order_id": self.order()["id"]})
        )
        entry = self.call("sales", "POST", url, 201, **body)
        path = "cashbook-entries/" + entry["id"]
        self.call("sales", "PATCH", path, 403, income_rub=45)
        self.call("sales", "POST", path + "/correction-request", reason="Уточнение")
        self.call("director", "POST", path + "/correction-decision", approved=True)
        self.call("sales", "PATCH", path, income_rub=45)
        self.assertEqual(
            Decimal(self.call("sales", "GET", "orders/" + order["id"])["paid_rub"]), 45
        )

    def test_repeat_customers(self):
        cid = self.customer()
        orders = [self.order(client_id=cid) for _ in range(2)]

        def receipt(order, year):
            with connect() as db:
                trip = db.execute(
                    """INSERT INTO shipments(order_id,method,state,completed_at)
                  VALUES(%s,'pickup','partial',%s) RETURNING id""",
                    (order["id"], f"{year}-03-01"),
                ).fetchone()
                db.execute(
                    "INSERT INTO shipment_items VALUES(%s,%s,%s,1,1)",
                    (trip["id"], order["id"], order["items"][0]["id"]),
                )

        receipt(orders[0], 1990)
        receipt(orders[0], 1991)
        path = "reports/customers?start=1991-01-01&end=1991-12-31"
        self.assertEqual(self.call("director", "GET", path)[0]["repeat_clients"], 0)
        receipt(orders[1], 1991)
        result = self.call("director", "GET", path)[0]
        self.assertEqual((result["new_clients"], result["repeat_clients"]), (0, 1))

    def test_scoped_order_comments(self):
        order = self.order(client_id=self.customer())
        url = f"orders/{order['id']}/comments"
        entry = self.call("sales", "POST", url, 201, comment="Уточнить время")
        self.assertEqual(entry["event_type"], "order.comment")
        for role in ("sales2", "warehouse", "courier"):
            self.call(role, "POST", url, 404, comment="Чужой")
            self.assertEqual(
                self.call(role, "GET", "activity?order_id=" + order["id"]), []
            )
        history = self.call("coordinator", "GET", "activity?order_id=" + order["id"])
        self.assertEqual(history[-1]["details"]["comment"], "Уточнить время")


# Upgrade tests create their own cluster. Avoid nesting it inside the API fixture.
class UpgradeCommercial(unittest.TestCase):
    def test_upgrade_008(self):
        with temporary_cluster() as cluster, tempfile.TemporaryDirectory() as d:
            for file in MIGRATIONS.glob("00[1-8]*.sql"):
                Path(d, file.name).write_bytes(file.read_bytes())
            with patch("scripts.local.MIGRATIONS", Path(d)):
                cluster.migrate()
            cluster.sql("""INSERT INTO crm.staff(identity_subject,display_name) VALUES('u','U');
                INSERT INTO crm.clients(name,kind,manager_id) SELECT 'a','b',id FROM crm.staff;
                INSERT INTO crm.deals(client_id,manager_id,stage) SELECT id,manager_id,'interested' FROM crm.clients;""")
            cluster.migrate()
            cluster.migrate()
            self.assertTrue(cluster.ready())
            self.assertEqual(
                cluster.sql(
                    "SELECT stage FROM crm.deal_stage_history WHERE snapshot AND previous_stage IS NULL"
                ),
                "interested",
            )
