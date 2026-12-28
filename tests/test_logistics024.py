import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

from api.access import connect
from scripts import live_sources
from scripts import logistics024 as logic
from tests import test_sources020 as base


class Safety(unittest.TestCase):
    @patch.object(logic, "FBS_WH", "12345")
    def test_isolation(self):
        r = {
            "number": "12",
            "channel": "Ozon",
            "active": True,
            "status": "Новый",
            "delivery": True,
            "different": True,
            "market": "delivered",
            "items": [{"offer": "sku", "price": "3500"}],
            "driver": "A",
        }
        board = {"rows": [r]}
        p = live_sources.order_ozon(
            {
                "posting_number": "12",
                "status": "delivering",
                "substatus": "posting_conditionally_delivered",
                "delivery_method": {"warehouse_id": 12345},
            }
        )
        self.assertEqual(p["status"], "delivered")
        logic.project(board, {}, {"orders": [p]})
        self.assertTrue(r["fbs"])
        self.assertFalse(r["active"] or r["different"])
        self.assertFalse(logic.restrict(deepcopy(board), "courier", {})["rows"])
        r.update(
            fbs=False,
            trip024={
                "price": "120",
                "cash": "300",
                "pay": "110",
                "driverNote": "2",
                "secret": "x",
            },
        )
        copy = logic.restrict(deepcopy(board), "courier", {})["rows"][0]
        self.assertNotIn("unit024", copy)
        self.assertEqual(
            copy["trip024"], {"price": "120", "cash": "300", "pay": "110", "driverNote": "2"}
        )
        # The courier sees the trip fee, not the commercial unit price.
        self.assertEqual(
            logic.restrict(deepcopy(board), "office", {})["rows"][0]["trip024"],
            {"price": "120", "cash": "300", "driverNote": "2"},
        )
        self.assertEqual(
            logic.restrict(deepcopy(board), "sales", {})["rows"][0]["trip024"],
            {"cash": "300", "driverNote": "2"},
        )

    @patch.object(logic, "FBS_WH", "12345")
    def test_hide_fbs_keep_rfbs_for_all_profiles(self):
        def posting(number, method):
            return {"channel": "Ozon", "number": number,
                    **logic.metadata({"delivery_method": method})}

        rows = [
            posting("fbs-id", {"warehouse_id": 12345}),
            posting("fbs-name", {"warehouse": "FBS Алмалы (Плитка 60×60 Розница)"}),
            posting("blocked", {}),
            posting("rfbs", {"warehouse_id": 67890, "warehouse": "rFBS"}),
        ]
        for role in ("director", "operations", "yunus", "coordinator", "office", "sales",
                     "warehouse", "courier", "courier2"):
            with self.subTest(role=role):
                board = logic.restrict({"rows": rows}, role, {"blocked": {"blocked": True}})
                self.assertEqual([r["number"] for r in board["rows"]], ["rfbs"])

    def test_packing_guard(self):
        summary = {"cb": "ЦБ-42", "packs": "2 уп. | Вес 1С: 70 кг"}
        for ref in ("ЦБ-42 + ЦБ-2", "УУЦБ-42", "ЦБ-43"):
            row = {"number": "DL-1", "cb": ref, "packs": "1 уп"}
            logic.recover(row, summary)
            self.assertIn("invoiceReview", row)
            self.assertEqual(row["packs"], "1 уп")
        row = {"number": "DL-1", "cb": "DL-1", "packs": ""}
        logic.recover(row, summary)
        self.assertTrue(row["inferredCb"])
        self.assertEqual(row["packs"], summary["packs"])

    def test_repeated_key(self):
        row = {"channel": "Дилеры", "number": "A", "id": "a"}
        with self.assertRaises(ValueError):
            logic.reconcile(None, {"rows": [row, row]})


class Repeat(unittest.TestCase):
    setUpClass = classmethod(base.SourcesTest.setUpClass.__func__)
    call = base.SourcesTest.call

    def test_simultaneous_open(self):
        data = base.source_data()
        data["ozonAt"] = datetime.now(UTC).isoformat()
        r = {
            "number": "120-1",
            "id": "a" * 32,
            "channel": "Ozon",
            "active": True,
            "items": [{"name": "Demo", "offer": "SKU", "qty": 3}],
        }
        data["rows"] = [r]
        base.SourcesTest.install_data(data)
        with connect() as db:
            for _ in range(2):
                logic.reconcile(db, data)
            self.assertEqual(
                db.execute("select count(*) n from logistics_orders024").fetchone()[
                    "n"
                ],
                1,
            )
        path = "company/board/" + r["id"] + "/connect"
        self.call("courier", path, {}, 403)
        with ThreadPoolExecutor(4) as pool:
            result = list(
                pool.map(
                    lambda slug: self.call(slug, path, {}).json()["id"],
                    ["yunus", "director"] * 2,
                )
            )
        self.assertEqual(len(set(result)), 1)
        self.assertEqual(self.call("yunus").json()["rows"][0]["crmOrderId"], result[0])
        with connect() as db:
            item = db.execute(
                "SELECT id FROM order_items WHERE order_id=%s", (result[0],)
            ).fetchone()
            blocked = self.call(
                "director",
                "orders/" + result[0] + "/shipments",
                {
                    "method": "courier",
                    "items": [{"item_id": str(item["id"]), "planned": 1}],
                },
                409,
            )
            self.assertIn("use_linked_delivery", blocked.text)
            for table in ("outbox", "shipments", "exchange_jobs021", "payments"):
                self.assertEqual(
                    db.execute("select count(*) n from " + table).fetchone()["n"], 0
                )

    def test_order_request(self):
        data = {
            "channel": "Авито",
            "coordinator_id": self.ids["tel"],
            "request_id": str(uuid4()),
            "items": [{"sku": "1", "name": "1", "unit": "уп", "quantity": 2}],
        }
        ids = {self.call("tel", "orders", data, 201).json()["id"] for _ in range(2)}
        self.assertEqual(len(ids), 1)
        data["items"][0]["quantity"] = 3
        self.call("tel", "orders", data, 409)
