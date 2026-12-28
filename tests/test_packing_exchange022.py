"""Packing commands against the unified app and disposable 021 PostgreSQL fixture."""

import hashlib
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from api import exchange021 as exchange
from api.access import connect
from scripts import delivery021
from scripts import exchange021 as worker
from tests import test_exchange021 as base

PDF = b"%PDF-1.7\nSynthetic packing list\n%%EOF\n"
DIGEST = hashlib.sha256(PDF).hexdigest()
INSPECT = "/api/company/packing/inspect"


def parsed(cb="ЦБ-10", count=2):
    weight = count * 30
    return {
        "cb": cb,
        "packs": f"{count} уп · Тест | Всего упаковок: {count} | Вес 1С: {weight} кг",
        "count": count,
        "kg": weight,
        "items": [{"name": "Тест", "packs": count, "kg": weight}],
    }


class PackingExchangeTest(unittest.TestCase):
    # Bind only the fixture methods. Inheriting ExchangeTest would run its tests twice.
    setUpClass = classmethod(base.ExchangeTest.setUpClass.__func__)
    snapshot = base.ExchangeTest.snapshot
    request = base.ExchangeTest.request
    claim = base.ExchangeTest.claim
    state = base.ExchangeTest.state

    def setUp(self):
        self.enterContext(patch.dict(os.environ, CRM_PACKING_022="1"))
        self.parse = self.enterContext(
            patch("api.packing022.parse", return_value=parsed())
        )
        base.ExchangeTest.setUp(self)
        self.ozon.update(cb="ЦБ-11")
        self.ym.update(cb="УУЦБ-12")
        self.dealer.update(doc=None)
        self.portal.update(status="work")
        self.snapshot()

    def post(
        self,
        path,
        *,
        role="director",
        body=PDF,
        mime="application/pdf",
        command=None,
        code=202,
    ):
        headers = {"Content-Type": mime}
        if role:
            headers["Authorization"] = "Bearer " + role
        if command is not None:
            headers["X-CRM-Command"] = quote(
                json.dumps(command, ensure_ascii=False, separators=(",", ":")), safe=""
            )
        response = self.http.post(path, headers=headers, content=body)
        self.assertIn(
            response.status_code,
            (code,) if isinstance(code, int) else code,
            (role, path, response.status_code, response.text[:200]),
        )
        if response.is_success:
            return response.json()

    def submit(self, row, command, **options):
        return self.post(
            f"/api/company/exchange/{row['id']}/packing", command=command, **options
        )

    def command(self, row, role="director", mode="attach"):
        state = self.request(row, role)
        self.assertEqual(state["packing"], mode)
        body = {
            "request_id": str(uuid4()),
            "revision": state["revision"],
            "confirmed": True,
            "sha256": DIGEST,
        }
        if mode == "draft":
            body.update(
                address=base.DRAFT["address"],
                phone=base.DRAFT["phone"],
                day=(datetime.now(UTC).date() + timedelta(days=2)).isoformat(),
            )
        return body

    def test_preview_identifies_exact_bytes_without_enqueueing(self):
        result = self.post(INSPECT, role="office", code=200)
        self.assertEqual(result, {**parsed(), "sha256": DIGEST})
        self.parse.assert_called_once_with(PDF)
        self.assertIsNone(self.claim())
        self.assertIsNone(self.request(self.dealer)["last"])

    def test_request_limits_and_command_required(self):
        self.post(INSPECT, mime="text/plain", code=415)
        self.post(INSPECT, body=PDF + b"x" * (8 * 1024 * 1024), code=413)
        self.submit(self.dealer, None, code=(400, 422))
        self.submit(self.dealer, self.command(self.dealer), mime="text/plain", code=415)
        self.assertIsNone(self.claim())

    def test_anonymous_role_and_channel_boundaries(self):
        command = self.command(self.dealer)
        self.post(INSPECT, role=None, code=401)
        self.submit(self.dealer, command, role=None, code=401)
        for role in ("sales", "warehouse", "courier", "tel"):
            self.post(INSPECT, role=role, code=403)
            self.submit(self.dealer, command, role=role, code=(403, 404))
        self.submit(self.dealer, command, role="yunus", code=(403, 404))
        for row in (self.ozon, self.ym):
            body = self.command(row, role="yunus")
            self.submit(row, body, role="office", code=(403, 404))
        self.assertIsNone(self.claim())

    def test_disabled_flags_prevent_upload(self):
        command = self.command(self.dealer)
        for flag in ("CRM_PACKING_022", "CRM_EXCHANGE_021"):
            with patch.dict(os.environ, {flag: "0"}):
                self.post(INSPECT, code=(404, 503))
                self.submit(self.dealer, command, code=(404, 503))
        self.assertIsNone(self.claim())

    def test_confirmation_digest_and_invoice_are_required(self):
        command = self.command(self.dealer)
        for change in (
            {"confirmed": False},
            {"confirmed": "true"},
            {"request_id": "bad"},
            {"sha256": "0" * 64},
            {"cb": "ЦБ-11"},
            {"packs": "99 уп"},
            {"courier_id": "c2"},
        ):
            self.submit(self.dealer, command | change, code=(409, 422))
        self.submit(self.dealer, command, body=PDF + b"modified", code=(409, 422))
        self.parse.return_value = parsed("ЦБ-999")
        self.submit(self.dealer, command, code=(409, 422))
        self.assertIsNone(self.claim())
        self.assertIsNone(self.request(self.dealer)["last"])

    def test_attach_idempotency_and_claim(self):
        cmd = self.command(self.dealer, "office")
        result = self.submit(self.dealer, cmd, role="office")
        self.assertEqual(result["id"], cmd["request_id"])
        self.assertEqual(result["state"], "queued")
        self.assertEqual(
            self.submit(self.dealer, cmd, role="office")["id"], result["id"]
        )
        self.submit(self.dealer, cmd, role="coordinator", code=409)
        self.submit(
            self.dealer, dict(cmd, request_id=str(uuid4())), role="office", code=409
        )
        other = PDF + b"\n"
        self.submit(
            self.dealer,
            dict(cmd, sha256=hashlib.sha256(other).hexdigest()),
            role="office",
            body=other,
            code=409,
        )
        state = self.request(self.dealer)
        self.assertEqual(state["last"]["action"], "packing")
        self.assertIsNone(state["packing"])
        self.assertNotIn("assign", state["actions"])
        self.assertNotIn("content", state["last"])
        job = self.claim()
        self.assertEqual(str(job["id"]), result["id"])
        self.assertEqual(job["action"], "packing")
        self.assertEqual(
            job["payload"], {"number": self.dealer["number"], "ver": "123", "cid": ""}
        )
        self.assert_packing(job, parsed())
        self.assertIsNone(self.claim())

    def assert_packing(self, job, expected):
        self.assertEqual(job["packing"]["content"], PDF)
        self.assertEqual(job["packing"]["cb"], expected["cb"])
        self.assertEqual(job["packing"]["packs"], expected["packs"])

    def test_marketplace_can_attach_when_invoice_not_set(self):
        self.ym["cb"] = ""
        self.snapshot()
        self.parse.return_value = parsed("УУЦБ-12")
        self.submit(self.ym, self.command(self.ym, "yunus"), role="yunus")
        job = self.claim()
        self.assertEqual(
            job["payload"], {"number": "YM-1234", "ver": "123", "cid": "rashad"}
        )
        self.assert_packing(job, parsed("УУЦБ-12"))

    def test_verify_exact_file_then_assign_and_download_as_courier(self):
        self.submit(self.dealer, self.command(self.dealer, "office"), role="office")
        num = self.dealer["number"]
        job = self.claim()
        with patch.object(
            delivery021, "attach_packing", return_value={"posting": num}
        ) as attach:
            outcome = worker._outcome(job, {}, {})
        self.assertEqual(outcome[0], "verifying")
        self.assertEqual(attach.call_args.kwargs["content"], PDF)
        self.assertEqual(attach.call_args.kwargs["packs"], parsed()["packs"])
        with connect() as db:
            exchange.finish(db, job["id"], *outcome)
        self.dealer.update(
            doc={"name": "packing.pdf", "at": "test-version"}, packs=parsed()["packs"]
        )
        self.versions[num]["ver"] = "124"
        self.snapshot()
        base.ExchangeTest.reconcile(self)
        self.assertEqual(self.state(job["id"]), "verifying")
        self.assertNotIn("assign", self.request(self.dealer)["actions"])
        with connect() as db:
            db.execute("UPDATE company_pdfs020 SET data=%s WHERE number=%s", (PDF, num))
            exchange.reconcile(db)
        self.assertEqual(self.state(job["id"]), "confirmed")
        command = base.ExchangeTest.command(
            self, self.dealer, "assign", courier_id="c2"
        )
        self.request(self.dealer, "director", command, 202)
        assign = self.claim()
        with patch.object(delivery021, "assign", return_value={"posting": num}):
            outcome = worker._outcome(assign, {}, {})
        with connect() as db:
            exchange.finish(db, assign["id"], *outcome)
        self.versions[num].update(cid="c2", ver="125")
        self.dealer["driver"] = "Михаил"
        self.snapshot()
        base.ExchangeTest.reconcile(self)
        self.assertEqual(self.state(assign["id"]), "confirmed")
        path = "/api/company/documents/" + self.dealer["id"]
        headers = {"Authorization": "Bearer courier2"}
        with patch.dict(os.environ, CRM_DOMAIN="test.invalid"):
            self.assertEqual(self.http.get(path, headers=headers).content, PDF)
            self.assertEqual(
                self.http.get(
                    path, headers={"Authorization": "Bearer courier"}
                ).status_code,
                404,
            )
        board = self.http.get("/api/company/board", headers=headers).json()
        self.assertEqual(
            [(r["cb"], r["packs"]) for r in board["rows"]],
            [(parsed()["cb"], parsed()["packs"])],
        )

    def test_new_draft_partial_failure_keeps_posting_and_blocks_repeat(self):
        self.parse.return_value = parsed("УУЦБ-5201", 3)
        cmd = self.command(self.portal, mode="draft")
        self.submit(self.portal, cmd)
        job = self.claim()
        created = {"posting": "DL-0022", "ver": "1", "sheet_written": True}
        with (
            patch.object(worker.portal021, "inspect_order", return_value="work"),
            patch.object(delivery021, "draft", return_value=created) as draft,
            patch.object(
                delivery021, "attach_packing", side_effect=delivery021.Rejected()
            ),
        ):
            outcome = worker._outcome(job, {}, {})
        self.assertEqual((outcome[0], outcome[2]), ("review", created["posting"]))
        draft.assert_called_once()
        with connect() as db:
            exchange.finish(db, job["id"], *outcome)
        self.assertEqual(self.submit(self.portal, cmd)["state"], "review")
        self.submit(self.portal, dict(cmd, request_id=str(uuid4())), code=409)
        self.assertIsNone(self.claim())

    def test_no_overwrite_or_attach_to_closed_or_stale_source(self):
        command = self.command(self.dealer)
        self.dealer["doc"] = {"name": "packing.pdf", "at": "test-version"}
        self.ozon.update(status="Доставлен", active=False)
        self.portal["status"] = "cancel"
        self.snapshot()
        for row in (self.dealer, self.ozon, self.portal):
            self.assertIsNone(self.request(row)["packing"])
        self.submit(self.dealer, command, code=409)
        self.snapshot(age=24)
        self.assertIsNone(self.request(self.ym)["packing"])
        self.assertIsNone(self.claim())

    def test_changed_version_before_submit_or_send(self):
        cmd = self.command(self.dealer)
        meta = self.versions[self.dealer["number"]]
        meta["ver"] = "124"
        self.snapshot()
        self.submit(self.dealer, cmd, code=409)
        result = self.submit(self.dealer, self.command(self.dealer))
        meta["ver"] = "125"
        self.snapshot()
        self.assertIsNone(self.claim())
        self.assertEqual(self.state(result["id"]), "conflict")

    def check_draft(self, row, role):
        invoice = self.parse.return_value = parsed(base.DRAFT["cb"], 3)
        cmd = self.command(row, role, "draft")
        self.submit(row, dict(cmd, phone="123"), role=role, code=422)
        self.submit(row, dict(cmd, address="=SUM(A1)"), role=role, code=422)
        result = self.submit(row, cmd, role=role)
        self.assertEqual(self.request(row, role)["last"]["action"], "draft")
        job = self.claim()
        self.assertEqual(str(job["id"]), result["id"])
        self.assertEqual(job["action"], "draft")
        self.assertEqual(str(job["row"]["id"]), row["id"])
        self.assert_packing(job, invoice)
        payload = job["payload"]
        self.assertEqual(payload["cb"], invoice["cb"])
        self.assertEqual(payload["address"], cmd["address"])
        self.assertEqual(payload["phone"], cmd["phone"].lstrip("+"))
        self.assertEqual(payload["day"], cmd["day"])
        self.assertEqual(payload["reference"], "CRM-021-" + cmd["request_id"])
        self.assertIsNone(self.claim())

    def test_portal_draft_requires_work_status_and_unique_invoice(self):
        self.portal["status"] = "new"
        self.snapshot()
        self.assertIsNone(self.request(self.portal)["packing"])
        self.portal["status"] = "work"
        self.snapshot()
        self.parse.return_value = parsed(self.dealer["cb"], 3)
        self.submit(self.portal, self.command(self.portal, mode="draft"), code=409)
        self.assertIsNone(self.claim())
        self.check_draft(self.portal, "coordinator")

    def test_internal_dealer_shipment_with_uuid(self):
        def create(path, **body):
            result = self.http.post(
                "/api/" + path, headers={"Authorization": "Bearer office"}, json=body
            )
            self.assertEqual(result.status_code, 201, result.text[:200])
            return result.json()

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
            address=base.DRAFT["address"],
            phone=base.DRAFT["phone"],
            items=[{"item_id": order["items"][0]["id"], "planned": 3}],
        )
        self.request(shipment, "yunus", code=(403, 404))
        self.check_draft(shipment, "office")
