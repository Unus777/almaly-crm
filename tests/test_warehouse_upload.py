"""Tests for fast file-upload warehouse assembly orders and post-packing courier handoff."""

import base64
import hashlib
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api import sources020
from api import warehouse_upload as wu
from api.access import connect
from scripts.company import create_app
from scripts.local import temporary_cluster
from tests.packing_samples import packing_pdf
MINI_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class WarehouseUploadOrdersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = cls.enterClassContext(temporary_cluster())
        cls.cluster.migrate()
        dsn = make_conninfo(host=str(cls.cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(
            patch.dict(os.environ, CRM_DATABASE_URL=dsn, CRM_DISABLE_GEOCODE="1")
        )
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
                        "INSERT INTO warehouses(code,name) VALUES(%s,%s) RETURNING id",
                        (code, name),
                    ).fetchone()["id"]
            staff_specs = [
                ("director", "Махал", ["director"]),
                ("azer", "Азер", ["director"]),
                ("yunus", "Юнус", ["coordinator", "director"]),
                ("coordinator", "Камила", ["coordinator", "director"]),
                ("office", "Марьям", ["coordinator", "director"]),
                ("operations", "Опер", ["operations"]),
                ("sales", "Чингиз", ["sales"]),
                ("warehouse", "Нурид", ["warehouse"]),
                ("warehouse2", "Нусрат", ["warehouse"]),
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
                tok = f"tok-{subj}-upload"
                dig = hashlib.sha256(tok.encode()).hexdigest()
                db.execute(
                    "INSERT INTO api_tokens(staff_id,digest,expires_at) VALUES(%s,%s,now()+interval '1 day')",
                    (uid, dig),
                )
                cls.tokens[subj] = tok
            db.execute(
                "INSERT INTO warehouse_staff(warehouse_id,staff_id) VALUES(%s,%s)",
                (cls.wh["balashikha"], cls.ids["warehouse"]),
            )
            db.execute(
                "INSERT INTO warehouse_staff(warehouse_id,staff_id) VALUES(%s,%s)",
                (cls.wh["tver"], cls.ids["warehouse2"]),
            )
        cls.client = cls.enterClassContext(TestClient(create_app(unified=True), base_url="http://127.0.0.1"))

    def _hdr(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def test_pair_quantities_and_repeat_submit(self):
        path = "/api/company/warehouse/upload-orders"
        receipt = b"%PDF-1.4\n%receipt-9903\n%%EOF"
        packing = packing_pdf("ЦБ-9903")
        text = ("Накладная № ЦБ-9903\n1 VHF600085C 60х60м2 18,000 м2\n"
                "2 VHP600801 60х60 м2 1 сорт 3,600 м2\nИТОГО: 21,600")
        original = wu._extract_pdf_text
        files = [("files", ("1.pdf", receipt, "application/pdf")),
                 ("files", ("2.pdf", packing, "application/pdf")),
                 ("files", ("копия.pdf", packing, "application/pdf"))]
        with patch.object(wu, "_extract_pdf_text", side_effect=lambda b: text if b == receipt else original(b)):
            created = self.client.post(path, headers=self._hdr("office"), files=files)
            self.assertEqual(created.status_code, 201, created.text)
            body = created.json()
            jid = body["job"]["id"]
            self.assertEqual(len(body["meta"]["files"]), 2)
            self.assertFalse(body["meta"]["packs_review"])
            p = body["parsed"]
            self.assertEqual((p["total_packs"], p["total_m2"], p["total_weight_kg"]), (12, 21.6, 432))
            self.assertEqual([(i["packs"], i["m2"]) for i in p["items"]], [(10, 18), (2, 3.6)])
            with patch.object(wu.push, "notify") as notify:
                again = self.client.post(path, headers=self._hdr("yunus"), files=files[::-1])
                self.assertEqual(again.status_code, 409, again.text)
                self.assertEqual(again.json()["detail"], "warehouse_upload_exists")
                added = self.client.post(f"{path}/{jid}/update", headers=self._hdr("office"), files=files)
                self.assertFalse(added.json()["changed"])
                notify.assert_not_called()
        with connect() as db:
            row = db.execute("""SELECT count(*) n, sum(planned) q FROM warehouse_job_items
                                 WHERE job_id=%s""", (jid,)).fetchone()
            self.assertEqual((row["n"], row["q"]), (2, 12))

    def test_invoice_then_sheet_conflict_and_replacement(self):
        path = "/api/company/warehouse/upload-orders"
        sheet = packing_pdf("ЦБ-9906")
        with patch.object(wu, "_extract_pdf_text", return_value="Накладная № ЦБ-9906\nVHP600813 60×60 9 м²"):
            r = self.client.post(path, headers=self._hdr("office"), files={"files": ("1.pdf", b"%PDF-1.4\n%9906\n%%EOF")})
        jid = r.json()["job"]["id"]
        invoice_id = r.json()["meta"]["files"][0]["id"]
        def update(data=None, file=sheet):
            return self.client.post(f"{path}/{jid}/update", headers=self._hdr("office"), data=data,
                                    files={"files": ("2.pdf", file, "application/pdf")})
        r = update()
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()["meta"]
        self.assertIn("площад", p["packs_review"].lower())
        self.assertEqual((len(p["parsed"]["items"]), p["parsed"]["total_m2"]), (1, 5.4))
        def transition(state):
            return self.client.patch(f"/api/warehouse-jobs/{jid}", headers=self._hdr("warehouse"), json={"state": state})
        self.assertEqual(transition("accepted").status_code, 200)
        self.assertEqual(transition("packed").status_code, 409)
        wrong = update(file=packing_pdf("ЦБ-9902"))
        self.assertEqual(wrong.status_code, 422)
        self.assertEqual(wrong.json()["detail"], "warehouse_documents_mismatch")
        r = self.client.patch(f"{path}/{jid}", headers=self._hdr("office"), json={"remove_file_ids":[invoice_id]})
        self.assertFalse(r.json()["meta"]["packs_review"])
        self.assertEqual(len(r.json()["meta"]["files"]), 1)
        self.assertEqual(transition("packed").status_code, 200)
        with connect() as db:
            doc = db.execute("""SELECT d.sha256, d.version FROM document_versions d JOIN warehouse_jobs j
                                ON d.id=j.document_version_id WHERE j.id=%s""", (jid,)).fetchone()
            self.assertEqual((doc["sha256"], doc["version"]), (hashlib.sha256(sheet).hexdigest(), 2))

    def test_copies_in_different_order_and_same_sku_in_two_lots(self):
        def pdf(text, sha):
            with patch.object(wu.packing022, "parse", return_value={}), patch.object(wu, "_extract_pdf_text", return_value=text):
                return {"parsed":wu.parse_uploaded_file("x.pdf", "application/pdf", b""), "sha256":sha}
        receipt = pdf("Накладная № УУЦБ-2010\nVHF600501 60х60м2 7,200 м2 144 кг", "a")
        sheet = pdf("Упаковочный лист № УУЦБ-2010\nVHF600501 60х60 1 уп. 1,800 м² 36 кг\n"
                    "VHF600501 60х60 3 уп. 5,400 м² 108 кг", "b")
        self.assertEqual(receipt["parsed"]["total_weight_kg"], 144)
        for pair in [[receipt,sheet], [sheet,receipt], [sheet,dict(sheet,sha256="c"),receipt]]:
            p = wu.merge_parsed_files(pair)
            self.assertEqual((len(p["items"]),p["total_packs"],p["total_m2"],p["total_weight_kg"]), (2,4,7.2,144))
            self.assertFalse(wu._packs_review(p))
        for text in ["VHF600501 60x60 5 уп. 7,200 м² 144 кг", "VHF600501 7,200 м² 180 кг", "VHP600999 7,200 м²",
                     "VHF600501 60x60 4 уп. 600 кг", "VHF600501 60x60 4 уп. 9,200 м2\nИТОГО: 9,200"]:
            conflict = pdf("Накладная № УУЦБ-2010\n"+text, "d")
            p = wu.merge_parsed_files([sheet,conflict])
            self.assertTrue(wu._packs_review(p))
            self.assertEqual(p["total_packs"],4)

    def test_repeat_without_number_and_concurrent_pair(self):
        from concurrent.futures import ThreadPoolExecutor
        path = "/api/company/warehouse/upload-orders"
        def create(files):
            return self.client.post(path, headers=self._hdr("office"), files=files)
        receipt = ("files", ("1.pdf", b"%PDF-1.4\n%without-number\n%%EOF", "application/pdf"))
        sheet = ("files", ("2.pdf", packing_pdf("УУЦБ-9904"), "application/pdf"))
        r = create([receipt])
        self.assertEqual(r.status_code,201)
        self.assertEqual(create([receipt,sheet]).status_code,409)
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(create, [[sheet],[sheet]]))
        self.assertEqual(sorted(r.status_code for r in responses),[201,409])
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM warehouse_upload_meta WHERE cb_number='УУЦБ-9904'").fetchone()["n"],1)

    def test_size_is_not_quantity_or_area(self):
        from api.warehouse_upload import _extract_fallback_items
        for size in ("60×60", "60 х 60", "60*60", "60x120"):
            with self.subTest(size=size):
                _, packs, area, _ = _extract_fallback_items(f"VHF600099 Плитка {size} м²")
                self.assertEqual((packs, area), (0, 0))
                _, packs, area, _ = _extract_fallback_items(f"VHF600099 Плитка {size} 4 уп. 5,76 м²")
                self.assertEqual((packs, area), (4, 5.76))

    def test_review_large_existing_document(self):
        from fastapi import HTTPException

        from api.warehouse_upload import _parse_items_field
        payload = '[' + ','.join(['{"sku":"VHF600501","packs":1}'] * 81) + ']'
        self.assertEqual(len(_parse_items_field(payload, existing_count=81)), 81)
        with self.assertRaises(HTTPException):
            _parse_items_field(payload, existing_count=80)

    def test_receipt_and_packing_list_for_the_same_area(self):
        path = "/api/company/warehouse/upload-orders"
        with patch("api.warehouse_upload.packing022.parse", return_value={}), patch(
            "api.warehouse_upload._extract_pdf_text",
            side_effect=["1 VHF600501 60x60 м2 1 сорт 7,200 м2\nИТОГО: 7,200",
                         ("Упаковочный лист № УУЦБ-9907\n"
                         "1 VHF600501 60х60 VHF600501 60x60 Бетон Лайт 60х60 м2 1 сорт 7,200 4,000 144,000\n"
                         "ИТОГО: 7,200 4,000 144,000\nВсего позиций 1, паллет 0, упаковок 4, штук 0, вес 144 кг")],
        ):
            res = self.client.post(path, headers=self._hdr("office"), files=[
                ("files", ("1.pdf", b"%PDF-1.4\n%receipt\n%%EOF", "application/pdf")),
                ("files", ("2.pdf", b"%PDF-1.4\n%packing\n%%EOF", "application/pdf")),
            ])
        self.assertEqual(res.status_code, 201, res.text)
        meta = res.json()["meta"]
        self.assertEqual(len(meta["files"]), 2)
        parsed = meta["parsed"]
        self.assertEqual((parsed["total_m2"], parsed["total_packs"], parsed["total_weight_kg"]), (7.2, 4, 144))
        self.assertEqual(len(parsed["items"]), 1)
        self.assertFalse(meta["packs_review"])
        self.assertEqual(parsed["items"][0]["packs"], 4)

    def test_conflicting_files_need_review_and_correction_before_issue(self):
        path = "/api/company/warehouse/upload-orders"
        with patch("api.warehouse_upload.packing022.parse", return_value={}), patch(
            "api.warehouse_upload._extract_pdf_text",
            side_effect=["VHF600099 Плитка 60×60 м²", "VHF600099 Плитка 60×60 4 уп."],
        ):
            res = self.client.post(path, headers=self._hdr("office"), files=[
                ("files", ("1.pdf", b"%PDF-1.4\n%one\n%%EOF", "application/pdf")),
                ("files", ("2.pdf", b"%PDF-1.4\n%two\n%%EOF", "application/pdf")),
            ])
        self.assertEqual(res.status_code, 201, res.text)
        job = res.json()["job"]
        meta = res.json()["meta"]
        self.assertEqual(meta["parsed"]["total_m2"], 5.76)
        self.assertEqual(meta["parsed"]["total_packs"], 4)
        self.assertEqual(meta["parsed"]["total_weight_kg"], 144)
        self.assertTrue(meta["packs_review"])
        jid = job["id"]
        with connect() as db:
            row = db.execute("SELECT sum(planned) AS qty FROM warehouse_job_items WHERE job_id=%s", (jid,)).fetchone()
            self.assertEqual(row["qty"], 4)
        def transition(state):
            return self.client.patch(f"/api/warehouse-jobs/{jid}", headers=self._hdr("warehouse"), json={"state": state})
        self.assertEqual(transition("accepted").status_code, 200)
        self.assertEqual(transition("packed").status_code, 409)
        edited = self.client.patch(f"{path}/{jid}", headers=self._hdr("office"),
                                   json={"items": [meta["parsed"]["items"][1]], "total_packs": 4, "total_m2": "7,2"})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertFalse(edited.json()["meta"]["packs_review"])
        self.assertEqual(edited.json()["meta"]["parsed"]["items"][0]["m2"], 7.2)
        photo = self.client.post(f"{path}/{jid}/update", headers=self._hdr("office"),
                                 files=[("files", ("photo.png", MINI_PNG, "image/png"))])
        self.assertEqual(photo.status_code, 200, photo.text)
        self.assertFalse(photo.json()["meta"]["packs_review"])
        self.assertEqual(photo.json()["meta"]["parsed"]["total_m2"], 7.2)
        self.assertEqual(transition("packed").status_code, 200)
        self.assertEqual(transition("packed").status_code, 409)
        # A legacy, already packed job can contain one phantom package.
        with connect() as db:
            db.execute("UPDATE order_items SET quantity=5 WHERE order_id=%s", (job["order_id"],))
        lst = self.client.get(path, headers=self._hdr("warehouse"))
        reason = lst.json()["items"][jid]["packs_review"]
        self.assertIn("5 уп", reason)
        self.assertIn("4 уп", reason)
        self.assertEqual(transition("shipped").status_code, 409)
        ho = self.client.post(f"{path}/{jid}/handoff-courier", headers=self._hdr("office"),
                              json={"address": "Москва, склад", "unloading": False,
                                    "price_rub": 1500, "courier_id": str(self.ids["courier"])})
        self.assertEqual(ho.status_code, 409, ho.text)

    def test_units_do_not_turn_into_packs(self):
        with patch.object(wu, "_extract_pdf_text", return_value=""), patch("api.warehouse_upload.packing022.parse", return_value={
            "cb": "ЦБ-8001",
            "items": [{"name": "Плитка", "packs": 0, "pieces": 4, "kg": 36}],
            "count": 0, "kg": 36
        }):
            r = self._create_upload(pdf_bytes=b"%PDF-1.4\n%pieces\n%%EOF")
        self.assertFalse(r["meta"]["packs_review"])
        with connect() as db:
            line = db.execute("SELECT quantity, unit FROM order_items WHERE order_id=%s", (r["job"]["order_id"],)).fetchone()
        self.assertEqual((line["quantity"], line["unit"]), (4, "шт"))

    def test_upload_two_files_autoparse_and_full_lifecycle(self):
        pdf_bytes = packing_pdf("ЦБ-9902")
        r = self.client.post(
            "/api/company/warehouse/upload-orders",
            headers=self._hdr("yunus"),
            data={"warehouse_id": str(self.wh["balashikha"]), "comment": "Собрать срочно"},
            files=[
                ("files", ("cb-9902.pdf", pdf_bytes, "application/pdf")),
                ("files", ("photo-tile.png", MINI_PNG, "image/png")),
            ],
        )
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        job_id = body["job"]["id"]
        parsed = body["parsed"]
        self.assertEqual(parsed["cb_number"], "ЦБ-9902")
        self.assertEqual(parsed["total_packs"], 18)
        self.assertEqual(parsed["total_weight_kg"], 648.0)
        # 1C prints 25.200 and 7.200. The generic format factor would give 25.92.
        self.assertAlmostEqual(parsed["total_m2"], 32.4, places=3)
        self.assertEqual(len(parsed["items"]), 2)
        self.assertEqual(body["meta"]["created_by_name"], "Юнус")
        self.assertEqual(len(body["meta"]["files"]), 2)

        for fmeta, expected in zip(body["meta"]["files"], (pdf_bytes, MINI_PNG), strict=True):
            dl_office = self.client.get(
                f"/api/company/warehouse/upload-files/{fmeta['id']}",
                headers=self._hdr("coordinator"),
            )
            self.assertEqual(dl_office.status_code, 200)
            self.assertEqual(dl_office.content, expected)

            dl_wh = self.client.get(
                f"/api/company/warehouse/upload-files/{fmeta['id']}?download=1",
                headers=self._hdr("warehouse"),
            )
            self.assertEqual(dl_wh.status_code, 200)
            self.assertEqual(dl_wh.content, expected)
            self.assertIn("attachment", dl_wh.headers.get("content-disposition", ""))

            dl_other_wh = self.client.get(
                f"/api/company/warehouse/upload-files/{fmeta['id']}",
                headers=self._hdr("warehouse2"),
            )
            self.assertEqual(dl_other_wh.status_code, 403)

        lst = self.client.get("/api/company/warehouse/upload-orders", headers=self._hdr("warehouse"))
        self.assertEqual(lst.status_code, 200)
        self.assertIn(job_id, lst.json()["items"])

        # Cannot hand off to courier before packed
        pre = self.client.post(
            f"/api/company/warehouse/upload-orders/{job_id}/handoff-courier",
            headers=self._hdr("office"),
            json={
                "address": "Москва, ул. Тверская, д. 10",
                "unloading": True,
                "price_rub": 4500,
                "courier_id": str(self.ids["courier"]),
            },
        )
        self.assertEqual(pre.status_code, 409)

        # Warehouse advances status: new -> accepted -> packed
        for st in ("accepted", "packed"):
            tr = self.client.patch(
                f"/api/warehouse-jobs/{job_id}",
                headers=self._hdr("warehouse"),
                json={"state": st},
            )
            self.assertEqual(tr.status_code, 200, tr.text)

        cr = self.client.get("/api/company/warehouse/couriers", headers=self._hdr("azer"))
        self.assertEqual(cr.status_code, 200)
        names = {c["name"] for c in cr.json()["couriers"]}
        self.assertEqual(names, {"Рашад", "Михаил"})

        ho = self.client.post(
            f"/api/company/warehouse/upload-orders/{job_id}/handoff-courier",
            headers=self._hdr("office"),
            json={
                "address": "Москва, ул. Тверская, д. 10",
                "unloading": True,
                "price_rub": 4500,
                "courier_id": str(self.ids["courier"]),
                "phone": "+7 999 123-45-67",
                "comment": "Позвонить за час",
            },
        )
        self.assertEqual(ho.status_code, 201, ho.text)
        ho_body = ho.json()
        ship_id = ho_body["shipment"]["id"]
        self.assertEqual(ho_body["meta"]["handoff"]["courier_name"], "Рашад")
        self.assertTrue(ho_body["meta"]["handoff"]["unloading"])
        self.assertEqual(ho_body["meta"]["handoff"]["price_rub"], 4500.0)
        self.assertIn("С разгрузкой", ho_body["shipment"]["comment"])

        # Order appears in Рашад's shipments, NOT in Михаил's
        r_ships = self.client.get("/api/shipments", headers=self._hdr("courier"))
        self.assertEqual(r_ships.status_code, 200)
        self.assertIn(ship_id, [s["id"] for s in r_ships.json()])

        m_ships = self.client.get("/api/shipments", headers=self._hdr("courier2"))
        self.assertEqual(m_ships.status_code, 200)
        self.assertNotIn(ship_id, [s["id"] for s in m_ships.json()])

        fid = body["meta"]["files"][0]["id"]
        self.assertEqual(
            self.client.get(f"/api/company/warehouse/upload-files/{fid}", headers=self._hdr("courier")).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(f"/api/company/warehouse/upload-files/{fid}", headers=self._hdr("courier2")).status_code,
            403,
        )

        # Warehouse marks job shipped
        sh = self.client.patch(
            f"/api/warehouse-jobs/{job_id}",
            headers=self._hdr("warehouse"),
            json={"state": "shipped"},
        )
        self.assertEqual(sh.status_code, 200, sh.text)

    def test_role_permissions_and_validation(self):
        for who in ("sales", "warehouse", "courier"):
            r = self.client.post(
                "/api/company/warehouse/upload-orders",
                headers=self._hdr(who),
                files=[("files", ("a.png", MINI_PNG, "image/png"))],
            )
            self.assertEqual(r.status_code, 403, f"{who} should be forbidden")

        for who in ("sales", "warehouse", "courier"):
            r = self.client.get("/api/company/warehouse/couriers", headers=self._hdr(who))
            self.assertEqual(r.status_code, 403)

        r = self.client.post(
            "/api/company/warehouse/upload-orders",
            headers=self._hdr("director"),
            files=[
                ("files", ("CB-9999-photo1.png", MINI_PNG, "image/png")),
                ("files", ("CB-9999-photo2.png", MINI_PNG, "image/png")),
            ],
        )
        self.assertEqual(r.status_code, 201, r.text)
        jid = r.json()["job"]["id"]
        self.assertEqual(r.json()["parsed"]["cb_number"], "ЦБ-9999")

        self.client.patch(f"/api/warehouse-jobs/{jid}", headers=self._hdr("warehouse"), json={"state": "accepted"})
        self.client.patch(f"/api/warehouse-jobs/{jid}", headers=self._hdr("warehouse"), json={"state": "packed"})

        for who in ("sales", "warehouse", "courier"):
            ho = self.client.post(
                f"/api/company/warehouse/upload-orders/{jid}/handoff-courier",
                headers=self._hdr(who),
                json={
                    "address": "Москва, ул. Ленина 1",
                    "unloading": False,
                    "price_rub": 2000,
                    "courier_id": str(self.ids["courier"]),
                },
            )
            self.assertEqual(ho.status_code, 403)

        bad = self.client.post(
            f"/api/company/warehouse/upload-orders/{jid}/handoff-courier",
            headers=self._hdr("director"),
            json={
                "address": "Москва, ул. Ленина 1",
                "unloading": False,
                "price_rub": 2000,
                "courier_id": str(self.ids["sales"]),
            },
        )
        self.assertEqual(bad.status_code, 422)


    def _create_upload(self, who="yunus", warehouse="balashikha", comment="Собрать срочно", pdf_bytes=None):
        pdf_bytes = pdf_bytes or packing_pdf("ЦБ-9902")
        r = self.client.post(
            "/api/company/warehouse/upload-orders",
            headers=self._hdr(who),
            data={"warehouse_id": str(self.wh[warehouse]), "comment": comment},
            files=[
                ("files", ("cb-9902.pdf", pdf_bytes, "application/pdf")),
                ("files", ("photo-tile.png", MINI_PNG, "image/png")),
            ],
        )
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_office_can_edit_upload_order_and_notify_warehouse(self):
        created = self._create_upload()
        job_id = created["job"]["id"]
        photo_id = next(f["id"] for f in created["meta"]["files"] if f["filename"] == "photo-tile.png")

        denied = self.client.post(
            f"/api/company/warehouse/upload-orders/{job_id}/update",
            headers=self._hdr("warehouse"),
            data={"comment": "склад не должен править"},
        )
        self.assertEqual(denied.status_code, 403, denied.text)
        denied_sales = self.client.patch(
            f"/api/company/warehouse/upload-orders/{job_id}",
            headers=self._hdr("sales"),
            json={"comment": "продажи не должны править"},
        )
        self.assertEqual(denied_sales.status_code, 403, denied_sales.text)

        edited = self.client.post(
            f"/api/company/warehouse/upload-orders/{job_id}/update",
            headers=self._hdr("yunus"),
            data={
                "comment": "Новый комментарий для склада",
                "warehouse_id": str(self.wh["tver"]),
                "customer": "ООО Тест",
                "remove_file_ids": photo_id,
            },
            files=[("files", ("cb-9902-v2.pdf", packing_pdf("ЦБ-9902") + b"\n", "application/pdf"))],
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        body = edited.json()
        self.assertTrue(body["changed"])
        meta = body["meta"]
        self.assertEqual(meta["comment"], "Новый комментарий для склада")
        self.assertEqual(meta["customer"], "ООО Тест")
        self.assertEqual(meta["updated_by_name"], "Юнус")
        self.assertTrue(meta["updated_at"])
        self.assertIn("изменён комментарий", meta["last_change"])
        self.assertIn("склад:", meta["last_change"])
        self.assertIn("добавлен файл cb-9902-v2.pdf", meta["last_change"])
        self.assertIn("удалён файл photo-tile.png", meta["last_change"])
        names = [f["filename"] for f in meta["files"]]
        self.assertIn("cb-9902-v2.pdf", names)
        self.assertNotIn("photo-tile.png", names)
        self.assertEqual(str(body["job"]["warehouse_id"]), str(self.wh["tver"]))

        with connect() as db:
            notes = db.execute(
                """SELECT staff_id, message FROM notifications
                   WHERE kind='warehouse.updated' AND entity_id=%s""",
                (job_id,),
            ).fetchall()
            recipients = {n["staff_id"] for n in notes}
            self.assertIn(self.ids["warehouse"], recipients)
            self.assertIn(self.ids["warehouse2"], recipients)
            self.assertTrue(any("Юнус" in n["message"] and "ЦБ-9902" in n["message"] for n in notes))
            logged = db.execute(
                "SELECT action, comment FROM work_log WHERE job_id=%s AND action='edited'",
                (job_id,),
            ).fetchall()
            self.assertTrue(logged)

        listed = self.client.get("/api/company/warehouse/upload-orders", headers=self._hdr("warehouse2"))
        self.assertEqual(listed.status_code, 200)
        self.assertIn(job_id, listed.json()["items"])
        self.assertEqual(listed.json()["items"][job_id]["last_change"], meta["last_change"])

        for st in ("accepted", "packed", "shipped"):
            tr = self.client.patch(
                f"/api/warehouse-jobs/{job_id}",
                headers=self._hdr("warehouse2"),
                json={"state": st},
            )
            self.assertEqual(tr.status_code, 200, tr.text)

        locked = self.client.post(
            f"/api/company/warehouse/upload-orders/{job_id}/update",
            headers=self._hdr("coordinator"),
            files={"comment": (None, "после отгрузки")},
        )
        self.assertEqual(locked.status_code, 409, locked.text)
        self.assertIn("job_not_editable", locked.text)

    def test_edit_manual_totals_and_push_is_queued(self):
        created = self._create_upload(comment="старый", pdf_bytes=packing_pdf("ЦБ-9901"))
        job_id = created["job"]["id"]
        from api import warehouse_upload as wu
        with patch("api.warehouse_upload.push.notify", wraps=wu.push.notify) as mocked:
            edited = self.client.patch(
                f"/api/company/warehouse/upload-orders/{job_id}",
                headers=self._hdr("office"),
                json={"total_packs": "20", "total_m2": "28.8", "total_weight_kg": "700", "cb_number": "ЦБ-1731"},
            )
        self.assertEqual(edited.status_code, 200, edited.text)
        parsed = edited.json()["meta"]["parsed"]
        self.assertEqual(parsed["total_packs"], 20)
        self.assertAlmostEqual(float(parsed["total_m2"]), 28.8, places=2)
        self.assertEqual(float(parsed["total_weight_kg"]), 700)
        self.assertEqual(edited.json()["meta"]["cb_number"], "ЦБ-1731")
        self.assertIn("изменён состав", edited.json()["meta"]["last_change"])
        self.assertTrue(mocked.called)
        self.assertTrue(mocked.call_args.kwargs.get("queue_devices"))
        self.assertEqual(mocked.call_args.args[1], "warehouse.updated")


if __name__ == "__main__":
    unittest.main()
