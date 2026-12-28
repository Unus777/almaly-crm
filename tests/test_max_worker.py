"""Unit and PostgreSQL integration tests for scripts.max_worker, max_pdf, max_format, max_delivery."""

from datetime import UTC, datetime
import json
import os
import unittest
from unittest.mock import patch
from uuid import UUID

from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api.access import connect
from api.sources020 import initialize
from scripts import access019, max_delivery, max_format, max_pdf, max_worker
from scripts.local import temporary_cluster
from tests.packing_samples import packing_pdf


class FakeMaxApi(max_worker.MaxApiClient):
    def __init__(self, cfg, *, updates=None, files=None):
        super().__init__(cfg)
        self.updates = list(updates or [])
        self.files = dict(files or {})
        self.sent: list[dict] = []
        self._seq = 0

    def request(self, method, path, query=None, body=None):
        if method.upper() == "GET" and path == "/updates":
            ups = self.updates
            self.updates = []
            return {"updates": ups, "marker": "mk-next-1"}
        if method.upper() == "POST" and path == "/messages":
            self._seq += 1
            mid = f"mid.test.{self._seq}"
            self.sent.append({"where": query, "body": body, "mid": mid})
            return {"message": {"body": {"mid": mid}}}
        raise AssertionError(f"Unexpected Max API call: {method} {path}")

    def download(self, url):
        if url not in self.files:
            raise RuntimeError(f"missing fake file {url}")
        return self.files[url]


class FakeMarket(max_worker.MarketReadClient):
    def __init__(self, cfg, *, orders=None, delivering=None, cancelled=None, returns=None, full=None, prices=None):
        super().__init__(cfg)
        self.orders = orders or {}
        self.delivering = delivering or {}
        self.cancelled = cancelled or {}
        self.returns = returns or {}
        self.full = full or {}
        self.prices = prices or {}

    def list_orders(self, src, now_ms):
        return list(self.orders.get(src, []))

    def list_delivering(self, src, now_ms):
        return list(self.delivering.get(src, []))

    def list_cancelled(self, src, now_ms):
        return list(self.cancelled.get(src, []))

    def list_returns(self, src, now_ms):
        return list(self.returns.get(src, [])), []

    def get_order(self, src, posting):
        if (src, posting) in self.full:
            return self.full[(src, posting)]
        if posting in self.full:
            return self.full[posting]
        raise RuntimeError(f"no fake order {src}/{posting}")

    def get_prices_or_bids(self, src, offers):
        return dict(self.prices.get(src, {}))


def _ozon_posting(
    number="0000000001-9001-1",
    offer="VHP600822",
    name="Керамогранит ROSE ONYX 60*60 глянцевый 1 сорт, 1,8 м",
    qty=1,
    price="5000",
    warehouse_id=999999,
    status="awaiting_deliver",
    in_process_at="2026-12-26T12:00:00Z",
    src="ozon_almaly",
):
    return {
        "mb_src": src,
        "posting_number": number,
        "order_number": number.split("-")[0],
        "status": status,
        "in_process_at": in_process_at,
        "shipment_date": "2026-12-27T10:00:00Z",
        "products": [{"offer_id": offer, "name": name, "quantity": qty, "price": price, "sku": "111"}],
        "customer": {
            "name": "Иван Тестов",
            "phone": "+79991234567",
            "address": {
                "address_tail": "Тестовый город, ул. Примерная, д. 10, кв. 5",
                "latitude": 55.76,
                "longitude": 37.61,
                "comment": "код 1234",
            },
        },
        "addressee": {"name": "Иван Тестов", "phone": "+79991234567", "pin": ""},
        "delivery_price": "2500",
        "prr_option": {"code": "lift", "price": 500, "floor": 4},
        "delivery_method": {"name": "Курьер Алмалы", "warehouse_id": warehouse_id, "warehouse": "Балашиха"},
        "analytics_data": {
            "region": "Москва",
            "city": "Москва",
            "delivery_date_begin": "2026-12-27T10:00:00Z",
            "delivery_date_end": "2026-12-27T18:00:00Z",
        },
        "product_attributes": [{"offer_id": offer, "weight": 36000, "weight_unit": "g"}],
    }


