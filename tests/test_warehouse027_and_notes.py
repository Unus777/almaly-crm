"""Tests for 027: strictly private personal notes, warehouse cancel/return, marketplace auto-Balashikha dispatch, and 1-step PDF dispatch."""

import hashlib
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api import sources020, warehouse027
from api.access import connect
from scripts.company import create_app
from scripts.company_read import identifier
from scripts.local import temporary_cluster
from scripts.logistics024 import reconcile

PDF_BYTES = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"


class Warehouse027AndNotesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = cls.enterClassContext(temporary_cluster())
        cls.cluster.migrate()
        dsn = make_conninfo(host=str(cls.cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ, CRM_DATABASE_URL=dsn, CRM_COURIER_026="1"))
        cls.tokens = {}
        cls.ids = {}
        cls.wh = {}
        with connect() as db:
            sources020.initialize(db)
            for row in db.execute("SELECT id, code FROM warehouses"):
                cls.wh[row["code"]] = row["id"]
            for code, name in (("balashikha", "Балашиха"), ("tver", "Тверь")):
                if code not in cls.wh:
                    cls.wh[code] = db.execute(
                        "INSERT INTO warehouses(code,name) VALUES(%s,%s) RETURNING id", (code, name)
                    ).fetchone()["id"]
            staff_specs = [
                ("director", "Махал", ["director"]),
                ("operations", "Опер", ["operations"]),
                ("yunus", "Юнус", ["coordinator"]),
                ("coordinator", "Камила", ["coordinator"]),
                ("sales", "Чингиз", ["sales"]),
                ("warehouse", "Склад Балашиха", ["warehouse"]),
                ("warehouse2", "Склад Тверь", ["warehouse"]),
                ("courier", "Рашад", ["courier"]),
                ("courier2", "Михаил", ["courier"]),
            ]
            for subj, name, roles in staff_specs:
                uid = db.execute(
                    "INSERT INTO staff(identity_subject,display_name) VALUES(%s,%s) RETURNING id",
                    (subj, name),
                ).fetchone()["id"]
                cls.ids[subj] = uid
                for r in roles:
                    db.execute("INSERT INTO staff_roles(staff_id,role) VALUES(%s,%s)", (uid, r))
                tok = f"tok-{subj}-{uuid4().hex}"
                cls.tokens[subj] = tok
                db.execute(
                    "INSERT INTO api_tokens(digest,staff_id,expires_at) VALUES(%s,%s,now()+interval '4 hours')",
                    (hashlib.sha256(tok.encode()).hexdigest(), uid),
                )
            db.execute("INSERT INTO warehouse_staff(warehouse_id, staff_id) VALUES(%s,%s)", (cls.wh["balashikha"], cls.ids["warehouse"]))
            db.execute("INSERT INTO warehouse_staff(warehouse_id, staff_id) VALUES(%s,%s)", (cls.wh["tver"], cls.ids["warehouse2"]))
            db.commit()
        cls.client = cls.enterClassContext(TestClient(create_app(unified=True), base_url="http://127.0.0.1"))

    def headers(self, user, extra=None):
        h = {"Authorization": f"Bearer {self.tokens[user]}"}
        if extra:
            h.update(extra)
        return h

    def test_private_notes_strictly_isolated_even_from_director(self):
        # Sales creates a private note
        r = self.client.post(
            "/api/notes",
            headers=self.headers("sales"),
            json={"title": "Личное", "body": "Позвонить клиенту в 15:00", "pinned": True},
        )
        self.assertEqual(r.status_code, 201, r.text)
        sales_note = r.json()
        self.assertEqual(sales_note["title"], "Личное")
        self.assertTrue(sales_note["pinned"])

        # Courier creates their own private note
        r2 = self.client.post(
            "/api/notes",
            headers=self.headers("courier"),
            json={"body": "Заехать на шиномонтаж"},
        )
        self.assertEqual(r2.status_code, 201, r2.text)
        courier_note = r2.json()

        # Director sees ZERO notes of sales or courier
        dir_notes = self.client.get("/api/notes", headers=self.headers("director")).json()
        self.assertEqual(dir_notes, [])

        # Director cannot patch or delete sales's note (404)
        self.assertEqual(
            self.client.patch(
                f"/api/notes/{sales_note['id']}",
                headers=self.headers("director"),
                json={"body": "hack"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(
                f"/api/notes/{sales_note['id']}",
                headers=self.headers("director"),
            ).status_code,
            404,
        )

        # Sales sees only their own note, can edit and delete it
        s_list = self.client.get("/api/notes", headers=self.headers("sales")).json()
        self.assertEqual([n["id"] for n in s_list], [sales_note["id"]])
        upd = self.client.patch(
            f"/api/notes/{sales_note['id']}",
            headers=self.headers("sales"),
            json={"body": "Обновлено", "pinned": False},
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["body"], "Обновлено")
        self.assertFalse(upd.json()["pinned"])
        self.assertEqual(
            self.client.delete(f"/api/notes/{sales_note['id']}", headers=self.headers("sales")).status_code,
            204,
        )
        # Courier's note still untouched
        c_list = self.client.get("/api/notes", headers=self.headers("courier")).json()
        self.assertEqual([n["id"] for n in c_list], [courier_note["id"]])

    def test_warehouse_direct_pack_return_and_cancel_states(self):
        order = self.client.post(
            "/api/orders",
            headers=self.headers("coordinator"),
            json={
                "channel": "Дилер",
                "coordinator_id": str(self.ids["coordinator"]),
                "items": [{"sku": "AK-1", "name": "Плитка", "unit": "уп.", "quantity": 6, "unit_price": 1000}],
            },
        ).json()
        meta = {
            "order_id": order["id"],
            "warehouse_id": str(self.wh["balashikha"]),
            "ship_on": "2026-12-26",
            "number_1c": "ЦБ-2701",
            "instructions": "Проверить тон 01",
        }
        res = self.client.post(
            "/api/company/warehouse/dispatch-pdf",
            headers=self.headers("coordinator", {
                "Content-Type": "application/pdf",
                "X-CRM-Warehouse": quote(json.dumps(meta)),
            }),
            content=PDF_BYTES,
        )
        self.assertEqual(res.status_code, 201, res.text)
        job = res.json()
        self.assertEqual(job["state"], "new")

        # Verify PDF was stored in work_files on that document_version
        files = self.client.get(
            f"/api/documents/{job['document_version_id']}/files",
            headers=self.headers("warehouse"),
        )
        self.assertEqual(files.status_code, 200)
        self.assertEqual(len(files.json()), 1)

        # Direct flow: new -> accepted -> packed -> shipped -> returned
        for st in ("accepted", "packed", "shipped", "returned"):
            p = self.client.patch(
                f"/api/warehouse-jobs/{job['id']}",
                headers=self.headers("warehouse"),
                json={"state": st, "comment": f"step {st}"},
            )
            self.assertEqual(p.status_code, 200, p.text)
            self.assertEqual(p.json()["state"], st)

        # Cannot transition out of returned
        bad = self.client.patch(
            f"/api/warehouse-jobs/{job['id']}",
            headers=self.headers("warehouse"),
            json={"state": "shipped"},
        )
        self.assertEqual(bad.status_code, 409)

        # Second job can be cancelled before shipment
        meta2 = {**meta, "number_1c": "ЦБ-2702"}
        job2 = self.client.post(
            "/api/company/warehouse/dispatch-pdf",
            headers=self.headers("director", {
                "Content-Type": "application/pdf",
                "X-CRM-Warehouse": quote(json.dumps(meta2)),
            }),
            content=PDF_BYTES,
        ).json()
        cancel = self.client.patch(
            f"/api/warehouse-jobs/{job2['id']}",
            headers=self.headers("warehouse"),
            json={"state": "cancelled", "comment": "Клиент отказался"},
        )
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.json()["state"], "cancelled")

        # Sales cannot dispatch warehouse PDF
        forbid = self.client.post(
            "/api/company/warehouse/dispatch-pdf",
            headers=self.headers("sales", {
                "Content-Type": "application/pdf",
                "X-CRM-Warehouse": quote(json.dumps(meta2)),
            }),
            content=PDF_BYTES,
        )
        self.assertEqual(forbid.status_code, 403)

    def test_marketplace_auto_dispatches_to_balashikha_and_notifies_assigned_courier_only(self):
        oz_num = "91840001-0001"
        oz_key = identifier("Ozon", oz_num)
        fbs_num = "91840002-0001"
        fbs_key = identifier("Ozon", fbs_num)
        nocb_num = "91840003-0001"
        nocb_key = identifier("Ozon", nocb_num)

        board = {
            "sheetsAt": "2026-12-26 14:30:00 UTC",
            "ozonAt": "2026-12-26 14:30:00 UTC",
            "marketAt": "2026-12-26 14:30:00 UTC",
            "rows": [
                {
                    "id": oz_key, "channel": "Ozon", "number": oz_num, "cb": "УУЦБ-2799",
                    "active": True, "fbs": False, "delivery": True, "driver": "Рашад",
                    "day": "2026-12-26", "status": "Новый", "market": "awaiting_deliver",
                    "items": [{"offer": "VHJ600", "name": "Керамогранит 60x60", "qty": 5}],
                },
                {
                    "id": fbs_key, "channel": "Ozon", "number": fbs_num, "cb": "УУЦБ-2798",
                    "active": True, "fbs": True, "delivery": False, "driver": "",
                    "day": "2026-12-26", "status": "Новый", "market": "awaiting_deliver",
                    "items": [{"offer": "FBS-1", "name": "FBS плитка", "qty": 2}],
                },
                {
                    "id": nocb_key, "channel": "Ozon", "number": nocb_num, "cb": "",
                    "active": True, "fbs": False, "delivery": False, "driver": "",
                    "day": "2026-12-26", "status": "Новый", "market": "awaiting_deliver",
                    "items": [{"offer": "NOCB-1", "name": "Без ЦБ", "qty": 1}],
                },
            ],
        }
        with connect() as db:
            # Prime boot so notifications fire as live updates
            db.execute("INSERT INTO crm.warehouse_boot027 DEFAULT VALUES ON CONFLICT DO NOTHING")
            reconcile(db, board)
            # Store PDF in max_bot_pdfs for oz_num
            db.execute(
                """INSERT INTO crm.max_bot_pdfs(channel,number,cb,name,doc_at,sha256,data)
                   VALUES('Ozon',%s,'УУЦБ-2799','cb.pdf','maxbot:2026-12-26T14:30:00Z',%s,%s)""",
                (oz_num, hashlib.sha256(PDF_BYTES).hexdigest(), PDF_BYTES),
            )
            warehouse027.sync_marketplace_warehouse(db, board, initial=False)
            # Second sync must be idempotent (no duplicate job, no duplicate notifications)
            warehouse027.sync_marketplace_warehouse(db, board, initial=False)

            tracked = db.execute("SELECT * FROM crm.marketplace_warehouse027").fetchall()
            self.assertEqual(len(tracked), 1)
            self.assertEqual(tracked[0]["board_key"], oz_key)

            # Verify job is on Balashikha and has PDF attached
            job = db.execute("SELECT * FROM warehouse_jobs WHERE id=%s", (tracked[0]["job_id"],)).fetchone()
            self.assertEqual(job["warehouse_id"], self.wh["balashikha"])
            self.assertEqual(job["state"], "new")
            pdf_cnt = db.execute(
                "SELECT count(*) AS n FROM work_files WHERE document_id=%s",
                (job["document_version_id"],),
            ).fetchone()["n"]
            self.assertEqual(pdf_cnt, 1)

            # Verify Balashikha warehouse got 1 warehouse.created notification; Tver got 0
            wh_notices = db.execute(
                "SELECT staff_id, kind FROM notifications WHERE kind='warehouse.created' AND entity_id=%s",
                (job["id"],),
            ).fetchall()
            self.assertEqual([n["staff_id"] for n in wh_notices], [self.ids["warehouse"]])

            # Verify ONLY assigned courier (Рашад = courier) got 1 awaiting_packing notice; Михаил got 0
            c_notices = db.execute(
                "SELECT staff_id, kind, message FROM notifications WHERE kind='courier.awaiting_packing'"
            ).fetchall()
            self.assertEqual(len(c_notices), 1)
            self.assertEqual(c_notices[0]["staff_id"], self.ids["courier"])
            self.assertIn("ожидает сборки", c_notices[0]["message"])

            # Marketplace cancellation auto-cancels the Balashikha job
            board["rows"][0]["market"] = "cancelled"
            warehouse027.sync_marketplace_warehouse(db, board, initial=False)
            job_after = db.execute("SELECT state FROM warehouse_jobs WHERE id=%s", (job["id"],)).fetchone()
            self.assertEqual(job_after["state"], "cancelled")
            db.commit()


if __name__ == "__main__":
    unittest.main()
