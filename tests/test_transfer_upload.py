"""Tests for inter-warehouse transfer packing-list file upload & auto-parsing."""

import base64
import hashlib
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api import sources020
from api.access import connect
from scripts.company import create_app
from scripts.local import temporary_cluster
from tests.packing_samples import packing_pdf
MINI_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class TransferUploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = cls.enterClassContext(temporary_cluster())
        cls.cluster.migrate()
        dsn = make_conninfo(host=str(cls.cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(
            patch.dict(os.environ, CRM_DATABASE_URL=dsn, CRM_DISABLE_GEOCODE="1")
        )

        cls.ids = {}
        cls.tokens = {}
        cls.wh = {}
        with connect() as db:
            sources020.initialize(db)
            for row in db.execute("SELECT id, code FROM warehouses"):
                cls.wh[row["code"]] = row["id"]
            for code, name in (("balashikha", "Балашиха"), ("tver", "Тверь")):
                if code not in cls.wh:
                    cls.wh[code] = db.execute(
                        "INSERT INTO warehouses(code,name) VALUES(%s,%s) RETURNING id",
                        (code, name),
                    ).fetchone()["id"]
            staff_specs = [
                ("office_t", "Марьям", ["coordinator", "director"]),
                ("sales_t", "Чингиз", ["sales"]),
                ("wh_bal_t", "Нурид", ["warehouse"]),
                ("wh_tver_t", "Нусрат", ["warehouse"]),
                ("courier_t", "Рашад", ["courier"]),
            ]
            for subj, name, roles in staff_specs:
                uid = db.execute(
                    "INSERT INTO staff(identity_subject,display_name) VALUES(%s,%s) RETURNING id",
                    (subj, name),
                ).fetchone()["id"]
                cls.ids[subj] = uid
                for r in roles:
                    db.execute("INSERT INTO staff_roles(staff_id,role) VALUES(%s,%s)", (uid, r))
                tok = f"tok-{subj}-transfer-upload"
                dig = hashlib.sha256(tok.encode()).hexdigest()
                db.execute(
                    "INSERT INTO api_tokens(staff_id,digest,expires_at) VALUES(%s,%s,now()+interval '1 day')",
                    (uid, dig),
                )
                cls.tokens[subj] = tok
            db.execute(
                "INSERT INTO warehouse_staff(warehouse_id,staff_id) VALUES(%s,%s)",
                (cls.wh["balashikha"], cls.ids["wh_bal_t"]),
            )
            db.execute(
                "INSERT INTO warehouse_staff(warehouse_id,staff_id) VALUES(%s,%s)",
                (cls.wh["tver"], cls.ids["wh_tver_t"]),
            )
        cls.client = cls.enterClassContext(
            TestClient(create_app(unified=True), base_url="http://127.0.0.1")
        )

    def _hdr(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def test_upload_two_files_autoparse_and_download(self):
        pdf_bytes = packing_pdf("ЦБ-9902")
        r = self.client.post(
            "/api/company/transfers/upload",
            headers=self._hdr("office_t"),
            data={
                "from_warehouse": str(self.wh["balashikha"]),
                "to_warehouse": str(self.wh["tver"]),
                "comment": "Срочное перемещение в Тверь",
            },
            files=[
                ("files", ("Упаковочный лист ЦБ-9902.pdf", pdf_bytes, "application/pdf")),
                ("files", ("фото-паллеты.png", MINI_PNG, "image/png")),
            ],
        )
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        transfer = body["transfer"]
        meta = body["meta"]
        tid = transfer["id"]

        self.assertEqual(transfer["origin_code"], "balashikha")
        self.assertEqual(transfer["destination_code"], "tver")
        self.assertEqual(transfer["state"], "planned")
        self.assertTrue(len(transfer["items"]) >= 1)

        parsed = meta["parsed"]
        self.assertIn("9902", meta["cb_number"])
        self.assertGreater(parsed["total_packs"], 0)
        self.assertGreater(parsed["total_weight_kg"], 0)
        self.assertEqual(len(meta["files"]), 2)
        self.assertEqual(meta["comment"], "Срочное перемещение в Тверь")

        for who in ("office_t", "wh_bal_t", "wh_tver_t"):
            m_resp = self.client.get("/api/company/transfers/upload-meta", headers=self._hdr(who))
            self.assertEqual(m_resp.status_code, 200, m_resp.text)
            self.assertIn(tid, m_resp.json()["items"])

        pdf_file = next(f for f in meta["files"] if f["mime"] == "application/pdf")
        png_file = next(f for f in meta["files"] if f["mime"] == "image/png")

        f_inline = self.client.get(pdf_file["url"], headers=self._hdr("wh_bal_t"))
        self.assertEqual(f_inline.status_code, 200)
        self.assertEqual(f_inline.content, pdf_bytes)
        self.assertIn("inline", f_inline.headers.get("content-disposition", ""))

        f_dl = self.client.get(png_file["download_url"], headers=self._hdr("wh_tver_t"))
        self.assertEqual(f_dl.status_code, 200)
        self.assertEqual(f_dl.content, MINI_PNG)
        self.assertIn("attachment", f_dl.headers.get("content-disposition", ""))

        att = self.client.post(
            f"/api/company/transfers/{tid}/files",
            headers=self._hdr("wh_bal_t"),
            files=[("files", ("доп-фото.png", MINI_PNG, "image/png"))],
        )
        self.assertEqual(att.status_code, 201, att.text)
        self.assertEqual(len(att.json()["meta"]["files"]), 3)

        s_resp = self.client.post(f"/api/transfers/{tid}/send", headers=self._hdr("wh_bal_t"))
        self.assertEqual(s_resp.status_code, 200, s_resp.text)
        r_resp = self.client.post(f"/api/transfers/{tid}/receive", headers=self._hdr("wh_tver_t"))
        self.assertEqual(r_resp.status_code, 200, r_resp.text)
        self.assertEqual(r_resp.json()["state"], "received")

    def test_same_warehouse_rejected(self):
        r = self.client.post(
            "/api/company/transfers/upload",
            headers=self._hdr("office_t"),
            data={
                "from_warehouse": str(self.wh["balashikha"]),
                "to_warehouse": str(self.wh["balashikha"]),
            },
            files=[("files", ("photo.png", MINI_PNG, "image/png"))],
        )
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json().get("detail"), "same_warehouse")

    def test_role_permissions(self):
        for who in ("wh_bal_t", "sales_t", "courier_t"):
            r = self.client.post(
                "/api/company/transfers/upload",
                headers=self._hdr(who),
                data={"from_warehouse": "balashikha", "to_warehouse": "tver"},
                files=[("files", ("photo.png", MINI_PNG, "image/png"))],
            )
            self.assertEqual(r.status_code, 403, f"{who} should get 403")

        for who in ("sales_t", "courier_t"):
            r = self.client.get("/api/company/transfers/upload-meta", headers=self._hdr(who))
            self.assertEqual(r.status_code, 403, f"{who} should get 403 on meta")


if __name__ == "__main__":
    unittest.main()
