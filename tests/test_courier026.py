import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from api.access import connect
from scripts import logistics024
from tests import test_exchange021 as base


class Courier(unittest.TestCase):
    setUpClass = classmethod(base.ExchangeTest.setUpClass.__func__)
    snapshot = base.ExchangeTest.snapshot
    request = base.ExchangeTest.request

    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CRM_COURIER_026="1", CRM_ROUTES_025="1")
        )
        base.ExchangeTest.setUp(self)
        self.key = self.ozon["id"]
        with connect() as db:
            db.execute("TRUNCATE notifications CASCADE")
            logistics024.reconcile(db, self.data)
            if db.execute("select to_regclass('courier_state026') as r").fetchone()[
                "r"
            ]:
                db.execute("truncate courier_state026, courier_events026")
        self.import_data(initial=True)

    def import_data(self, initial=False):
        self.snapshot()
        from api import courier026

        with connect() as db:
            courier026.refresh(db, self.data, initial=initial)

    def view(self, role="courier"):
        result = self.http.get(
            "/api/company/board", headers={"Authorization": "Bearer " + role}
        )
        self.assertEqual(result.status_code, 200)
        return next(r for r in result.json()["rows"] if r["id"] == self.key)[
            "courier026"
        ]

    def post(self, action, role="courier", code=200, **fields):
        fields.setdefault("request_id", str(uuid4()))
        if "revision" not in fields:
            fields["revision"] = self.view(role)["revision"]
        result = self.http.post(
            "/api/company/courier/" + self.key,
            headers={"Authorization": "Bearer " + role},
            json=dict(action=action, **fields),
        )
        self.assertEqual(result.status_code, code, result.text[:180])
        return result.json()

    def count(self, kind):
        with connect() as db:
            return db.execute(
                "select count(*) n from notifications where kind=%s",
                ("courier." + kind,),
            ).fetchone()["n"]

    def test_shift_matches_only_owned_exact_shipment_keys(self):
        self.dealer["driver"] = self.ozon["driver"]
        self.import_data()

        def board(role="courier"):
            result = self.http.get(
                "/api/company/board", headers={"Authorization": "Bearer " + role}
            )
            self.assertEqual(result.status_code, 200)
            return {r["id"]: r.get("crmShipmentId") for r in result.json()["rows"]}

        with connect() as db:
            order = db.execute(
                "INSERT INTO orders(channel) VALUES('Дилер') RETURNING id"
            ).fetchone()["id"]
            one, two, three = [
                db.execute(
                    "INSERT INTO shipments(order_id,method,courier_id) VALUES(%s,'courier',%s) RETURNING id",
                    (order, self.ids["courier"]),
                ).fetchone()["id"]
                for _ in range(3)
            ]
            db.execute(
                "DELETE FROM shipment_links WHERE source=%s AND account_key=%s AND external_id=%s",
                logistics024.source_key(self.ozon),
            )
            db.execute(
                "INSERT INTO shipment_links VALUES(%s,%s,%s,%s)",
                (*logistics024.source_key(self.ozon), one),
            )
            db.execute(
                """INSERT INTO exchange_jobs021
                          (id,actor_id,target,revision,fingerprint,action,state,detail,posting,payload)
                          VALUES(%s,%s,%s,'v','q','draft','confirmed','',%s,'{}')""",
                (uuid4(), self.ids["office"], str(two), self.dealer["number"]),
            )
        self.assertEqual(board()[self.key], str(one))
        self.assertEqual(board()[self.dealer["id"]], str(two))
        self.assertNotIn(str(three), board().values())
        self.assertNotIn(str(one), board("director").values())
        with connect() as db:
            db.execute(
                "UPDATE shipments SET courier_id=%s WHERE order_id=%s",
                (self.ids["courier2"], order),
            )
        self.assertIsNone(board()[self.key])
        self.assertIsNone(board()[self.dealer["id"]])

    def test_shift_shows_only_confirmed_packing_for_one_exact_order(self):
        self.data["warehouse"] = [["", self.ozon["number"], "24.12.2026", ""]]
        self.import_data()
        self.assertEqual(self.view()["assembly"], "packed")
        self.data["warehouse"][0][3] = "25.12.2026"
        self.import_data()
        self.assertEqual(self.view()["assembly"], "shipped")
        self.data["warehouse"] *= 2
        self.import_data()
        self.assertNotIn("assembly", self.view())

    def test_journal_uses_invoice_number_and_rejects_reuse(self):
        self.ozon["cb"] = "УУЦБ-0153"
        self.data["warehouse"] = [["", "УУЦБ-0153", "24.12.2026", ""]]
        self.import_data()
        self.assertEqual(self.view()["assembly"], "packed")
        other = next(r for r in self.data["rows"] if r["id"] != self.key)
        other["cb"] = self.ozon["cb"]
        self.import_data()
        self.assertNotIn("assembly", self.view())
        other["cb"] = "УУЦБ-0181"
        self.ozon["invoiceReview"] = "Номер не совпадает"
        self.import_data()
        self.assertNotIn("assembly", self.view())

    def test_role_revision_and_replay(self):
        v = self.view()["revision"]
        for role in ["courier2", "sales", "director"]:
            self.post("accept", role, 404 if role != "director" else 403, revision=v)
        self.post("arrive", code=409)
        token = str(uuid4())
        for _ in range(2):
            self.post("accept", revision=v, request_id=token)
        self.post("agree", revision=v, request_id=token, code=409)
        self.post("accept", revision=v, code=409)
        self.assertEqual(self.view("director")["stage"], "accepted")
        with connect() as db:
            self.assertEqual(
                db.execute("select count(*) n from courier_events026").fetchone()["n"],
                1,
            )
            for table in ("shipments", "orders", "exchange_jobs021"):
                self.assertEqual(
                    db.execute("select count(*) n from " + table).fetchone()["n"], 0
                )

    def test_flow_and_handover_lock(self):
        for action in ("accept", "agree", "depart", "arrive"):
            self.post(action)
        self.post("deliver", code=422)
        self.post("deliver", confirmed=True)
        self.import_data()
        self.assertEqual(self.view()["stage"], "delivered")
        self.assertEqual(self.view()["actions"], [])
        self.assertEqual(self.request(self.ozon)["actions"], [])
        self.assertEqual(self.count("delivered"), 3)
        self.assertEqual(self.ozon["market"], "delivering")
        self.assertEqual(self.count("assigned"), 0)

    def test_transfer_decision_and_notes(self):
        self.post("note", text="Позвонить заранее")
        self.post("transfer", text="Не успеваю")
        self.assertEqual(self.view("yunus")["note"], "Позвонить заранее")
        self.assertEqual(self.view("director")["transfer"], "Не успеваю")
        self.assertEqual(self.count("transfer"), 3)
        self.post("accept", code=409)
        self.post("decline", "yunus")
        self.assertFalse(self.view()["transfer"])
        self.assertEqual(self.count("declined"), 1)
        self.post("accept")

    def test_stale_and_competing_assignment(self):
        v = self.view()["revision"]
        self.snapshot(age=1)
        self.post("accept", revision=v, code=409)
        self.versions[self.ozon["number"]]["ver"] = "124"
        self.import_data()
        self.post("accept", revision=v, code=409)
        state = self.request(self.ozon)
        self.request(
            self.ozon,
            body={
                "request_id": str(uuid4()),
                "action": "assign",
                "confirmed": True,
                "revision": state["revision"],
                "courier_id": "c2",
            },
            code=202,
        )
        self.post("accept", code=409)

    def test_silent_initial_reassign_once_and_reminder(self):
        self.import_data()
        self.assertEqual(self.count("assigned"), 0)
        self.post("note", text="Старый комментарий")
        v = self.view()["revision"]
        self.ozon["driver"] = "Михаил"
        self.versions[self.ozon["number"]].update(cid="c2", ver="124")
        for _ in range(2):
            self.import_data()
        self.assertEqual(self.count("assigned"), 1)
        self.post("accept", revision=v, code=404)
        self.assertFalse(self.view("courier2")["note"])
        with connect() as db:
            db.execute(
                "update courier_state026 set assigned_at=now()-interval '31 minutes'"
            )
        for _ in range(2):
            self.import_data()
        self.assertEqual(self.count("reminder"), 1)
        self.post("accept", "courier2")
        self.assertEqual(self.view("courier2")["stage"], "accepted")

    def test_fbs_cancel_and_no_status_regression(self):
        self.ozon["trip024"] = {"ack": "1", "agreed": "1", "travel": "1"}
        self.import_data()
        self.assertEqual(self.view()["stage"], "departed")
        v = self.view()["revision"]
        self.ozon["status"] = "Отменён"
        self.ozon["active"] = False
        self.import_data()
        self.post("arrive", code=409, revision=v)
        self.ozon["fbs"] = True
        self.import_data()
        self.post("arrive", code=404, revision=v)

    def test_silent_server_bootstrap(self):
        from api import courier026

        with connect() as db:
            db.execute("TRUNCATE courier_state026")
            db.execute("DELETE FROM courier_boot026")
            courier026.refresh(db, self.data)
        self.assertEqual(self.count("assigned"), 0)

    def test_unavailable_document_and_changed_snapshot(self):
        self.dealer.update(driver="Михаил", trip024={"agreed": "1"})
        self.versions["DL-0001"].update(cid="c2")
        self.import_data()
        self.key = self.dealer["id"]
        v = self.view("courier2")["revision"]
        with connect() as db:
            db.execute("DELETE FROM company_pdfs020")
        self.post("depart", "courier2", revision=v, code=409)

    def test_parallel_accept_is_single_event(self):
        from concurrent.futures import ThreadPoolExecutor

        v = self.view()["revision"]
        body = {"action": "accept", "revision": v, "request_id": str(uuid4())}

        def submit(_):
            return self.http.post(
                "/api/company/courier/" + self.key,
                headers={"Authorization": "Bearer courier"},
                json=body,
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(submit, range(2))), [200, 200])
        with connect() as db:
            self.assertEqual(
                db.execute("select count(*) n from courier_events026").fetchone()["n"],
                1,
            )

    def test_company_origin_as_push_contact(self):
        from api.push import settings
        from scripts.generate_vapid import generate

        with patch.dict(
            os.environ,
            **generate(),
            CRM_PUBLIC_DOMAIN="crm.example.test",
            VAPID_SUBJECT="https://crm.example.test",
        ):
            self.assertTrue(settings())
            os.environ["VAPID_SUBJECT"] = "https://example.net"
            self.assertFalse(settings())
