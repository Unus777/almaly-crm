import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.rest import app
from scripts.issue_bridge_token import issue
from scripts.local import temporary_cluster

OZON = {
    "source": "ozon_almaly",
    "account_key": "A",
    "posting_number": "101-1",
    "event_key": "first",
    "revision": 1,
}
DEALER = {
    "source": "dealers_sheet",
    "account_key": "D",
    "dealer_row_id": "DL-73",
    "event_key": "d1",
    "revision": 1,
}


class DeliveryBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cluster.migrate()
        dsn = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ, CRM_DATABASE_URL=dsn))
        cls.http = cls.enterClassContext(TestClient(app))
        cls.ids = {}
        with connect() as db:
            for subject, role in [
                ("director", "director"),
                ("coordinator", "coordinator"),
                ("rashad", "courier"),
                ("mikhail", "courier"),
            ]:
                uid = db.execute(
                    "INSERT INTO staff(identity_subject,display_name) VALUES (%s,%s) RETURNING id",
                    (subject, subject),
                ).fetchone()["id"]
                cls.ids[subject] = str(uid)
                db.execute("INSERT INTO staff_roles VALUES(%s,%s)", (uid, role))
                db.execute(
                    "INSERT INTO api_tokens VALUES(%s,%s,now()+interval '1 hour')",
                    (hashlib.sha256(subject.encode()).hexdigest(), uid),
                )
        cls.receiver = issue("receiver", ["ingest"])
        cls.worker = issue("worker", ["outbox"])
        cls.monitor = issue("monitor", ["status"])

    def setUp(self):
        with connect() as db:
            db.execute("TRUNCATE orders,bridge_errors CASCADE")

    def call(self, token, verb, path, expected=200, data=None):
        response = self.http.request(
            verb, "/api/" + path, headers={"Authorization": "Bearer " + token}, json=data
        )
        self.assertEqual(response.status_code, expected, (verb, path, response.text))
        return response.json()

    def ingest(self, body, expected=200):
        return self.call(self.receiver, "POST", "bridge/ingest", expected, body)

    def report(self):
        return self.call(self.monitor, "GET", "bridge/status")

    def pending(self):
        return self.call(self.worker, "GET", "bridge/outbox?status=pending")

    def test_parallel_retries_and_sources(self):
        bot = OZON | {
            "source": "maxbot",
            "origin_source": "ozon_almaly",
            "rub_per_m2": "1340.25",
            "net_profit_rub": "-103.75",
            "address": "предварительный",
        }
        sheet = OZON | {
            "address": "Москва",
            "courier_id": "rashad",
            "lat": "55.75",
            "lng": "37.6",
            "packs": "3 уп + 4 уп",
            "weight_kg": "201.45",
            "m2": "10.08",
            "phone": "+7000",
            "recipient": "Иван",
            "date": "2026-12-20",
            "window": "10–12",
            "number_1c": "ЦБ-1",
            "status": "назначен",
        }
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(self.ingest, [bot, sheet] * 3))
        self.assertCountEqual([r["outcome"] for r in results], ["applied"] * 2 + ["duplicate"] * 4)
        self.assertEqual(len({r["order_id"] for r in results}), 1)
        self.assertEqual(len({r["shipment_id"] for r in results}), 1)
        with connect() as db:
            for table, n in [
                ("orders", 1),
                ("shipments", 1),
                ("activity", 2),
                ("processed_events", 2),
                ("order_links", 2),
                ("shipment_links", 2),
            ]:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()["count"], n)
        self.ingest(bot | {"event_key": "b2", "revision": 2, "address": "чужая правка"})
        self.ingest(OZON | {"event_key": "s3", "revision": 3, "rub_per_m2": 0})
        self.assertEqual(
            self.ingest(OZON | {"event_key": "s2", "revision": 2, "address": None})["outcome"], "stale"
        )
        row = self.call("rashad", "GET", "shipments/" + results[0]["shipment_id"])
        self.assertEqual(
            (row["address"], row["packs_text"], row["delivery_window"]),
            ("Москва", "3 уп + 4 уп", "10–12"),
        )
        self.assertNotIn("net_profit_rub", row)
        metrics = self.call("director", "GET", "orders/" + results[0]["order_id"])["delivery_metrics"][0]
        self.assertEqual((metrics["net_profit_rub"], metrics["rub_per_m2"]), ("-103.75", "1340.25"))
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.report()["ozon_orders"], 1)

    def test_revoke_and_order_rollback(self):
        temporary = issue("short-lived", ["status"])
        with connect() as db:
            row = db.execute("SELECT digest FROM bridge_tokens WHERE label='short-lived'").fetchone()
            self.assertEqual(row["digest"], hashlib.sha256(temporary.encode()).hexdigest())
            db.execute("UPDATE bridge_tokens SET expires_at=now() WHERE digest=%s", (row["digest"],))
        self.call(temporary, "GET", "bridge/status", 401)
        r = self.ingest(OZON)
        with connect() as db:
            db.execute("UPDATE orders SET state='cancelled' WHERE id=%s", (r["order_id"],))
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()["count"], 1)
            db.rollback()
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.call("director", "GET", "orders/" + r["order_id"])["state"], "open")

    def test_scope_and_error_rollback(self):
        scoped = issue("sheet", ["ingest"], source="dealers_sheet", account="D")
        self.call(scoped, "POST", "bridge/ingest", 403, OZON)
        self.call(scoped, "POST", "bridge/ingest", 403, DEALER | {"account_key": "other"})
        self.call(scoped, "GET", "bridge/outbox", 403)
        self.call(self.monitor, "POST", "bridge/ingest", 403, OZON)
        self.call(self.worker, "GET", "auth/me", 401)
        self.call("director", "GET", "bridge/status", 401)
        self.assertEqual(self.http.get("/api/bridge/status").status_code, 401)
        self.assertIsNone(self.report()["last_sync_at"])
        self.ingest(OZON | {"courier_id": "missing"}, 422)
        self.ingest(OZON | {"status": "неизвестный"}, 422)
        self.assertEqual(self.report()["last_error"], "unknown_status")
        self.assertEqual(self.report()["ozon_orders"], 0)
        self.ingest(OZON)
        self.ingest(OZON | {"address": "замена"}, 409)
        self.call(scoped, "POST", "bridge/ingest", 200, DEALER)
        report = self.report()
        self.assertEqual((report["ozon_orders"], report["dealer_orders"], report["errors"]), (1, 1, 3))
        self.assertIsNotNone(report["last_sync_at"])
        self.assertIsNotNone(report["last_error_at"])

    def test_validation_and_first_dealer_echo(self):
        self.ingest(DEALER | {"lat": 55}, 422)
        self.assertEqual(self.report()["last_error"], "invalid_fields")
        order = self.call(
            "coordinator",
            "POST",
            "orders",
            201,
            {
                "channel": "Дилеры",
                "coordinator_id": self.ids["coordinator"],
                "items": [
                    {"sku": "X", "name": "Плитка", "unit": "уп", "quantity": 10, "unit_price": 500}
                ],
            },
        )
        self.call(
            "director",
            "POST",
            "orders/" + order["id"] + "/documents",
            201,
            {
                "document_key": "invoice",
                "kind": "packing",
                "sha256": "e" * 64,
                "storage_key": "private/2.pdf",
                "number_1c": "ЦБ-73",
                "packs_text": "итого 10 уп, Вес 1С 50 кг",
            },
        )
        body = DEALER | {"outbox_id": self.pending()[0]["id"], "packs": "только 3 уп"}
        result = self.ingest(body)
        self.assertEqual(result["order_id"], order["id"])
        self.assertEqual(self.ingest(body)["outcome"], "duplicate")
        self.ingest(body | {"account_key": "other"}, 409)
        self.assertEqual(
            self.call("director", "GET", "shipments/" + result["shipment_id"])["number_1c"], "ЦБ-73"
        )
        self.assertEqual(len(self.pending()), 1)

    def test_account_boundaries_and_split_sale(self):
        a = self.ingest(OZON | {"external_order_id": "sale"})
        b = self.ingest(
            OZON | {"event_key": "second", "posting_number": "101-2", "external_order_id": "sale"}
        )
        self.assertEqual(a["order_id"], b["order_id"])
        self.assertNotEqual(a["shipment_id"], b["shipment_id"])
        self.ingest(OZON | {"source": "ozon_remi"})
        self.ingest(OZON | {"account_key": "B"})
        self.assertEqual(self.report()["ozon_orders"], 3)

    def test_pdf_is_immutable(self):
        text = "А 3 уп, Б 2 уп, итого 5 уп, Вес 1С 101 кг"
        fields = {"number_1c": "УУЦБ-1", "packs_text": text, "weight_kg": 101}
        r = self.ingest(DEALER | {"packs": "3 уп", "weight_kg": 20})
        doc = self.call(
            "director",
            "POST",
            f"orders/{r['order_id']}/documents",
            201,
            fields
            | {
                "document_key": "packing",
                "kind": "packing",
                "sha256": "f" * 64,
                "storage_key": "private/1.pdf",
                "parsed_lines": [{"sku": "A", "quantity": 3}, {"sku": "B", "quantity": 2}],
            },
        )
        self.ingest(
            DEALER
            | {
                "event_key": "d2",
                "revision": 2,
                "packs": "3 уп",
                "number_1c": None,
                "weight_kg": 0,
                "address": "Тверь",
            }
        )
        self.assertEqual(self.call("director", "GET", "documents?order_id=" + r["order_id"]), [doc])
        row = self.call("director", "GET", "shipments/" + r["shipment_id"])
        self.assertEqual(
            (row["address"], row["packs_text"], row["number_1c"]), ("Тверь", text, "УУЦБ-1")
        )

        self.assertEqual(float(row["weight_kg"]), 101)

    def test_lock_transfer_ack_and_status(self):
        r = self.ingest(DEALER | {"courier_id": "mikhail"})
        path = "shipments/" + r["shipment_id"]
        for _ in range(2):
            self.call(
                "director",
                "PUT",
                path + "/courier",
                200,
                {"courier_id": self.ids["rashad"], "mode": "manual"},
            )
        self.ingest(
            DEALER | {"courier_id": "mikhail", "event_key": "d2", "revision": 2, "address": "Яуза"}
        )
        row = self.call("rashad", "GET", path)
        self.assertTrue(row["courier_locked"])
        self.assertEqual((row["courier_id"], row["address"]), (self.ids["rashad"], "Яуза"))
        req = self.call(
            "rashad",
            "POST",
            path + "/transfer-requests",
            201,
            {"target_id": self.ids["mikhail"], "reason": "Маршрут"},
        )
        self.call(
            "director",
            "POST",
            "transfer-requests/" + req["id"] + "/decision",
            200,
            {"state": "approved"},
        )
        self.ingest(DEALER | {"courier_id": None, "event_key": "d3", "revision": 3})
        self.assertTrue(self.call("mikhail", "GET", path)["courier_locked"])
        queue = self.pending()
        self.assertEqual([x["event_type"] for x in queue], ["shipment.assigned", "transfer.approved"])
        self.assertEqual([x["payload"]["courier_subject"] for x in queue], ["rashad", "mikhail"])
        self.assertEqual(queue[1]["payload"]["request_id"], req["id"])
        self.assertEqual(self.report()["pending"], 2)
        ack = "bridge/outbox/" + queue[0]["id"] + "/ack"
        self.call(self.receiver, "POST", ack, 403)
        first = self.call(self.worker, "POST", ack)
        self.assertEqual(first, self.call(self.worker, "POST", ack))
        self.assertEqual(self.pending(), queue[1:])
        self.assertEqual(self.report()["published"], 1)
        self.call(self.worker, "POST", f"bridge/outbox/{uuid4()}/ack", 404)
        self.call("mikhail", "POST", path + "/depart")
        self.assertEqual(self.pending()[-1]["payload"]["state"], "in_transit")
        self.ingest(DEALER | {"event_key": "d4", "revision": 4, "status": "planned"}, 409)

    def test_crm_dealer_roundtrip_partial_and_status(self):
        order = self.call(
            "coordinator",
            "POST",
            "orders",
            201,
            {
                "channel": "dealer",
                "coordinator_id": self.ids["coordinator"],
                "items": [
                    {"sku": "X", "name": "Плитка", "unit": "уп", "quantity": 10, "unit_price": 500}
                ],
            },
        )
        oid = order["id"]
        item = order["items"][0]["id"]
        created = self.pending()[0]
        self.assertEqual(created["event_type"], "dealer.created")
        self.assertEqual(created["payload"]["items"][0]["id"], item)
        ship = self.call(
            "coordinator",
            "POST",
            f"orders/{oid}/shipments",
            201,
            {"method": "courier", "items": [{"item_id": item, "planned": 10}]},
        )
        self.ingest(DEALER | {"outbox_id": created["id"]}, 409)
        echo = DEALER | {"outbox_id": self.pending()[-1]["id"], "status": "partial"}
        self.ingest(echo, 422)
        self.ingest(echo | {"delivered": {item: 6}},409)
        with connect() as db:
            doc=db.execute("""INSERT INTO document_versions(order_id,document_key,version,kind,storage_key,sha256)
                VALUES(%s,'packing',1,'packing','test',repeat('a',64)) RETURNING id""",(oid,)).fetchone()
            job=db.execute("""INSERT INTO warehouse_jobs(order_id,warehouse_id,document_version_id,ship_on,state)
                SELECT %s,id,%s,current_date,'shipped' FROM warehouses LIMIT 1 RETURNING id""",(oid,doc["id"])).fetchone()
            db.execute("INSERT INTO warehouse_job_items VALUES(%s,%s,%s,10,10)",(job["id"],oid,item))
        r = self.ingest(echo | {"delivered": {item: 6}})
        self.assertEqual((r["order_id"], r["shipment_id"]), (oid, ship["id"]))
        row = self.call("director", "GET", "shipments/" + ship["id"])
        self.assertEqual(float(row["items"][0]["delivered"]), 6)
        with connect() as db:
            db.execute("UPDATE orders SET state='closed' WHERE id=%s", (oid,))
        self.assertEqual(
            [x["event_type"] for x in self.pending()],
            ["dealer.created", "shipment.created", "order.status_changed"],
        )