class MaxPdfAndFormatUnitTest(unittest.TestCase):
    def test_cb_and_uucb_pdf_fixtures(self):
        expected = {
            "cb-9901.pdf": (["ЦБ-9901"], [{"offer": "VHP600822", "qty": 1}], 1),
            "cb-9902.pdf": (["ЦБ-9902"], [{"offer": "VHP600822", "qty": 14}, {"offer": "VHP600826", "qty": 4}], 18),
            "cb-9903.pdf": (["ЦБ-9903"], [{"offer": "VHF600085C", "qty": 10}, {"offer": "VHP600801", "qty": 2}], 12),
            "uucb-9904.pdf": (["УУЦБ-9904"], [{"offer": "VHF600246", "qty": 6}], 6),
            "uucb-9905.pdf": (["УУЦБ-9905"], [{"offer": "VHF600188", "qty": 15}], 15),
            "CB-9906.pdf": (["ЦБ-9906"], [{"offer": "VHP600813", "qty": 3}], 3),
        }
        for fname, (cbs, items, total) in expected.items():
            blob = packing_pdf(max_pdf.cb_from_name(fname))
            txt = max_pdf.extract_text(blob)
            self.assertEqual(max_pdf.cb_from_text(txt), cbs, fname)
            parsed = max_pdf.parse_cb_items(txt)
            self.assertEqual(parsed, {"items": items, "total": total}, fname)
            ver = max_pdf.verify_cb(txt, items)
            self.assertTrue(ver["ok"], f"{fname}: {ver}")
            # Mismatch check
            wrong = [{"offer": items[0]["offer"], "qty": items[0]["qty"] + 3}]
            self.assertFalse(max_pdf.verify_cb(txt, wrong)["ok"])

    def test_ym_v20_subsidies_and_rub_m2(self):
        order_dto = {
            "id": 555001,
            "status": "PROCESSING",
            "paymentType": "PREPAID",
            "creationDate": "26-12-2026 12:00:00",
            "deliveryTotal": 3000,
            "items": [
                {
                    "id": 1,
                    "offerId": "VHP600822",
                    "offerName": "Керамогранит ROSE ONYX 60*60 глянцевый, 1,8 м",
                    "count": 2,
                    "price": 3200,
                    "subsidies": [{"type": "YANDEX_CASHBACK", "amount": 800}],
                }
            ],
            "delivery": {
                "type": "DELIVERY",
                "address": {"city": "Москва", "street": "Арбат", "house": "1", "phone": "+79990001122"},
                "dates": {"fromDate": "28-12-2026", "fromTime": "10:00", "toTime": "18:00"},
            },
        }
        p = max_format.ym_posting(order_dto)
        self.assertEqual(p["posting_number"], "YM-555001")
        # Seller sale price = 3200 + 800 = 4000
        self.assertEqual(p["products"][0]["price"], 4000.0)
        # With 5% boost (prepaid): pct = 49.5 + 5 + 3.3 = 57.8%, net = 4000*(1-0.578) - 0.12 = 1687.88, /1.8 = 937.71 -> 938
        txt = max_format.order_text(p, {"VHP600822": 5.0}, "ym_remi")
        self.assertEqual(
            txt,
            "2 уп, VHP600822\nКерамогранит ROSE ONYX 60x60\n938 руб м2\nпродажа яндекс маркет · Рэми Керамик",
        )
        # Postpaid: no 3.3% transfer, no 0.12 accept -> pct = 54.5%, net = 1820 / 1.8 = 1011
        p_post = dict(p, ym_payment="POSTPAID")
        txt_post = max_format.order_text(p_post, {"VHP600822": 5.0}, "ym_remi")
        self.assertIn("1011 руб м2", txt_post)

    def test_ozon_v21_fresh_delivering_6h_window(self):
        now_ms = int(datetime(2026, 12, 26, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
        fresh = {"status": "delivering", "in_process_at": "2026-12-26T12:00:00Z"}  # 3h old, >= 11:35Z
        too_old_cutoff = {"status": "delivering", "in_process_at": "2026-12-26T11:30:00Z"}  # before 11:35Z
        too_old_6h = {"status": "delivering", "in_process_at": "2026-12-26T08:00:00Z"}  # 7h old
        not_deliv = {"status": "awaiting_deliver", "in_process_at": "2026-12-26T14:00:00Z"}
        self.assertTrue(max_format.fresh_delivering(fresh, now_ms))
        self.assertFalse(max_format.fresh_delivering(too_old_cutoff, now_ms))
        self.assertFalse(max_format.fresh_delivering(too_old_6h, now_ms))
        self.assertFalse(max_format.fresh_delivering(not_deliv, now_ms))

    def test_read_only_ozon_guard(self):
        cli = max_worker.MarketReadClient({"OZON_CLIENT_ID": "1", "OZON_API_KEY": "k"})
        with self.assertRaises(RuntimeError):
            cli._ozon("/v2/posting/fbs/ship", {}, "ozon_almaly")


class MaxWorkerIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "CRM_", "VAPID", "MAX_"))}
        env["CRM_DATABASE_URL"] = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        env["CRM_COURIER_026"] = "1"
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        with connect() as db:
            initialize(db)
            # Seed active courier Rashad + warehouse worker + coordinator + push subscription
            cls.courier_id = db.execute(
                "INSERT INTO staff(display_name, identity_subject, active) VALUES ('Рашад', 'courier', true) RETURNING id"
            ).fetchone()["id"]
            db.execute("INSERT INTO staff_roles(staff_id, role) VALUES (%s, 'courier')", (cls.courier_id,))
            db.execute(
                """INSERT INTO web_push_subscriptions(staff_id, endpoint, p256dh, auth, user_agent)
                   VALUES (%s, 'https://push.example/rashad-1', 'p256key', 'authkey', 'test')""",
                (cls.courier_id,),
            )
            cls.coord_id = db.execute(
                "INSERT INTO staff(display_name, identity_subject, active) VALUES ('Юнус', 'yunus', true) RETURNING id"
            ).fetchone()["id"]
            db.execute("INSERT INTO staff_roles(staff_id, role) VALUES (%s, 'coordinator')", (cls.coord_id,))
            wh = db.execute("SELECT id FROM warehouses WHERE code='balashikha' LIMIT 1").fetchone()
            cls.wh_id = wh["id"]

    def setUp(self):
        with connect() as db:
            for tbl in (
                "web_push_deliveries",
                "notifications",
                "courier_events026",
                "courier_state026",
                "courier_boot026",
                "marketplace_warehouse027",
                "warehouse_boot027",
                "max_bot_deliveries",
                "max_bot_pdfs",
                "max_bot_events",
                "max_bot_state",
                "company_pdfs020",
            ):
                db.execute(f"DELETE FROM crm.{tbl}")
            # Mark boots initialized so notifications fire immediately
            db.execute("INSERT INTO crm.courier_boot026(singleton) VALUES (true)")
            db.execute("INSERT INTO crm.warehouse_boot027(singleton) VALUES (true)")
            db.execute(
                """INSERT INTO crm.company_sources020(singleton, data) VALUES (true, %s)
                   ON CONFLICT (singleton) DO UPDATE SET data=excluded.data""",
                (Jsonb({"rows": [], "sheetsAt": "2026-12-26T00:00:00+00:00", "ozonAt": "2026-12-26T00:00:00+00:00", "exchange_versions": {}}),),
            )

    def _cfg(self, dry="0"):
        return {
            "MAX_BOT_TOKEN": "tok-test",
            "MAX_CHAT_ID": "-99901",
            "MAX_DRY_RUN": dry,
            "MAX_DEFAULT_COURIER": "Рашад",
            "OZON_CLIENT_ID": "123",
            "OZON_API_KEY": "key",
        }

    def test_import_state_and_manual_posts_dedup(self):
        gas_dump = {
            "MB_MARKER": "mk-gas-42",
            "MB_BOT_ID": "999",
            "MB_STATE_N": "1",
            "MB_STATE_0": json.dumps({"seen": {"OLD-1": max_worker.today_day() - 1, "STALE-1": max_worker.today_day() - 40}, "orders": {}, "mids": {}}),
        }
        with connect() as db:
            stats = max_worker.import_gas_state(db, gas_dump)
            self.assertEqual(stats["marker"], "mk-gas-42")
            st = max_worker.load_state(db)
            self.assertIn("OLD-1", st["seen"])
            self.assertNotIn("STALE-1", st["seen"])
            for mp in max_format.MANUAL_POSTS:
                self.assertIn(mp["posting"], st["seen"])
                self.assertEqual(st["mids"][mp["mid"]], mp["posting"])

    def test_dry_run_sends_nothing_and_mutates_nothing(self):
        p = _ozon_posting("DRY-001")
        cfg = self._cfg(dry="1")
        api = FakeMaxApi(cfg)
        mkt = FakeMarket(cfg, orders={"ozon_almaly": [p]}, full={"DRY-001": p})
        worker = max_worker.MaxBotWorker(cfg, max_api=api, market=mkt)
        with connect() as db:
            res = worker.tick(db, force_markets=True)
            self.assertTrue(res["dry_run"])
            self.assertEqual(api.sent, [])
            st = max_worker.load_state(db)
            self.assertEqual(st["seen"], {})
            self.assertEqual(db.execute("SELECT count(*) AS n FROM crm.max_bot_deliveries").fetchone()["n"], 0)

    def test_cb_accept_creates_native_delivery_and_web_push_without_financials(self):
        p = _ozon_posting("0000000001-9001-1", offer="VHP600822", qty=1, price="5400")
        cb_blob = packing_pdf("ЦБ-9901")
        cfg = self._cfg(dry="0")
        api = FakeMaxApi(cfg, files={"https://files.max/cb9901.pdf": cb_blob})
        mkt = FakeMarket(cfg, orders={"ozon_almaly": [p]}, full={"0000000001-9001-1": p})
        worker = max_worker.MaxBotWorker(cfg, max_api=api, market=mkt)

        with connect() as db:
            # 1) Post new order to Max group
            worker.tick(db, force_markets=True)
            self.assertEqual(len(api.sent), 1)
            order_mid = api.sent[0]["mid"]
            self.assertIn("продажа озон", api.sent[0]["body"]["text"])

            # 2) Reply in group with synthetic ЦБ-9901 PDF
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {
                        "mid": "mid.cb.1",
                        "text": "",
                        "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://files.max/cb9901.pdf"}}],
                    },
                    "link": {"type": "reply", "message": {"mid": order_mid}},
                },
            }]
            worker.tick(db)

            # Group confirmation strictly without mentioning Rashad
            reply_txt = api.sent[-1]["body"]["text"]
            self.assertEqual(reply_txt, "✅ ЦБ-9901 принят, заказ 0000000001-9001-1.")
            self.assertNotIn("Рашад", reply_txt)

            # PDF in crm.company_pdfs020 with maxbot: version
            pdf_rec = db.execute("SELECT * FROM crm.company_pdfs020 WHERE number='0000000001-9001-1'").fetchone()
            self.assertIsNotNone(pdf_rec)
            self.assertTrue(pdf_rec["doc_at"].startswith("maxbot:"))

            # Native delivery + courier_state026 + Web Push notification queued!
            deliv = db.execute("SELECT * FROM crm.max_bot_deliveries WHERE number='0000000001-9001-1'").fetchone()
            self.assertIsNotNone(deliv)
            self.assertFalse(deliv["fbs"])
            self.assertEqual(deliv["driver"], "Рашад")

            cstate = db.execute("SELECT * FROM crm.courier_state026 WHERE board_key=%s", (deliv["board_key"],)).fetchone()
            self.assertIsNotNone(cstate)
            self.assertEqual(cstate["stage"], "assigned")

            notif = db.execute(
                "SELECT * FROM notifications WHERE staff_id=%s AND kind='courier.assigned' AND entity_id=%s",
                (self.courier_id, UUID(deliv["board_key"])),
            ).fetchone()
            self.assertIsNotNone(notif)
            queued = db.execute(
                "SELECT count(*) AS n FROM web_push_deliveries WHERE notification_id=%s",
                (notif["id"],),
            ).fetchone()["n"]
            self.assertEqual(queued, 1)

            # Courier projection MUST NOT contain store financial fields
            board = db.execute("SELECT data FROM crm.company_sources020 WHERE singleton").fetchone()["data"]
            proj = access019.project(board, "courier")
            self.assertEqual(len(proj["rows"]), 1)
            crow = proj["rows"][0]
            for forbidden in ("price", "payout", "commission", "net", "payment", "market"):
                self.assertNotIn(forbidden, crow)
            self.assertNotIn("5400", json.dumps(crow, ensure_ascii=False))

    def test_fbs_warehouse_excluded_from_courier_but_pdf_attached(self):
        p = _ozon_posting("FBS-9002-1", offer="VHP600822", qty=1, warehouse_id=max_format.FBS_WAREHOUSE)
        cb_blob = packing_pdf("ЦБ-9901")
        cfg = self._cfg(dry="0")
        api = FakeMaxApi(cfg, files={"https://files.max/cb_fbs.pdf": cb_blob})
        mkt = FakeMarket(cfg, orders={"ozon_almaly": [p]}, full={"FBS-9002-1": p})
        worker = max_worker.MaxBotWorker(cfg, max_api=api, market=mkt)

        with connect() as db:
            worker.tick(db, force_markets=True)
            order_mid = api.sent[0]["mid"]
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {
                        "mid": "mid.cb.fbs",
                        "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://files.max/cb_fbs.pdf"}}],
                    },
                    "link": {"type": "reply", "message": {"mid": order_mid}},
                },
            }]
            worker.tick(db)
            self.assertIn("FBS Ozon", api.sent[-1]["body"]["text"])
            # PDF attached!
            self.assertIsNotNone(db.execute("SELECT 1 FROM crm.company_pdfs020 WHERE number='FBS-9002-1'").fetchone())
            # NO courier trip & NO courier push!
            self.assertEqual(db.execute("SELECT count(*) AS n FROM crm.courier_state026").fetchone()["n"], 0)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM notifications WHERE kind LIKE 'courier.%%'").fetchone()["n"], 0)

    def test_modified_cb_updates_and_protects_delivered_order(self):
        p = _ozon_posting("MOD-9003-1", offer="VHP600822", qty=1)
        cb_blob1 = packing_pdf("ЦБ-9901")
        # Use cb-9902 (18 packs) with renamed file ЦБ-9901 to test modified CB diff & delivered protection
        cb_blob2 = packing_pdf("ЦБ-9902")
        cfg = self._cfg(dry="0")
        api = FakeMaxApi(cfg, files={"https://f/1.pdf": cb_blob1, "https://f/2.pdf": cb_blob2})
        mkt = FakeMarket(cfg, orders={"ozon_almaly": [p]}, full={"MOD-9003-1": p})
        worker = max_worker.MaxBotWorker(cfg, max_api=api, market=mkt)

        with connect() as db:
            worker.tick(db, force_markets=True)
            order_mid = api.sent[0]["mid"]
            # Accept initial CB-9901
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {"mid": "mid.mod.1", "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://f/1.pdf"}}]},
                    "link": {"type": "reply", "message": {"mid": order_mid}},
                },
            }]
            worker.tick(db)

            # Send modified CB-9901 (different items) -> updates CRM & sends courier.changed push
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {"mid": "mid.mod.2", "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://f/2.pdf"}}]},
                },
            }]
            worker.tick(db)
            self.assertIn("изменён", api.sent[-1]["body"]["text"])
            self.assertIn("было 1 уп → стало 18 уп (+17)", api.sent[-1]["body"]["text"])
            chg_notif = db.execute("SELECT message FROM notifications WHERE kind='courier.changed'").fetchone()
            self.assertIsNotNone(chg_notif)
            self.assertIn("Изменение ЦБ-9901", chg_notif["message"])

            # Mark courier_state026 as delivered -> resend original PDF (different from 18) -> must NOT modify!
            db.execute("UPDATE crm.courier_state026 SET stage='delivered'")
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {"mid": "mid.mod.3", "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://f/1.pdf"}}]},
                },
            }]
            worker.tick(db)
            self.assertIn("уже доставлен", api.sent[-1]["body"]["text"])
            self.assertIn("подтвердите", api.sent[-1]["body"]["text"])

    def test_cancel_and_return_events(self):
        p = _ozon_posting("CX-9004-1", offer="VHP600822", qty=1)
        cb_blob = packing_pdf("ЦБ-9901")
        cfg = self._cfg(dry="0")
        api = FakeMaxApi(cfg, files={"https://f/cx.pdf": cb_blob})
        mkt = FakeMarket(cfg, orders={"ozon_almaly": [p]}, full={"CX-9004-1": p})
        worker = max_worker.MaxBotWorker(cfg, max_api=api, market=mkt)

        with connect() as db:
            worker.tick(db, force_markets=True)
            order_mid = api.sent[0]["mid"]
            api.updates = [{
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 777, "is_bot": False},
                    "recipient": {"chat_id": -99901, "chat_type": "chat"},
                    "body": {"mid": "mid.cx.1", "attachments": [{"type": "file", "filename": "ЦБ-9901.pdf", "payload": {"url": "https://f/cx.pdf"}}]},
                    "link": {"type": "reply", "message": {"mid": order_mid}},
                },
            }]
            worker.tick(db)

            # Now order is cancelled on Ozon
            p_cx = dict(p, status="cancelled", cancellation={"cancel_reason": "Покупатель передумал"})
            mkt.orders = {"ozon_almaly": []}
            mkt.cancelled = {"ozon_almaly": [p_cx]}
            worker.tick(db, force_markets=True)

            self.assertIn("ЦБ-9901", api.sent[-1]["body"]["text"])
            self.assertIn("отменён", api.sent[-1]["body"]["text"])
            deliv = db.execute("SELECT status FROM crm.max_bot_deliveries WHERE number='CX-9004-1'").fetchone()
            self.assertEqual(deliv["status"], "Отменён")
            cx_notif = db.execute("SELECT 1 FROM notifications WHERE kind='courier.cancelled'").fetchone()
            self.assertIsNotNone(cx_notif)

            # Return event
            mkt.returns = {"ozon_almaly": [{"key": "rfbs:501", "posting": "CX-9004-1", "offer": "VHP600822", "qty": 1, "reason": "Брак", "created": int(datetime.now(UTC).timestamp() * 1000), "partial": False}]}
            worker.tick(db, force_markets=True)
            self.assertIn("Возврат по заказу CX-9004-1, ЦБ-9901", api.sent[-1]["body"]["text"])
            ev = db.execute("SELECT event FROM crm.max_bot_events WHERE number='CX-9004-1'").fetchone()
            self.assertEqual(ev["event"], "returned")


if __name__ == "__main__":
    unittest.main()
