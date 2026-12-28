"""Company entry point exercised in-process, with a fresh Unix-socket-only PostgreSQL."""

import json
import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from scripts import company, company_seed
from scripts.local import temporary_cluster

ORIGIN = "http://localhost"
ENTER = {"Origin": ORIGIN, "X-Training": "1"}
BOOKS = {"office", "balashikha", "yauza", "tver", "lyublino"}


class CompanyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PG", "CRM_", "VAPID"))
        }
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        cluster = cls.enterClassContext(temporary_cluster())
        cls.enterClassContext(patch.object(company, "TRAINING", cluster.home))
        os.environ["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        cluster.migrate()
        company_seed.seed()
        cls.http = TestClient(company.create_app(training=True), base_url=ORIGIN)
        cls.addClassCleanup(cls.http.close)
        with connect() as db:
            cls.sites = {
                r["code"]: str(r["id"])
                for r in db.execute("SELECT code,id FROM warehouses")
            }
            cls.seed_ids = {str(r["id"]) for r in db.execute("SELECT id FROM orders")}

    def login(self, key):
        response = self.http.post("/training/enter/" + key, headers=ENTER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return {"Authorization": "Bearer " + response.json()["token"], "Origin": ORIGIN}

    def api(self, headers, path, status=200, body=None):
        result = self.http.request(
            "GET" if body is None else "POST",
            "/api/" + path,
            headers=headers,
            json=body,
        )
        self.assertEqual(result.status_code, status, (path, result.text))
        return result.json()

    def test_training_ui_without_sibling_checkout(self):
        with patch.object(company, "DELIVERY", company.TRAINING / "missing"):
            app = company.create_app(training=True)
            with TestClient(app, base_url=ORIGIN) as client:
                for path, marker in (
                    ("/", '/company/workspace.js'),
                    ("/dispatch/", 'data-view="orders"'),
                    ("/company/workspace.js", "document.body.dataset.training"),
                ):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200, path)
                    self.assertIn(marker, response.text)
                self.assertEqual(client.get("/training-assets/streets.js").status_code, 200)
                self.assertEqual(client.get("/training-assets/workspace.js").status_code, 404)

    def test_training_is_opt_in_and_cannot_reseed(self):
        with (
            patch.dict(os.environ, CRM_DATABASE_URL=""),
            self.assertRaises(RuntimeError),
        ):
            company.create_app()
        with (
            patch.object(company, "TRAINING", company.TRAINING / "other"),
            self.assertRaises(RuntimeError),
        ):
            company.create_app(training=True)
        with self.assertRaisesRegex(RuntimeError, "not empty"):
            company_seed.seed()
        with (
            patch.dict(os.environ, CRM_DATABASE_URL="host=localhost user=crm_local"),
            patch.object(company_seed, "connect") as connect_guard,
        ):
            with self.assertRaises(RuntimeError):
                company_seed.seed()
            connect_guard.assert_not_called()
        regular = TestClient(company.create_app(), base_url=ORIGIN)
        self.addCleanup(regular.close)
        self.assertEqual(regular.get("/training/profiles").status_code, 404)
        self.assertIn(
            regular.post("/training/enter/director", headers=ENTER).status_code,
            (404, 405),
        )

    def test_training_login_guards(self):
        path = "/training/enter/director"
        for headers in (
            {"Origin": ORIGIN},
            {"X-Training": "1"},
            ENTER | {"Origin": "http://other.invalid"},
        ):
            self.assertEqual(self.http.post(path, headers=headers).status_code, 403)
        self.assertEqual(
            self.http.get(
                "/training/profiles", headers={"Host": "other.invalid"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.http.post("/training/enter/missing", headers=ENTER).status_code, 404
        )
        self.api({}, "company/access", 401)
        with connect() as db:
            db.execute("UPDATE staff SET active=false WHERE identity_subject='sales2'")
        try:
            self.assertEqual(
                self.http.post("/training/enter/sales2", headers=ENTER).status_code, 403
            )
        finally:
            with connect() as db:
                db.execute(
                    "UPDATE staff SET active=true WHERE identity_subject='sales2'"
                )

    def test_profiles_roles_and_locations(self):
        expected = {
            "director": ({"director"}, BOOKS),
            "operations": ({"operations"}, BOOKS),
            "sales": ({"sales"}, set()),
            "sales2": ({"sales"}, set()),
            "office": ({"coordinator"}, {"office"}),
            "coordinator": ({"coordinator"}, set()),
            "yunus": ({"coordinator"}, set()),
            "tel": ({"sales", "coordinator"}, {"balashikha"}),
            "warehouse": ({"warehouse"}, set()),
            "warehouse2": ({"warehouse"}, set()),
            "courier": ({"courier"}, set()),
            "courier2": ({"courier"}, set()),
            **{key: ({"sales"}, {key}) for key in ("yauza", "lyublino", "tver")},
        }
        sites = {"warehouse": "balashikha", "warehouse2": "tver"}
        channels = {
            "tel": {"Авито"},
            "yunus": {"Ozon"},
            "office": {"Дилер", "Обычный"},
            "coordinator": {"Дилер", "Обычный"},
        }
        profiles = self.http.get("/training/profiles").json()
        self.assertCountEqual([p[0] for p in profiles], expected)
        for key, name, *_ in profiles:
            with self.subTest(profile=key):
                auth = self.login(key)
                me = self.api(auth, "auth/me")
                self.assertEqual(me["display_name"], name)
                self.assertEqual(set(me["roles"]), expected[key][0])
                self.assertEqual(
                    {b["code"] for b in self.api(auth, "cashbooks")}, expected[key][1]
                )
                self.assertEqual(
                    set(self.api(auth, "company/access")["channels"]),
                    channels.get(key, set()),
                )
                self.assertEqual(
                    me["warehouses"], [self.sites[sites[key]]] if key in sites else []
                )
                if key in sites:
                    jobs = self.api(auth, "warehouse-jobs")
                    self.assertTrue(jobs)
                    self.assertEqual(
                        {j["warehouse_id"] for j in jobs}, set(me["warehouses"])
                    )
                if "courier" in me["roles"]:
                    runs = self.api(auth, "shipments")
                    self.assertTrue(runs)
                    self.assertEqual({s["courier_id"] for s in runs}, {me["id"]})

    def order_payload(self, auth, channel):
        return {
            "coordinator_id": self.api(auth, "auth/me")["id"],
            "channel": channel,
            "items": [
                {
                    "sku": "TEST",
                    "name": "Плитка",
                    "unit": "уп.",
                    "quantity": 2,
                    "unit_price": 3000,
                }
            ],
        }

    def test_order_from_handoff_uses_deal_client(self):
        auth = self.login("coordinator")
        (handoff,) = self.api(auth, "handoffs?pending=true")
        deal = self.api(auth, "deals/" + handoff["deal_id"])
        self.api(auth, f"deals/{deal['id']}/accept", body={})
        payload = self.order_payload(auth, "Дилер") | {"deal_id": deal["id"]}
        error = self.api(auth, "orders", 409, payload | {"client_id": str(uuid4())})
        self.assertEqual(error["detail"], "order_client_mismatch")
        created = self.api(auth, "orders", 201, payload)
        stored = self.api(auth, "orders/" + created["id"])
        self.assertEqual(stored["client_id"], deal["client_id"])
        self.assertEqual(stored["deal_id"], deal["id"])
        self.assertEqual(Decimal(stored["total_rub"]), 6000)
        self.assertEqual(
            [o["id"] for o in self.api(auth, "orders?client_id=" + deal["client_id"])],
            [created["id"]],
        )

    def test_telman_can_create_only_avito(self):
        auth = self.login("tel")
        self.api(auth, "cashbooks/office/entries?year=2026&month=1", 404)
        payload = self.order_payload(auth, "Авито")
        for channel in ("Дилер", "dealer", "Ozon", "Обычный"):
            error = self.api(auth, "orders", 403, payload | {"channel": channel})
            self.assertEqual(error["detail"], "channel_forbidden")
        self.api(auth, "orders", 201, payload)
        self.assertEqual({o["channel"] for o in self.api(auth, "orders")}, {"Авито"})

    def test_channels_apply_outside_training_and_to_director_assignment(self):
        auth = self.login("tel")
        director = self.login("director")
        body = self.order_payload(auth, "Дилер")
        key = body["coordinator_id"]
        self.api(director, "orders", 403, body)
        self.api(director, f"deals/{uuid4()}/handoff", 403, {"coordinator_id": key})
        with (
            patch.dict(os.environ, CRM_COMPANY_CHANNELS=json.dumps({key: ["Авито"]})),
            TestClient(company.create_app(), base_url=ORIGIN) as regular,
        ):
            self.assertEqual(
                regular.get("/api/company/access", headers=auth).json()["channels"],
                ["Авито"],
            )
            self.assertEqual(
                regular.post("/api/orders", headers=auth, json=body).status_code,
                403,
            )
            self.assertEqual(
                regular.post("/api/orders", headers=director, json=body).status_code,
                403,
            )
            self.assertEqual(regular.get("/training/profiles").status_code, 404)
        with (
            patch.dict(
                os.environ, CRM_COMPANY_CHANNELS=json.dumps({str(uuid4()): ["Ozon"]})
            ),
            self.assertRaises(RuntimeError),
        ):
            company.create_app()

    def test_seed_orders_match_sales_shipments_and_packing(self):
        auth = self.login("director")
        clients = {c["id"]: c["name"] for c in self.api(auth, "clients")}
        orders = {
            o["id"]: o for o in self.api(auth, "orders") if o["id"] in self.seed_ids
        }
        self.assertCountEqual(
            [clients[o["client_id"]] for o in orders.values()],
            [r[0] for r in company_seed.ORDERS],
        )
        states = {r[0]: r[-1] for r in company_seed.ORDERS}
        shipments = self.api(auth, "shipments")
        self.assertCountEqual([s["order_id"] for s in shipments], self.seed_ids)
        docs = {d["id"]: d for d in self.api(auth, "documents")}
        jobs = {j["order_id"]: j for j in self.api(auth, "warehouse-jobs")}
        payments = self.api(auth, "payments")
        by_order = {p["order_id"]: p for p in payments}
        day = date.fromisoformat(shipments[0]["scheduled_on"])
        sales = {}
        for code in BOOKS:
            path = f"cashbooks/{code}/entries?year={day.year}&month={day.month}"
            for entry in self.api(auth, path)["entries"]:
                if entry["category"] == "Продажа":
                    sales[entry["id"]] = entry
        self.assertCountEqual([p["cashbook_entry_id"] for p in payments], sales)
        self.assertCountEqual(
            [p["order_id"] for p in payments],
            [
                k
                for k, o in orders.items()
                if states[clients[o["client_id"]]] != "unpaid"
            ],
        )
        for shipment in shipments:
            key = shipment["order_id"]
            order, job = orders[key], jobs[key]
            doc = docs[job["document_version_id"]]
            name = clients[order["client_id"]]
            with self.subTest(client=name):
                self.assertEqual(job["warehouse_id"], shipment["warehouse_id"])
                self.assertEqual(doc["order_id"], key)
                for field in ("number_1c", "packs_text", "weight_kg"):
                    self.assertEqual(doc[field], shipment[field])
                if shipment["state"] in ("in_transit", "delivered"):
                    self.assertEqual(job["state"], "shipped")
                self.assertEqual(
                    order["state"] == "closed", shipment["state"] == "delivered"
                )
                self.assertEqual(order["payment_state"], states[name])
                total, paid = Decimal(order["total_rub"]), Decimal(order["paid_rub"])
                self.assertGreater(total, 0)
                self.assertEqual(Decimal(order["remaining_rub"]), total - paid)
                if states[name] == "unpaid":
                    self.assertEqual(paid, 0)
                    continue
                payment = by_order[key]
                sale = sales[payment["cashbook_entry_id"]]
                self.assertEqual(sale["order_id"], key)
                self.assertEqual(sale["counterparty"], name)
                self.assertEqual(sale["order_number"], shipment["number_1c"])
                self.assertEqual(Decimal(sale["m2"]), Decimal(shipment["m2"]))
                self.assertEqual(Decimal(sale["income_rub"]), paid)
                self.assertEqual(Decimal(payment["amount"]), paid)
                self.assertGreater(paid, 0)
                if states[name] == "partial":
                    self.assertLess(paid, total)
                else:
                    self.assertEqual(paid, total)
