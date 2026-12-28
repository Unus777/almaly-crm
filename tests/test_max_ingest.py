"""Direct MaxBot intake: token auth, PDF base64, repeats, replacement and events."""

import base64
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api.access import connect
from api.sources020 import initialize
from scripts import company, company020
from scripts.local import temporary_cluster

TOKEN = "test-max-bot-token-" + "x" * 32
PDF = b"%PDF-1.4\n% maxbot test\n%%EOF\n"
PDF2 = b"%PDF-1.4\n% corrected\n%%EOF\n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def b64(data):
    return base64.b64encode(data).decode()


def board():
    return {
        "rows": [
            {"id": "oz1", "number": "12345-0001-1", "channel": "Ozon", "delivery": True,
             "status": "Согласован", "active": True, "doc": None},
            {"id": "ym1", "number": "YM-10", "channel": "Яндекс Маркет", "delivery": True,
             "status": "Новый", "market": "processing", "active": True, "doc": None},
            {"id": "old", "number": "777-0001-1", "channel": "Ozon", "delivery": True,
             "status": "Согласован", "active": True,
             "doc": {"name": "old.pdf", "at": "2026-12-01"}},
        ],
        "sheetsAt": "2026-12-26T00:00:00+00:00",
    }


class MaxIngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "CRM_", "VAPID", "MAX_BOT"))}
        env["CRM_DATABASE_URL"] = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        with connect() as db:
            initialize(db)
        cls.http = cls.enterClassContext(
            TestClient(company.create_app(unified=True), base_url="http://localhost")
        )

    def setUp(self):
        with connect() as db:
            db.execute("DELETE FROM company_pdfs020")
            db.execute("DELETE FROM max_bot_pdfs")
            db.execute("DELETE FROM max_bot_events")
            db.execute(
                """INSERT INTO company_sources020(data) VALUES(%s)
                   ON CONFLICT(singleton) DO UPDATE SET data=excluded.data""",
                (Jsonb(board()),),
            )
            db.execute(
                """INSERT INTO company_pdfs020(id,number,name,doc_at,data)
                   VALUES('old','777-0001-1','old.pdf','2026-12-01',%s)""",
                (PDF2 + b"old",),
            )
        self.tokens = patch.dict(os.environ, {"MAX_BOT_INGEST_TOKEN": TOKEN})
        self.tokens.start()
        self.addCleanup(self.tokens.stop)

    def post(self, path, body, headers=AUTH):
        return self.http.post("/api/integrations/max/" + path, json=body, headers=headers)

    def row(self, key):
        with connect() as db:
            rows = db.execute("SELECT data FROM company_sources020 WHERE singleton").fetchone()["data"]["rows"]
        return next(r for r in rows if r["id"] == key)

    def pdf_bytes(self, key):
        row = self.row(key)
        with connect() as db:
            rec = db.execute(
                "SELECT data FROM company_pdfs020 WHERE id=%s AND name=%s AND doc_at=%s",
                (key, row["doc"]["name"], row["doc"]["at"]),
            ).fetchone()
        return bytes(rec["data"]) if rec else None

    def test_auth(self):
        body = {"order_number": "12345-0001-1", "pdf_base64": b64(PDF)}
        self.assertEqual(self.post("documents", body, {}).status_code, 401)
        self.assertEqual(self.post("documents", body, {"Authorization": "Bearer wrong"}).status_code, 401)
        self.assertEqual(self.post("events", {"order_number": "YM-10", "event": "cancelled"}, {}).status_code, 401)
        self.assertEqual(self.http.get("/api/integrations/max/status").status_code, 401)
        with patch.dict(os.environ, {"MAX_BOT_INGEST_TOKEN": ""}):
            self.assertEqual(self.post("documents", body).status_code, 503)
            self.assertEqual(self.post("events", {"order_number": "YM-10", "event": "cancelled"}).status_code, 503)
        self.assertEqual(self.http.get("/api/integrations/max/status", headers=AUTH).status_code, 200)

    def test_upload_repeat_and_replace(self):
        body = {"order_number": "12345-0001-1", "channel": "ozon", "cb_number": "ЦБ-123",
                "pdf_base64": b64(PDF), "parsed": {"cb": "ЦБ-123"}}
        res = self.post("documents", body, {**AUTH, "Origin": "https://script.google.com"})
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual((data["outcome"], data["attached"], data["board_id"]), ("stored", True, "oz1"))
        self.assertEqual(self.pdf_bytes("oz1"), PDF)
        again = self.post("documents", body).json()
        self.assertEqual((again["outcome"], again["attached"]), ("unchanged", True))
        conflict = self.post("documents", {**body, "pdf_base64": b64(PDF2)})
        self.assertEqual((conflict.status_code, conflict.json()["detail"]), (409, "pdf_conflict"))
        self.assertEqual(self.pdf_bytes("oz1"), PDF)
        fixed = self.post("documents", {**body, "pdf_base64": b64(PDF2), "replace": True})
        self.assertEqual(fixed.status_code, 200, fixed.text)
        self.assertEqual(fixed.json()["outcome"], "replaced")
        self.assertEqual(self.pdf_bytes("oz1"), PDF2)

    def test_existing_document_needs_replace(self):
        body = {"order_number": "777-0001-1", "pdf_base64": b64(PDF)}
        self.assertEqual(self.post("documents", body).status_code, 409)
        self.assertEqual(self.row("old")["doc"]["name"], "old.pdf")
        res = self.post("documents", {**body, "replace": True})
        self.assertEqual(res.json()["outcome"], "replaced")
        self.assertEqual(self.pdf_bytes("old"), PDF)

    def test_invalid_pdf(self):
        for bad in (b64(b"not a pdf"), "@@@@####", b64(b"%PDF")):
            res = self.post("documents", {"order_number": "12345-0001-1", "pdf_base64": bad})
            self.assertEqual((res.status_code, res.json()["detail"]), (422, "invalid_pdf"))
        big = b"%PDF-" + b"0" * (8 * 1024 * 1024)
        self.assertEqual(self.post("documents", {"order_number": "12345-0001-1", "pdf_base64": b64(big)}).status_code, 422)
        self.assertEqual(self.post("documents", {"order_number": "12345-0001-1"}).status_code, 422)
        self.assertEqual(self.post("documents", {"order_number": "1", "pdf_base64": b64(PDF), "channel": "avito"}).status_code, 422)
        res = self.http.post("/api/integrations/max/documents", content=b"{}", headers={**AUTH, "Content-Type": "text/plain"})
        self.assertEqual(res.status_code, 415)

    def test_pending_then_sync_overlay(self):
        res = self.post("documents", {"order_number": "YM-99", "pdf_base64": b64(PDF)})
        self.assertEqual(res.json()["outcome"], "pending")
        self.post("documents", {"order_number": "YM-10", "pdf_base64": b64(PDF)})
        self.post("events", {"order_number": "YM-10", "event": "cancelled"})
        fresh = board()
        fresh["rows"].append({"id": "ym99", "number": "YM-99", "channel": "Яндекс Маркет",
                              "delivery": True, "status": "Новый", "active": True, "doc": None})
        with connect() as db:
            from api import max_ingest

            max_ingest.apply(db, fresh)
        rows = {r["id"]: r for r in fresh["rows"]}
        self.assertTrue(rows["ym99"]["doc"]["name"].startswith("maxbot-"))
        self.assertTrue(rows["ym1"]["doc"])
        self.assertEqual((rows["ym1"]["status"], rows["ym1"]["active"]), ("Отменён", False))
        self.assertIsNone(rows["oz1"]["doc"])

    def test_after_delivery_returns_preserve_handover_and_never_downgrade(self):
        data = board()
        data["rows"][1].update(active=False, status="Доставлен", market="delivered")
        with connect() as db:
            db.execute("UPDATE company_sources020 SET data=%s", (Jsonb(data),))
        for event, market in (("partially_returned", "partially_returned"), ("returned","returned"),
                              ("cancelled","returned"), ("partially_returned","returned")):
            res = self.post("events", {"order_number":"YM-10","event":event})
            self.assertEqual(res.status_code, 200)
            row = self.row("ym1")
            self.assertEqual((row["status"],row["market"],row["active"]), ("Доставлен", market, False))
            with connect() as db:
                self.assertEqual(db.execute("SELECT event FROM max_bot_events").fetchone()["event"],market)

    def test_events(self):
        res = self.post("events", {"order_number": "YM-10", "event": "returned", "reason": "возврат"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual((res.json()["outcome"], res.json()["applied"]), ("recorded", True))
        self.assertEqual(self.row("ym1")["market"], "returned")
        self.assertFalse(self.row("ym1")["active"])
        again = self.post("events", {"order_number": "YM-10", "event": "returned"}).json()
        self.assertEqual((again["outcome"], again["applied"]), ("unchanged", False))
        pending = self.post("events", {"order_number": "55555-0001-1", "channel": "Ozon", "event": "cancelled"})
        self.assertEqual(pending.json()["outcome"], "pending")
        self.assertEqual(self.post("events", {"order_number": "YM-10", "event": "lost"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
