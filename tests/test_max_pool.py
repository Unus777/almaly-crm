"""No live MAX, marketplace, push or Google calls. Every class uses a temporary cluster."""

import os
import unittest
from unittest.mock import patch

from api import courier_pool, max_ingest
from api.access import connect
from scripts import logistics024, max_delivery, max_worker
from scripts.company_read import identifier
from tests import test_max_ingest as intake
from tests import test_max_worker as worker
from tests.packing_samples import packing_pdf

PDF = packing_pdf("ЦБ-9901")


class MaxPool(unittest.TestCase):
    setUpClass = classmethod(worker.MaxWorkerIntegrationTest.setUpClass.__func__)
    _cfg = worker.MaxWorkerIntegrationTest._cfg

    def setUp(self):
        self.enterContext(patch.dict(os.environ, CRM_COURIER_POOL="1"))
        worker.MaxWorkerIntegrationTest.setUp(self)

    def send(self, db, posting, src="ozon_almaly", dry=False):
        cfg = self._cfg("1" if dry else "0")
        p = worker._ozon_posting(posting, src=src)
        bot = max_worker.MaxBotWorker(
            cfg, max_api=worker.FakeMaxApi(cfg), market=worker.FakeMarket(cfg, full={posting: p})
        )
        return bot._deliver(db, posting, "ЦБ-9901", False, {"blob": PDF, "name": "ЦБ-9901.pdf"}, src)

    def test_native_invoices_enter_warehouse_once_before_market_sync(self):
        with connect() as db:
            for src, number in (("ozon_almaly", "51000-0101-1"), ("ym_remi", "YM-51001")):
                self.assertTrue(self.send(db, number, src)["ok"])
                board = max_delivery._board_load(db)
                row = next(r for r in board["rows"] if r["number"] == number)
                self.assertEqual(row["driver"], "")
                self.assertTrue(row["delivery"] and row["nativeDelivery"])
                self.assertEqual(row["cb"], "ЦБ-9901")
                self.assertTrue(row["doc"]["at"].startswith("maxbot:"))
                self.assertEqual(row["pt"], [37.61, 55.76])
                self.assertEqual(row["day"], "2026-12-27")
                self.assertTrue(row["window"])
                self.assertEqual(row["items"][0]["offer"], "VHP600822")
                self.assertEqual(row["weight"], 36)
                self.assertNotIn("price", row["items"][0])
                self.assertEqual(board["exchange_versions"][number]["cid"], "")
                self.assertTrue(board["exchange_versions"][number]["native"])
                self.assertTrue(self.send(db, number, src)["ok"])
                self.assertEqual(
                    next(r for r in max_delivery._board_load(db)["rows"] if r["number"] == number)["doc"],
                    row["doc"],
                )
                logistics024.reconcile(db, board)
                self.assertEqual(
                    db.execute(
                        """SELECT count(*) n FROM marketplace_warehouse027 m JOIN order_links l USING(order_id)
                    JOIN logistics_orders024 x USING(source,account_key,external_id)
                    JOIN order_items i USING(order_id)
                    WHERE x.board_key=m.board_key AND m.board_key=%s AND m.pooled AND i.sku='VHP600822'""",
                        (row["id"],),
                    ).fetchone()["n"],
                    1,
                )
            self.assertEqual(db.execute("SELECT count(*) n FROM marketplace_warehouse027").fetchone()["n"], 2)
            self.assertIsNone(db.execute("SELECT 1 FROM courier_state026").fetchone())
            self.assertIsNone(
                db.execute("SELECT 1 FROM notifications WHERE staff_id=%s", (self.courier_id,)).fetchone()
            )

    def test_assignment_survives_repeat_and_closed_orders_stay_closed(self):
        with connect() as db:
            number = "51002-0102-1"
            self.assertTrue(self.send(db, number)["ok"])
            db.execute("UPDATE max_bot_deliveries SET driver='Михаил'")
            self.assertTrue(self.send(db, number)["ok"])
            self.assertEqual(max_delivery._board_load(db)["rows"][0]["driver"], "Михаил")
            for status in ("delivered", "cancelled", "returned"):
                fresh = {
                    "rows": [
                        {
                            "id": identifier("Ozon", number),
                            "number": number,
                            "channel": "Ozon",
                            "status": status,
                            "active": False,
                            "market": status,
                        }
                    ]
                }
                max_ingest.apply(db, fresh)
                self.assertFalse(fresh["rows"][0]["active"])
                self.assertEqual(fresh["rows"][0]["status"], status)

    def test_existing_legacy_trip_keeps_owner_and_metadata(self):
        with connect() as db:
            number = "51003-0102-1"
            row = {
                "id": identifier("Ozon", number),
                "number": number,
                "channel": "Ozon",
                "status": "Согласован",
                "active": True,
                "delivery": True,
                "driver": "Михаил",
            }
            meta = {"cid": "legacy", "ver": "43", "blocked": False}
            board = max_delivery._board_load(db)
            board["rows"].append(row)
            board["exchange_versions"][number] = meta
            max_delivery._board_save(db, board)
            self.assertTrue(self.send(db, number)["ok"])
            after = max_delivery._board_load(db)
            self.assertEqual(after["rows"][0]["driver"], "Михаил")
            self.assertFalse(after["rows"][0].get("nativeDelivery"))
            self.assertEqual(after["exchange_versions"][number], meta)
            self.assertEqual(len(after["rows"]), 1)
            self.assertIsNone(db.execute("SELECT 1 FROM max_bot_deliveries").fetchone())

    def test_driver_and_job_survive_pdf_correction_until_cancellation(self):
        number = "51007-0102-1"
        key = identifier("Ozon", number)
        with connect() as db:
            self.assertTrue(self.send(db, number)["ok"])
            courier_pool.assign(db, key, {"id": str(self.courier_id), "name": "Рашад"})
            old = db.execute("SELECT * FROM marketplace_warehouse027 WHERE board_key=%s", (key,)).fetchone()
            corrected = max_delivery.update_cb(
                db,
                channel="Ozon",
                number=number,
                cb="ЦБ-9901",
                pdf_bytes=PDF + b"\n",
                file_name="v2.pdf",
                parsed_items=[{"offer": "VHP600822", "qty": 2}],
                diff_head="изменение",
                diff_detail="",
                stamp_text="12:00",
            )
            self.assertEqual(corrected["status"], "updated")
            new = db.execute("SELECT * FROM marketplace_warehouse027 WHERE board_key=%s", (key,)).fetchone()
            self.assertEqual(new["pool_owner"], self.courier_id)
            self.assertEqual(new["job_id"], old["job_id"])
            self.assertNotEqual(new["doc_sha"], old["doc_sha"])
            self.assertIsNone(
                db.execute("SELECT 1 FROM notifications WHERE staff_id=%s", (self.courier_id,)).fetchone()
            )
            for _ in range(2):
                max_delivery.cancel_order(db, channel="Ozon", number=number)
            self.assertEqual(
                db.execute("SELECT state FROM warehouse_jobs WHERE id=%s", (old["job_id"],)).fetchone()[
                    "state"
                ],
                "cancelled",
            )
            self.assertEqual(
                db.execute("SELECT count(*) n FROM notifications WHERE kind='courier.cancelled'").fetchone()[
                    "n"
                ],
                1,
            )
            self.assertIsNone(db.execute("SELECT 1 FROM courier_state026").fetchone())

    def test_dry_run_does_not_promise_early_courier_push(self):
        with connect() as db:
            outcome = self.send(db, "51004-0102-1", dry=True)
            self.assertNotIn("отправил пуш", outcome["text"])
            self.assertIsNone(db.execute("SELECT 1 FROM max_bot_deliveries").fetchone())

    def test_worker_rejects_reused_invoice_and_change_after_dispatch(self):
        number = "51008-0102-1"
        with connect() as db:
            self.assertTrue(self.send(db, number)["ok"])
            self.assertFalse(self.send(db, "51009-0102-1")["ok"])
            db.execute(
                "UPDATE warehouse_jobs SET state='shipped' WHERE id IN (SELECT job_id FROM marketplace_warehouse027)"
            )
            outcome = max_delivery.update_cb(
                db,
                channel="Ozon",
                number=number,
                cb="ЦБ-9901",
                pdf_bytes=PDF + b"\n",
                file_name="v2.pdf",
                parsed_items=[{"offer": "VHP600822", "qty": 2}],
                diff_head="изменение",
                diff_detail="",
                stamp_text="13:00",
            )
            self.assertEqual(outcome["status"], "trip_closed")
            self.assertEqual(db.execute("SELECT count(*) n FROM max_bot_deliveries").fetchone()["n"], 1)
            self.assertEqual(db.execute("SELECT data FROM max_bot_pdfs").fetchone()["data"], PDF)

    def test_closed_and_unapproved_sources_cannot_enter_pool(self):
        with connect() as db:
            self.assertFalse(self.send(db, "51005-0102-1", "ozon_remi")["ok"])
            number = "51006-0102-1"
            board = max_delivery._board_load(db)
            board["rows"].append(
                {
                    "id": identifier("Ozon", number),
                    "number": number,
                    "channel": "Ozon",
                    "status": "delivered",
                    "active": False,
                    "market": "delivered",
                }
            )
            max_delivery._board_save(db, board)
            self.assertFalse(self.send(db, number)["ok"])
            self.assertIsNone(db.execute("SELECT 1 FROM max_bot_deliveries").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM max_bot_pdfs").fetchone())


class MaxPoolDirect(unittest.TestCase):
    post = intake.MaxIngestTest.post
    row = intake.MaxIngestTest.row

    @classmethod
    def setUpClass(cls):
        intake.MaxIngestTest.setUpClass.__func__(cls)
        with connect() as db:
            db.execute("INSERT INTO staff(display_name, identity_subject) VALUES ('Юнус','yunus')")
            db.execute(
                "INSERT INTO staff_roles(staff_id,role) SELECT id,'coordinator' FROM staff WHERE identity_subject='yunus'"
            )

    def test_direct_and_pending_pdf_keep_free_delivery_after_rebuild(self):
        with patch.dict(
            os.environ, CRM_COURIER_POOL="1", CRM_COURIER_026="1", MAX_BOT_INGEST_TOKEN=intake.TOKEN
        ):
            number = "YM-51010"
            key = identifier("Яндекс Маркет", number)
            row = {
                "id": key,
                "channel": "Яндекс Маркет",
                "number": number,
                "status": "awaiting_packaging",
                "market": "awaiting_packaging",
                "active": True,
                "delivery": False,
                "route025": {"eligible": True, "delivery_rub": 500},
                "address": "Пункт 1",
                "phone": "+70000000000",
                "items": [{"offer": "VHP600822", "qty": 1}],
            }
            with connect() as db:
                logistics024.reconcile(db, {"rows": [row]})
                board = max_delivery._board_load(db)
                board["rows"] = [row]
                max_delivery._board_save(db, board)
            response = self.post(
                "documents", {"order_number": number, "cb_number": "ЦБ-9901", "pdf_base64": intake.b64(PDF)}
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["warehouse_linked"])
            self.assertTrue(response.json()["pooled"])
            self.assertEqual(self.row(key)["status"], "Новый")
            self.assertNotIn("route025", self.row(key))
            again = self.post(
                "documents", {"order_number": number, "cb_number": "ЦБ-9901", "pdf_base64": intake.b64(PDF)}
            )
            self.assertEqual(again.json()["outcome"], "unchanged")
            self.assertTrue(again.json()["pooled"])
            with connect() as db:
                self.assertIsNotNone(
                    db.execute(
                        "SELECT 1 FROM marketplace_warehouse027 WHERE board_key=%s AND pooled", (key,)
                    ).fetchone()
                )
                fresh = {"rows": [row.copy()]}
                max_ingest.apply(db, fresh)
                self.assertTrue(fresh["rows"][0]["nativeDelivery"])
                self.assertEqual(fresh["rows"][0]["driver"], "")
                self.assertTrue(fresh["exchange_versions"][number]["native"])
                for blocked in ({"fbs": True}, {"route025": {"eligible": False}}, {"active": False}):
                    fresh = {"rows": [{**row, **blocked}]}
                    max_ingest.apply(db, fresh)
                    self.assertFalse(fresh["rows"][0]["delivery"])
            self.assertEqual(
                self.post("events", {"order_number": number, "event": "cancelled"}).status_code, 200
            )
            changed = self.post(
                "documents",
                {
                    "order_number": number,
                    "cb_number": "ЦБ-9901",
                    "replace": True,
                    "pdf_base64": intake.b64(PDF + b"\n"),
                },
            )
            self.assertEqual(changed.status_code, 409)

    def test_pending_pdf_activates_once_after_eligible_order_arrives(self):
        number = "51112-0001-1"
        key = identifier("Ozon", number)
        with patch.dict(
            os.environ, CRM_COURIER_POOL="1", CRM_COURIER_026="1", MAX_BOT_INGEST_TOKEN=intake.TOKEN
        ):
            body = {"order_number": number, "source": "ozon_almaly", "pdf_base64": intake.b64(PDF)}
            pending = self.post("documents", body).json()
            self.assertEqual(pending["outcome"], "pending")
            self.assertFalse(pending["warehouse_linked"])
            self.assertFalse(pending["pooled"])
            conflict = self.post(
                "documents",
                {
                    **body,
                    "order_number": "51113-0001-1",
                    "pdf_base64": intake.b64(PDF + b"\n"),
                    "replace": True,
                },
            )
            self.assertEqual((conflict.status_code, conflict.json().get("detail")), (409, "invoice_in_use"))
            with connect() as db:
                row = {
                    "id": key,
                    "channel": "Ozon",
                    "number": number,
                    "status": "awaiting_deliver",
                    "market": "awaiting_deliver",
                    "active": True,
                    "route025": {"eligible": True},
                    "address": "Пункт 2",
                    "items": [{"offer": "VHP600822", "qty": 1}],
                }
                logistics024.reconcile(db, {"rows": [row]})
                for _ in range(2):
                    board = {"rows": [row.copy()]}
                    max_ingest.apply(db, board)
                    max_ingest._sync(db, board, board["rows"][0])
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) n FROM marketplace_warehouse027 WHERE board_key=%s AND pooled", (key,)
                    ).fetchone()["n"],
                    1,
                )
                max_delivery._board_save(db, board)
                db.execute(
                    """UPDATE warehouse_jobs SET state='shipped'
                       WHERE id=(SELECT job_id FROM marketplace_warehouse027 WHERE board_key=%s)""",
                    (key,),
                )
            attempt = self.post("documents", {**body, "replace": True, "pdf_base64": intake.b64(PDF + b"\n")})
            self.assertEqual((attempt.status_code, attempt.json().get("detail")), (409, "trip_closed"))
            self.assertEqual(self.post("documents", body).json()["outcome"], "unchanged")

    def test_rejects_mismatched_invoice_or_cabinet(self):
        with patch.dict(
            os.environ, CRM_COURIER_POOL="1", CRM_COURIER_026="1", MAX_BOT_INGEST_TOKEN=intake.TOKEN
        ):
            body = {"order_number": "51111-0102-1", "channel": "Ozon", "pdf_base64": intake.b64(PDF)}
            for fields, code in (
                ({"cb_number": "ЦБ-0007"}, 409),
                ({"source": "ozon_remi"}, 422),
                ({"source": "ym_remi"}, 422),
                ({"pdf_base64": intake.b64(intake.PDF)}, 422),
            ):
                self.assertEqual(self.post("documents", {**body, **fields}).status_code, code)
            with connect() as db:
                self.assertIsNone(
                    db.execute("SELECT 1 FROM max_bot_pdfs WHERE number=%s", (body["order_number"],)).fetchone()
                )
