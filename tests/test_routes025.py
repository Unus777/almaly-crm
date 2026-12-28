"""Synthetic external orders, single worker and a disposable copy of PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from api import exchange021 as api
from api.access import connect
from scripts import delivery021, logistics024
from scripts import exchange021 as worker
from tests import test_exchange021 as base
from tests import test_packing_exchange022 as pack


class Routes(unittest.TestCase):
    setUpClass = classmethod(base.ExchangeTest.setUpClass.__func__)
    request = base.ExchangeTest.request
    snapshot = base.ExchangeTest.snapshot
    command = base.ExchangeTest.command
    claim = base.ExchangeTest.claim
    state = base.ExchangeTest.state
    reconcile = base.ExchangeTest.reconcile
    submit = pack.PackingExchangeTest.submit
    post = pack.PackingExchangeTest.post

    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CRM_ROUTES_025="1", CRM_PACKING_022="1")
        )
        self.enterContext(patch("api.packing022.parse", return_value=pack.parsed()))
        self.http_calls = self.enterContext(
            patch("scripts.delivery021._request", side_effect=AssertionError)
        )
        base.ExchangeTest.setUp(self)
        self.dealer["cb"]="ЦБ-42"
        self.ozon["cb"]=self.ym["cb"]=""
        self.snapshot()
        self.day = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()
        with connect() as db:
            logistics024.reconcile(db, self.data)

    def market(self, r):
        self.versions.pop(r["number"], None)
        r.update(
            delivery=False,
            driver="",
            status="delivering",
            address="Тест, 3",
            phone="+79990000001",
            pt=[37, 55],
            route025={"eligible": True, "eac_required": True},
            items=[{"qty": 2, "name": "Тест", "offer": "sku"}],
        )
        self.snapshot()
        return {
            "request_id": str(uuid4()),
            "revision": self.request(r, "yunus")["revision"],
            "sha256": pack.DIGEST,
            "confirmed": True,
            "courier_id": "auto",
            "day": self.day,
            "delivery_rub": 1700,
            "lift_rub": 0,
        }

    def test_duplicates_and_permissions(self):
        r = self.ozon
        cmd = self.market(r)
        self.submit(r, cmd, role="office", code=404)
        self.submit(r, dict(cmd, address="fake"), code=422)
        self.submit(r, dict(cmd, day="2025-01-01"), code=422)
        self.submit(r, dict(cmd, lift_rub=True), code=422)
        with ThreadPoolExecutor(4) as pool:
            responses = list(
                pool.map(lambda i: self.submit(r, cmd, role="yunus"), range(4))
            )
        self.assertEqual(len({j["id"] for j in responses}), 1)
        self.submit(r, dict(cmd, request_id=str(uuid4())), code=409)
        self.submit(self.ym, self.market(self.ym), code=409)
        self.assertEqual(self.claim()["action"], "dispatch")
        self.assertIsNone(self.claim())
        self.http_calls.assert_not_called()

    def test_new_market_pdf_and_independent_confirmation(self):
        for r in (self.ozon, self.ym):
            with self.subTest(channel=r["channel"]):
                with connect() as db:
                    db.execute("DELETE FROM exchange_jobs021")
                cb = "ЦБ-10" if r == self.ozon else "ЦБ-11"
                with patch("api.packing022.parse", return_value=pack.parsed(cb)):
                    cmd = self.market(r)
                    self.submit(r, cmd)
                    job = self.claim()
                self.assertEqual(job["payload"]["number"], r["number"])

                def fake(conf, action, r=r, **kw):
                    if action == "create":
                        data = kw["data"]
                        self.assertEqual(
                            data["source"], "ym_remi" if r == self.ym else "ozon_almaly"
                        )
                        self.assertIn("Вес 1С", data["packs"])
                        self.assertNotIn("price", data["comment"])
                        self.assertEqual(data["courier_id"], "auto")
                        return dict(data, status="Новый", ver="1", courier_id="c2")
                    raise AssertionError

                self.http_calls.side_effect = fake
                with patch.object(delivery021, "upload_verified") as upload:
                    outcome = worker._outcome(job, {}, None)
                    upload.assert_called_once_with({}, r["number"], cb, pack.PDF)
                self.assertEqual(outcome[0], "verifying")
                with connect() as db:
                    api.finish(db, job["id"], *outcome)
                r.update(
                    delivery=True,
                    doc={"name": "pack.pdf", "at": "v1"},
                    driver="Михаил",
                    cb=cb,
                    packs=pack.parsed(cb)["packs"],
                    day=self.day,
                    trip024={"amount": "1700", "lift": "0"},
                )
                self.versions[r["number"]] = {
                    "ver": "1",
                    "cid": "c2",
                    "blocked": False,
                    "ref": job["payload"]["reference"],
                }
                self.snapshot()
                self.reconcile()
                self.assertEqual(self.state(job["id"]), "verifying")
                with connect() as db:
                    db.execute(
                        "INSERT INTO company_pdfs020(id,number,name,doc_at,data) VALUES (%s,%s,'pack.pdf','v1',%s)",
                        (r["id"], r["number"], pack.PDF),
                    )
                self.reconcile()
                self.assertEqual(self.state(job["id"]), "confirmed")
                self.assertNotIn("dispatch", self.request(r)["actions"])
                r["delivery"] = False
                r["doc"] = None
                self.versions.pop(r["number"])
                self.snapshot()
                self.assertNotIn("dispatch", self.request(r)["actions"])
        self.assertEqual(self.http_calls.call_count, 2)

    def test_timeout_and_partial_never_replay(self):
        r = self.ozon
        cmd = self.market(r)
        self.submit(r, cmd)
        j = self.claim()
        self.http_calls.side_effect = lambda c, a, **kw: dict(
            kw["data"], status="Новый", ver="1", courier_id="c2"
        )
        with patch.object(delivery021, "upload_verified", side_effect=TimeoutError):
            result = worker._outcome(j, {}, None)
        self.assertEqual(result[0], "review")
        with connect() as db:
            api.finish(db, j["id"], *result)
        self.assertIsNone(self.claim())
        self.submit(r, dict(cmd, request_id=str(uuid4())), code=409)
        self.assertEqual(self.http_calls.call_count, 1)

    def test_legacy_wins_before_worker(self):
        r = self.ozon
        self.submit(r, self.market(r))
        r["delivery"] = True
        self.snapshot()
        self.assertIsNone(self.claim())
        self.http_calls.assert_not_called()

    def test_versioned_date_and_tariff(self):
        r = self.ozon
        cmd = self.command(r, "reschedule", day=self.day)
        self.request(r, body=cmd, code=202)
        j = self.claim()
        self.http_calls.side_effect = None
        d = datetime.fromisoformat(self.day).strftime("%d.%m.%Y")
        self.http_calls.return_value = {
            "rows": [
                {
                    "posting": r["number"],
                    "ver": "124",
                    "courier_id": "rashad",
                    "date": d,
                }
            ],
            "errors": [],
        }
        result = worker._outcome(j, {}, None)
        self.assertEqual(result[0], "verifying")
        self.http_calls.assert_called_once_with(
            {},
            "assign",
            postings=[r["number"]],
            courier_id="rashad",
            data={"date": d, "notify": True},
            expect={r["number"]: {"cid": "rashad", "ver": "123"}},
        )
        with connect() as db:
            api.finish(db, j["id"], *result)
        self.versions[r["number"]]["ver"] = "124"
        self.snapshot()
        self.reconcile()
        self.assertEqual(self.state(j["id"]), "verifying")
        r["day"] = self.day
        self.snapshot()
        self.reconcile()
        self.assertEqual(self.state(j["id"]), "confirmed")
        self.assertNotIn("tariff", self.request(self.dealer, "office")["actions"])
        cmd = self.command(r, "tariff", delivery_rub=1800, lift_rub=0)
        self.request(r, body=dict(cmd, delivery_rub=-5), code=422)
        self.request(r, body=cmd, code=202)
        self.versions[r["number"]]["ver"] = "125"
        self.snapshot()
        self.assertIsNone(self.claim())

    def test_auto_unassign_and_locks(self):
        r = self.dealer
        self.assertNotIn("unassign", self.request(self.ozon)["actions"])
        cmd = self.command(r, "auto", "office")
        self.request(r, "office", cmd, 202)
        j = self.claim()
        self.http_calls.side_effect = None
        self.http_calls.return_value = {
            "rows": [{"posting": r["number"], "ver": "124", "courier_id": "c2"}],
            "errors": [],
        }
        outcome = worker._outcome(j, {}, None)
        self.assertEqual(outcome[3], "c2")
        self.assertEqual(self.http_calls.call_args.kwargs["courier_id"], "auto")
        with connect() as db:
            api.finish(db, j["id"], *outcome)
        self.versions[r["number"]].update(ver="124", cid="c2")
        r["driver"] = "Михаил"
        self.snapshot()
        self.reconcile()
        cmd = self.command(r, "unassign", "office")
        self.request(r, "office", cmd, 202)
        self.assertEqual(self.claim()["payload"]["target"], "")

    def test_cancel_never_overwrites_handover(self):
        r = self.ozon
        self.request(r, body=self.command(r, "cancel", reason="client"), code=202)
        self.assertIsNone(self.claim())
        self.assertFalse(self.request(r)["actions"])
        r.update(status="Доставлен", active=False)
        self.snapshot()
        self.reconcile()
        self.assertEqual(self.request(r)["last"]["state"], "conflict")
        self.http_calls.assert_not_called()

    def test_cancel_and_withdraw(self):
        r = self.ym
        for action, args in (("auto", {}), ("cancel", {"reason": "other"})):
            j = self.request(r, body=self.command(r, action, **args), code=202)
            path = "/api/company/exchange/" + r["id"] + "/withdraw"
            for role, expected in (("yunus", 409), ("director", 200)):
                reply = self.http.post(
                    path,
                    headers={"Authorization": "Bearer " + role},
                    json={"job_id": j["id"], "confirmed": True},
                )
                self.assertEqual(reply.status_code, expected)
            self.assertIsNone(self.claim())
        self.request(r, body=self.command(r, "cancel", reason="other"), code=202)
        r.update(status="Отменён", active=False)
        self.snapshot()
        self.reconcile()
        self.assertEqual(self.request(r)["last"]["state"], "confirmed")

    def test_fbs_blocks_dispatch(self):
        r = self.ozon
        cmd = self.market(r)
        r["fbs"] = True
        self.snapshot()
        self.submit(r, cmd, code=404)
        self.assertIsNone(self.claim())
