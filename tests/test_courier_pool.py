"""One real PostgreSQL transaction per actor. No outside calls."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from api import courier026, warehouse027
from api.access import connect
from scripts import logistics024
from tests import test_exchange021 as base


class CourierPool(unittest.TestCase):
    setUpClass = classmethod(base.ExchangeTest.setUpClass.__func__)
    snapshot = base.ExchangeTest.snapshot

    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CRM_COURIER_026="1", CRM_COURIER_POOL="1")
        )
        base.ExchangeTest.setUp(self)
        self.data["rows"] = [self.ozon, self.ym]
        self.key = self.ozon["id"]
        with connect() as db:
            db.execute(
                "TRUNCATE notifications, orders, ozon_assign028, courier_state026, courier_events026, courier_handoff, courier_handoff_log CASCADE"
            )
            for role, code in (("warehouse", "balashikha"), ("warehouse2", "tver")):
                db.execute(
                    "INSERT INTO warehouse_staff SELECT id,%s FROM warehouses WHERE code=%s ON CONFLICT DO NOTHING",
                    (self.ids[role], code),
                )
            for n, r in enumerate(self.data["rows"]):
                r.update(
                    nativeDelivery=True,
                    driver="",
                    address="Дом 2, +7 (999) 000-00-01",
                    doc=base.source("Ozon", "1")["doc"],
                    cb=("ЦБ-1", "УУЦБ-2")[n],
                    weight=82,
                    pt=[37.5, 55.8],
                    payment="secret",
                    window="10–12",
                )
                self.versions[r["number"]].update(native=True, cid="")
                db.execute(
                    "INSERT INTO company_pdfs020(id,number,name,doc_at,data) VALUES(%s,%s,'packing.pdf','test-version',%s)",
                    (r["id"], r["number"], b"%PDF-1.4\n%%EOF" + bytes([n])),
                )
            logistics024.reconcile(db, self.data)

    def sync(self):
        self.snapshot()
        with connect() as db:
            warehouse027.sync_marketplace_warehouse(db, self.data)
            courier026.refresh(db, self.data)

    def http_as(self, role, url, body=None, method=None):
        return self.http.request(
            method or ("GET" if body is None else "POST"),
            "/api/" + url,
            headers={"Authorization": "Bearer " + role},
            json=body,
        )

    def board(self, role):
        res = self.http_as(role, "company/board")
        self.assertEqual(res.status_code, 200)
        return res.json()

    def row(self, role="courier", key=None):
        return next(r for r in self.board(role)["rows"] if r["id"] == (key or self.key))

    def claim(self, role, body):
        return self.http_as(role, "company/courier/" + self.key + "/claim", body)

    def move(self, state, role="warehouse", status=200):
        with connect() as db:
            job = db.execute(
                "SELECT job_id FROM marketplace_warehouse027 WHERE board_key=%s",
                (self.key,),
            ).fetchone()["job_id"]
        res = self.http_as(
            role, "warehouse-jobs/" + str(job), {"state": state}, "PATCH"
        )
        self.assertEqual(res.status_code, status, res.text[:120])

    def notices(self, kind="courier.ready"):
        with connect() as db:
            return [
                str(n["staff_id"])
                for n in db.execute(
                    "SELECT staff_id FROM notifications WHERE kind=%s", (kind,)
                )
            ]

    def test_auto_two_markets_visibility_and_race(self):
        self.sync()
        self.sync()
        with connect() as db:
            for table in (
                "orders",
                "warehouse_jobs",
                "document_versions",
                "work_files",
            ):
                self.assertEqual(
                    db.execute("SELECT count(*) n FROM " + table).fetchone()["n"],
                    2,
                    table,
                )
        for role in ("courier", "courier2"):
            b = self.board(role)
            self.assertTrue(b["courierPoolEnabled"])
            self.assertEqual(len(b["rows"]), 2)
            for r in b["rows"]:
                self.assertEqual(r["warehouseState"], "new")
                self.assertTrue(r["pool"]["canClaim"])
                self.assertEqual(r["pool"]["scope"], "free")
                self.assertEqual(r["weight"], 82)
                self.assertNotIn("999", r["address"])
                self.assertFalse(
                    {"phone", "doc", "payment", "trip024", "customer", "courier026"}
                    & r.keys()
                )
        body = {"version": self.row()["pool"]["version"], "request_id": str(uuid4())}
        roles = ["courier", "courier2"]
        with ThreadPoolExecutor(2) as ex:
            results = list(
                ex.map(lambda role: self.claim(role, body).status_code, roles)
            )
        self.assertEqual(sorted(results), [200, 409])
        owner, peer = roles[results.index(200)], roles[results.index(409)]
        self.assertEqual(self.claim(owner, body).status_code, 200)
        self.sync()
        self.assertEqual(self.row(owner)["pool"]["scope"], "mine")
        self.assertIn("doc", self.row(owner))
        self.assertEqual(self.row(peer)["pool"]["scope"], "other")
        self.assertNotIn("doc", self.row(peer))
        self.assertNotIn("courier026", self.row(peer))
        self.assertEqual(
            self.http_as(peer, "company/documents/" + self.key).status_code, 404
        )
        self.assertFalse(
            self.notices("courier.assigned") or self.notices("courier.awaiting_packing")
        )
        self.move("accepted")
        self.move("packed")
        self.sync()
        self.assertEqual(self.notices(), [self.ids[owner]])
        self.assertEqual(self.row(peer)["warehouseState"], "packed")
        for action in ("accept", "agree"):
            command = {
                "action": action,
                "request_id": str(uuid4()),
                "revision": self.row(owner)["courier026"]["revision"],
            }
            self.assertEqual(
                self.http_as(owner, "company/courier/" + self.key, command).status_code,
                200,
            )
        self.assertNotIn("depart", self.row(owner)["courier026"]["actions"])
        self.move("shipped")
        self.assertIn("depart", self.row(owner)["courier026"]["actions"])

    def test_partial_return_keeps_shipment(self):
        self.sync()
        body = {"version": self.row()["pool"]["version"], "request_id": str(uuid4())}
        self.assertEqual(self.claim("courier", body).status_code, 200)
        for stage in ("accepted", "packed", "shipped"):
            self.move(stage)
        for event, state in (("partially_returned","shipped"), ("partially_returned","shipped"), ("returned","returned")):
            self.ozon.update(market=event, active=False)
            self.sync()
            with connect() as db:
                job = db.execute("SELECT j.state FROM marketplace_warehouse027 m JOIN warehouse_jobs j ON j.id=m.job_id WHERE m.board_key=%s",(self.key,)).fetchone()
                self.assertEqual(job["state"],state)

    def test_late_claim_and_direct_handoff(self):
        self.sync()
        before = self.row()["pool"]["version"]
        self.move("accepted")
        self.move("packed")
        self.move("shipped", status=409)
        self.assertFalse(self.notices())
        body = {"version": before, "request_id": str(uuid4())}
        self.assertEqual(self.claim("courier", body).status_code, 409)
        body["version"] = self.row()["pool"]["version"]
        self.assertEqual(self.claim("courier", body).status_code, 200)
        self.assertEqual(self.notices(), [self.ids["courier"]])
        for a, b in (("courier", "courier2"), ("courier2", "courier")):
            url = "company/courier/" + self.key + "/handoff"
            req = {"to_id": self.ids[b], "request_id": str(uuid4())}
            for i in range(2):
                response = self.http_as(a, url, req)
                self.assertEqual(response.status_code, 200, response.text[:120])
            self.sync()
            self.assertEqual(self.row(b)["pool"]["scope"], "mine")
            self.assertEqual(self.row(a)["pool"]["scope"], "other")
        self.assertEqual(len(self.notices()), 3)

    def test_manager_warehouse_roles_reminder(self):
        self.sync()
        self.move("accepted", "warehouse2", 404)
        with connect() as db:
            db.execute(
                "UPDATE marketplace_warehouse027 SET created_at=now()-interval '31 minutes' WHERE board_key=%s",
                (self.key,),
            )
        self.sync()
        self.sync()
        self.assertEqual(self.notices("courier.unclaimed").count(self.ids["yunus"]), 1)
        p = self.row("yunus")["pool"]
        self.assertTrue(p["overdue"] and p["canAssign"])
        for role in ("director", "operations", "yunus"):
            self.assertEqual(
                len(
                    self.http_as(role, "company/courier-pool/peers").json()["couriers"]
                ),
                2,
            )
        body = {
            "to_id": self.ids["courier2"],
            "request_id": str(uuid4()),
            "version": p["version"],
        }
        for role in ("courier", "warehouse", "sales"):
            self.assertEqual(self.claim(role, body).status_code, 403)
        self.assertEqual(self.claim("yunus", body).status_code, 200)
        self.assertEqual(self.row("director")["pool"]["ownerName"], "Михаил")
        self.assertEqual(
            self.http_as("director", "company/exchange/" + self.key).status_code, 409
        )
        self.move("accepted")
        self.assertFalse(self.notices())
        self.move("packed")
        self.sync()
        self.assertEqual(self.notices(), [self.ids["courier2"]])

    def test_existing_assignment_kept_and_invalid_rows_not_released(self):
        self.ozon.update(nativeDelivery=False, driver="Рашад")
        self.versions[self.ozon["number"]].update(native=False, cid="rashad")
        self.ym["doc"] = None
        self.sync()
        self.assertIn("courier026", self.row())
        self.assertFalse(self.row("courier2")["pool"]["canClaim"])
        self.assertNotIn("pool", self.row("director"))
        self.assertEqual(len(self.board("courier2")["rows"]), 1)
        self.assertFalse(
            self.notices("courier.awaiting_packing") or self.notices("courier.assigned")
        )
        with connect() as db:
            self.assertEqual(
                db.execute("SELECT count(*) n FROM warehouse_jobs").fetchone()["n"], 1
            )
        self.ozon.update(market="cancelled", active=False)
        self.sync()
        self.assertFalse(self.board("courier2")["rows"])

    def test_self_service_then_manager_transfer_and_store_scope(self):
        self.sync()
        self.assertEqual(len(self.board("warehouse")["marketplaceJobs"]), 2)
        self.assertEqual(self.board("warehouse2")["marketplaceJobs"], {})
        self.assertNotIn("marketplaceJobs", self.board("courier"))
        version = self.row()["pool"]["version"]
        self.assertEqual(
            self.claim(
                "courier", {"version": version, "request_id": str(uuid4())}
            ).status_code,
            200,
        )
        self.assertFalse(self.row("director")["pool"]["canAssign"])
        r = self.http_as(
            "courier",
            "company/courier/" + self.key,
            {
                "action": "transfer",
                "request_id": str(uuid4()),
                "revision": self.row()["courier026"]["revision"],
                "text": "Удобнее с запада",
            },
        )
        self.assertEqual(r.status_code, 200)
        pool = self.row("director")["pool"]
        self.assertTrue(pool["canAssign"])
        r = self.claim(
            "director",
            {
                "version": pool["version"],
                "request_id": str(uuid4()),
                "to_id": self.ids["courier2"],
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.row("courier2")["pool"]["scope"], "mine")
        self.assertFalse(self.row("courier2")["courier026"]["transfer"])
        self.assertTrue(
            any(
                x["ownerName"] == "Михаил"
                for x in self.board("warehouse")["marketplaceJobs"].values()
            )
        )
        self.assertEqual(self.notices(), [])

    def test_changed_pdf_invalidates_old_confirmation_and_cancels_stale_push(self):
        self.sync()
        version = self.row()["pool"]["version"]
        self.assertEqual(
            self.claim(
                "courier", {"version": version, "request_id": str(uuid4())}
            ).status_code,
            200,
        )
        self.move("accepted")
        self.move("packed")
        self.assertEqual(len(self.notices()), 1)
        with connect() as db:
            db.execute(
                "UPDATE company_pdfs020 SET data=%s,doc_at='v2' WHERE id=%s",
                (b"%PDF-1.4\nv2\n%%EOF", self.key),
            )
        self.ozon["doc"]["at"] = "v2"
        self.sync()
        self.assertEqual(self.row()["warehouseState"], "accepted")
        self.assertEqual(self.row()["pool"]["scope"], "mine")
        self.move("shipped", status=409)
        self.move("packed")
        self.assertEqual(len(self.notices()), 2)
        with connect() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) n FROM document_versions").fetchone()["n"],
                3,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) n FROM warehouse_jobs").fetchone()["n"], 2
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) n FROM notifications WHERE kind='courier.ready' AND read_at IS NULL"
                ).fetchone()["n"],
                1,
            )

    def test_preassigned_before_arrival_is_not_offered_or_claimed_twice(self):
        self.snapshot()
        path = "company/ozon-assign/" + self.key
        self.assertEqual(
            self.http_as("director", path, {"courier": "Михаил"}).status_code, 200
        )
        self.sync()
        self.assertIn("courier026", self.row("courier2"))
        self.assertFalse(self.row("courier")["pool"]["canClaim"])
        self.assertEqual(
            self.http_as("director", path, {"courier": "Рашад"}).status_code, 409
        )
        self.assertFalse(self.notices("courier.assigned"))
        self.move("accepted")
        self.move("packed")
        self.assertEqual(self.notices(), [self.ids["courier2"]])
