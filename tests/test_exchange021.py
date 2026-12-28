"""Exchange API and queue on a disposable PostgreSQL cluster. No external traffic."""

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api import exchange021 as exchange
from api.access import connect
from api.sources020 import initialize
from scripts import company
from scripts.company_read import identifier
from scripts.company_seed import ROLES
from scripts.local import temporary_cluster
from tests.test_sources020 import source_data

COURIERS = [{"id": "rashad", "name": "Рашад"}, {"id": "c2", "name": "Михаил"}]
DRAFT = {
    "cb": "ЦБ-5321",
    "address": "Москва, Примерная улица, д. 5",
    "phone": "+79990000001",
    "packs": "3 уп",
}


def source(channel, number, **extra):
    return {
        "id": identifier(channel, number),
        "number": number,
        "channel": channel,
        "active": True,
        "delivery": channel != "Заявки",
        "status": "Новый",
        "driver": "Рашад",
        "doc": {"name": "packing.pdf", "at": "test-version"},
        "cb": "ЦБ-10",
        "created": datetime.now(UTC).date().isoformat(),
        "day": "",
        "address": "Примерная улица, дом 1",
        "phone": "+79990000002",
        "packs": "2 уп",
        "items": [],
        **extra,
    }


class ExchangeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PG", "CRM_", "VAPID"))
        }
        env["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        env["CRM_EXCHANGE_021"] = "1"
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        cls.ids = {}
        with connect() as db:
            initialize(db)
            db.execute("INSERT INTO company_sources020(data) VALUES('{}')")
            for slug in (*ROLES, "sales", "tel"):
                uid = db.execute(
                    """INSERT INTO staff(identity_subject,display_name,must_change_password)
                       VALUES(%s,%s,false) RETURNING id""",
                    (slug, slug),
                ).fetchone()["id"]
                cls.ids[slug] = str(uid)
                db.execute(
                    "INSERT INTO staff_roles VALUES(%s,%s)",
                    (uid, ROLES.get(slug, "sales")),
                )
                db.execute(
                    """INSERT INTO api_tokens(digest,staff_id,expires_at)
                       VALUES (%s,%s,now()+interval '1 hour')""",
                    (hashlib.sha256(slug.encode()).hexdigest(), uid),
                )
        cls.http = cls.enterClassContext(
            TestClient(company.create_app(unified=True), base_url="http://localhost")
        )

    def setUp(self):
        self.data = source_data()
        self.ozon = source("Ozon", "10000001-0110-1", market="delivering", doc=None)
        self.ym = source("Яндекс Маркет", "YM-1234", market="delivering", doc=None)
        self.dealer = source("Дилеры", "DL-0001", driver="Не назначен")
        self.portal = source(
            "Заявки",
            "АК-261221-00A",
            status="new",
            method="Доставка транспортом поставщика",
            driver="",
            doc=None,
            cb="",
            name="Тест",
            person="Получатель",
            payment="Карта",
            phone=DRAFT["phone"],
            address=DRAFT["address"],
            packs="3 уп. · 4,32 м²",
            items=[{"art": "X1", "packs": 3, "sqm": 1.44}],
        )
        self.data["rows"] = [self.ozon, self.ym, self.dealer, self.portal]
        self.versions = self.data["exchange_versions"] = {
            row["number"]: {
                "ver": "123",
                "cid": "rashad" if row["driver"] == "Рашад" else "",
                "blocked": False,
                "ref": "",
            }
            for row in self.data["rows"]
            if row["delivery"]
        }
        with connect() as db:
            db.execute("DELETE FROM exchange_jobs021")
            db.execute("DELETE FROM company_pdfs020")
            db.execute(
                """INSERT INTO company_pdfs020(id,number,name,doc_at,data)
                       VALUES(%s,%s,'packing.pdf','test-version',%s)""",
                (self.dealer["id"], self.dealer["number"], b"%PDF-test"),
            )
            exchange.registry(db, COURIERS)
        self.snapshot()

    def snapshot(self, age=0):
        now = datetime.now(UTC)
        self.data.update(
            sheetsAt=(now - timedelta(hours=age)).isoformat(),
            ozonAt=now.isoformat(),
            marketAt=now.isoformat(),
        )
        with connect() as db:
            db.execute(
                "UPDATE company_sources020 SET data=%s, updated_at=now()",
                (Jsonb(self.data),),
            )

    def request(self, row, role="director", body=None, code=200):
        res = self.http.request(
            "GET" if body is None else "POST",
            "/api/company/exchange/" + row["id"],
            headers={"Authorization": "Bearer " + role} if role else {},
            json=body,
        )
        self.assertIn(
            res.status_code,
            (code,) if isinstance(code, int) else code,
            (role, res.status_code, res.text[:250]),
        )
        return res.json()

    def command(self, row, action, role="director", **extra):
        data = self.request(row, role)
        self.assertIn(action, data["actions"], data.get("hint"))
        return {
            "action": action,
            "revision": data["revision"],
            "confirmed": True,
            "request_id": str(uuid4()),
            **extra,
        }

    def queue(self, row, action="assign", role="director", **extra):
        body = self.command(row, action, role, **extra)
        queued = self.request(row, role, body, 202)
        self.assertEqual(queued["state"], "queued")
        return UUID(queued["id"])

    def claim(self):
        with connect() as db:
            return exchange.claim(db)

    def reconcile(self):
        with connect() as db:
            exchange.reconcile(db)

    def state(self, job):
        with connect() as db:
            return db.execute(
                "SELECT state FROM exchange_jobs021 WHERE id=%s", (job,)
            ).fetchone()["state"]

    def test_role_boundaries_and_feature_flag(self):
        self.request(self.dealer, None, code=401)
        for row in self.data["rows"]:
            action = "take" if row is self.portal else "assign"
            body = self.command(
                row, action, **({} if action == "take" else {"courier_id": "c2"})
            )
            allowed = {"director", "operations"}
            allowed.update(
                {"yunus"} if row in (self.ozon, self.ym) else {"office", "coordinator"}
            )
            for role in self.ids:
                if role in allowed:
                    self.assertIn(action, self.request(row, role)["actions"])
                else:
                    self.request(row, role, code=(403, 404))
                    self.request(row, role, body, (403, 404))
        self.assertIsNone(self.claim())
        body = self.command(self.portal, "take")
        with patch.dict(os.environ, CRM_EXCHANGE_021="0"):
            self.request(self.portal, code=(404, 503))
            self.request(self.portal, body=body, code=(404, 503))

    def test_confirmation_and_fixed_command_fields(self):
        body = self.command(self.dealer, "assign", courier_id="c2")
        for change in (
            {"confirmed": False},
            {"request_id": "not-a-uuid"},
            {"action": "update"},
            {"ver": "999"},
            {"notify": False},
            {"courier_id": "auto"},
            {"courier_id": "unknown"},
            {"courier_id": ""},
        ):
            self.request(self.dealer, body={**body, **change}, code=(409, 422))
        self.assertIsNone(self.claim())

    def test_concurrent_idempotency_and_duplicate_conflict(self):
        body = self.command(self.dealer, "assign", "office", courier_id="c2")

        def submit(_):
            return self.request(self.dealer, "office", body, 202)["id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = set(pool.map(submit, range(2)))
        self.assertEqual(len(ids), 1)
        self.request(self.dealer, "office", dict(body, request_id=str(uuid4())), 409)
        self.request(self.dealer, "office", dict(body, courier_id="rashad"), 409)
        self.assertEqual(str(self.claim()["id"]), ids.pop())
        self.assertIsNone(self.claim())

    def test_version_change_before_submission_and_after_enqueue(self):
        body = self.command(self.ozon, "assign", "yunus", courier_id="c2")
        self.versions[self.ozon["number"]]["ver"] = "124"
        self.snapshot()
        self.request(self.ozon, "yunus", body, 409)
        job = self.queue(self.ozon, role="yunus", courier_id="c2")
        self.versions[self.ozon["number"]]["ver"] = "125"
        self.snapshot()
        self.assertIsNone(self.claim())
        self.assertEqual(self.state(job), "conflict")

    def test_deactivated_actor_cannot_send(self):
        job = self.queue(self.ym, role="yunus", courier_id="c2")
        with connect() as db:
            db.execute("UPDATE staff SET active=false WHERE identity_subject='yunus'")
        try:
            self.assertIsNone(self.claim())
            self.assertIn(self.state(job), ("conflict", "rejected"))
        finally:
            with connect() as db:
                db.execute(
                    "UPDATE staff SET active=true WHERE identity_subject='yunus'"
                )

    def test_removed_courier_cannot_be_assigned(self):
        job = self.queue(self.dealer, courier_id="c2")
        with connect() as db:
            exchange.registry(db, COURIERS[:1])
        self.assertIsNone(self.claim())
        self.assertIn(self.state(job), ("conflict", "rejected"))

    def test_local_dealer_shipment_uses_its_uuid(self):
        def create(path, **body):
            res = self.http.post(
                "/api/" + path, headers={"Authorization": "Bearer office"}, json=body
            )
            self.assertEqual(res.status_code, 201, res.text[:250])
            return res.json()

        order = create(
            "orders",
            channel="Дилер",
            coordinator_id=self.ids["office"],
            items=[
                {
                    "sku": "X1",
                    "name": "Тест",
                    "quantity": 3,
                    "unit": "уп",
                    "unit_price": 10,
                }
            ],
        )
        shipment = create(
            f"orders/{order['id']}/shipments",
            method="courier",
            recipient="Получатель",
            address=DRAFT["address"],
            phone=DRAFT["phone"],
            items=[{"item_id": order["items"][0]["id"], "planned": 3}],
        )
        self.request(shipment, "yunus", code=(403, 404))
        job = self.queue(shipment, "draft", "office", **DRAFT)
        send = self.claim()
        self.assertEqual(send["id"], job)
        self.assertEqual(send["row"]["channel"], "Дилер")
        self.assertEqual(send["payload"]["packs"], DRAFT["packs"])
        self.assertRegex(send["payload"]["reference"], r"^CRM-021-[0-9a-f-]{36}$")

    def test_blocked_terminal_and_stale_orders(self):
        self.versions[self.ozon["number"]]["blocked"] = True
        self.versions[self.ym["number"]]["ver"] = ""
        self.dealer["doc"] = None
        self.portal.update(status="cancel", active=False)
        self.snapshot()
        for row in self.data["rows"]:
            if row["id"] == self.ozon["id"]:
                self.assertEqual(self.request(row, code=404)["detail"], "resource_not_found")
            else:
                self.assertFalse(self.request(row)["actions"])
        self.dealer.update(
            doc={"name": "pack.pdf", "at": "v1"}, status="Доставлен", active=False
        )
        self.snapshot()
        self.assertNotIn("assign", self.request(self.dealer)["actions"])
        self.dealer.update(status="Новый", active=True)
        self.snapshot(age=24)
        self.assertNotIn("assign", self.request(self.dealer)["actions"])

    def test_readback_and_permissions_for_three_cashbooks(self):
        with patch.dict(os.environ, CRM_REPORTS_021="1"):

            def read(path, code=200):
                result = self.http.get(
                    "/api/" + path, headers={"Authorization": "Bearer director"}
                )
                self.assertEqual(result.status_code, code)
                return result.json()

            board = read("company/board")
            self.assertNotIn("exchange_versions", board)
            self.assertEqual(set(board["books"]), {"Балашиха", "Офис", "Тверь"})
            self.assertEqual(
                {b["code"] for b in read("cashbooks")}, {"balashikha", "office", "tver"}
            )
            for name in ("lyublino", "yauza"):
                read(f"cashbooks/{name}/entries?year=2026&month=12", 404)

    def test_draft_rejects_multiple_invoice_duplicate_and_formulas(self):
        self.portal["status"] = "work"
        self.dealer["cb"] = "УУЦБ-001, ЦБ – 005321"
        self.snapshot()
        command = self.command(self.portal, "draft", **DRAFT)
        self.request(self.portal, body=command, code=409)
        for extra in (
            {"address": " =SUM(A1)"},
            {"day": "2026-02-31"},
            {"phone": "123"},
            {"packs": "-1 уп"},
        ):
            self.request(
                self.portal, body={**command, "cb": "ЦБ-20", **extra}, code=422
            )
        self.request(self.portal, body={**command, "cb": "ЦБ-20"}, code=202)
        self.assertIsNotNone(self.claim())
        self.assertIsNone(self.claim())

    def test_missing_local_pdf_or_changed_pdf_prevents_assignment(self):
        job = self.queue(self.dealer, courier_id="c2")
        with connect() as db:
            db.execute("UPDATE company_pdfs020 SET doc_at='changed'")
        self.assertIsNone(self.claim())
        self.assertEqual(self.state(job), "conflict")
        self.assertNotIn("assign", self.request(self.dealer)["actions"])

    def test_assignment_requires_fresh_readback(self):
        num = self.dealer["number"]
        job = self.queue(self.dealer, role="coordinator", courier_id="c2")
        send = self.claim()
        self.assertEqual((send["id"], send["action"]), (job, "assign"))
        self.assertEqual(
            send["payload"], {"number": num, "ver": "123", "cid": "", "target": "c2"}
        )
        self.assertEqual(self.state(job), "sending")
        with connect() as db:
            exchange.finish(db, job, "verifying", "Сверка", num)
        self.reconcile()
        self.assertEqual(self.state(job), "verifying")
        self.dealer["driver"] = "Михаил"
        self.versions[num].update(cid="c2", ver="125")
        self.snapshot()
        self.reconcile()
        data = self.request(self.dealer)
        self.assertEqual(data["last"]["state"], "confirmed")
        self.assertEqual(data["current"], "c2")

    def test_portal_transitions(self):
        for action, status, target in (
            ("take", "new", "work"),
            ("ship", "work", "done"),
        ):
            self.portal.update(status=status, method="Самовывоз")
            self.snapshot()
            job = self.queue(self.portal, action, "office")
            send = self.claim()
            self.assertEqual(send["row"]["status"], status)
            self.assertEqual(send["action"], action)
            with connect() as db:
                exchange.finish(db, job, "confirmed", "Сверено", None)
            self.assertEqual(self.request(self.portal)["last"]["state"], "confirmed")
            self.portal.update(status=target, active=target != "done")
            self.snapshot()
            self.reconcile()
        self.assertFalse(self.request(self.portal)["actions"])

    def test_portal_draft_reconciles_using_server_reference(self):
        self.portal["status"] = "work"
        self.snapshot()
        job = self.queue(self.portal, "draft", "coordinator", **DRAFT)
        payload = self.claim()["payload"]
        self.assertRegex(payload["reference"], r"^CRM-021-[0-9a-f-]{36}$")
        self.assertEqual(payload["cb"], DRAFT["cb"])
        number = "DL-1234"
        with connect() as db:
            exchange.finish(db, job, "verifying", "Сверка", number)
        self.reconcile()
        self.assertEqual(self.state(job), "verifying")
        self.data["rows"].append(
            source("Дилеры", number, driver="Не назначен", doc=None, **DRAFT)
        )
        self.versions[number] = {
            "cid": "",
            "blocked": False,
            "ref": payload["reference"],
            "ver": "1",
        }
        self.snapshot()
        self.reconcile()
        self.assertEqual(self.state(job), "confirmed")
        self.assertNotIn("draft", self.request(self.portal)["actions"])

    def test_matching_invoice_without_reference_cannot_confirm_draft(self):
        self.portal["status"] = "work"
        self.snapshot()
        job = self.queue(self.portal, "draft", "coordinator", **DRAFT)
        self.assertEqual(self.claim()["id"], job)
        with connect() as db:
            exchange.finish(db, job, "verifying", "Сверка", "DL-1234")
        self.data["rows"].append(
            source("Дилеры", "DL-1234", driver="Не назначен", doc=None, **DRAFT)
        )
        self.versions["DL-1234"] = {"cid": "", "blocked": False, "ref": "", "ver": "1"}
        self.snapshot()
        self.reconcile()
        self.assertNotEqual(self.state(job), "confirmed")

    def test_abandoned_sending_must_not_replay(self):
        job = self.queue(self.portal, "take")
        self.assertEqual(self.claim()["id"], job)
        with connect() as db:
            db.execute(
                """UPDATE exchange_jobs021 SET created_at=now()-interval '2 hours',
                       updated_at=now()-interval '1 hour' WHERE id=%s""",
                (job,),
            )
        self.reconcile()
        self.assertEqual(self.state(job), "review")
        self.assertIsNone(self.claim())
        self.assertNotIn("take", self.request(self.portal)["actions"])
