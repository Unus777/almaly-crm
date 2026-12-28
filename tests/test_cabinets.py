"""Private company UI. A preview is a scoped read using the leader's own session."""

import hashlib
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from scripts import company
from scripts.local import temporary_cluster
from tests.company020_ui import setup
from tests.packing_samples import packing_pdf


class CabinetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("CRM_", "PG", "VAPID"))
        }
        env["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        cls.passwords = setup(cluster.home)
        cls.ids = {}
        with connect() as db:
            db.execute(
                """UPDATE company_sources020 SET data=jsonb_set(data,'{rows,0,doc,at}','"v1"')"""
            )
            db.execute(
                """INSERT INTO company_pdfs020(id,number,name,doc_at,data)
                VALUES ('YM-01','YM-01','YM-01.pdf','v1',%s)""",
                (b"%PDF-cabinet",),
            )
            db.execute(
                "UPDATE staff SET must_change_password=false WHERE login <> 'office'"
            )
            for row in db.execute("SELECT id, login FROM staff"):
                cls.ids[row["login"]] = str(row["id"])
                db.execute(
                    "INSERT INTO api_tokens(digest,staff_id,expires_at) VALUES (%s,%s,now()+interval '1 hour')",
                    (hashlib.sha256(row["login"].encode()).hexdigest(), row["id"]),
                )
        cls.http = cls.enterClassContext(
            TestClient(
                company.create_app(unified=True),
                base_url="https://localhost",
                headers={"Origin": "https://localhost"},
            )
        )

    def headers(self, observer, target=None):
        headers = {"Authorization": "Bearer " + observer}
        if target is not None:
            headers["X-CRM-Preview"] = self.ids.get(target, target)
        return headers

    def get(self, observer, path, target=None, expected=200):
        response = self.http.get("/api/" + path, headers=self.headers(observer, target))
        self.assertEqual(
            response.status_code, expected, (path, target, response.status_code)
        )
        return response.json()

    def test_leaders_see_directory_and_only_employee_data(self):
        for lead in ("director", "operations"):
            people = self.get(lead, "company/cabinets")
            self.assertEqual(
                {p["id"] for p in people},
                set(self.ids.values()) - {self.ids["director"], self.ids["operations"]},
            )
            self.assertTrue(
                all(
                    set(p) == {"id", "display_name", "roles", "warehouses"}
                    for p in people
                )
            )
            for role, paths in (
                ("sales", ("clients", "orders", "deals", "company/access")),
                ("sales2", ("clients", "deals", "orders", "tasks")),
                ("courier2", ("company/board", "shipments", "transfer-requests")),
                ("warehouse2", ("company/board", "warehouses", "warehouse-jobs")),
                ("tel", ("cashbooks", "company/board", "company/access")),
            ):
                for path in paths:
                    self.assertEqual(
                        self.get(lead, path, role),
                        self.get(role, path),
                        (lead, role, path),
                    )
            self.assertEqual(self.get(lead, "auth/me")["id"], self.ids[lead])
        self.assertNotEqual(
            self.get("director", "clients", "sales"),
            self.get("director", "clients", "sales2"),
        )
        self.get("operations", "admin/staff", expected=403)
        self.get("director", "company/documents/YM-01", "courier2", 404)
        pdf = self.http.get(
            "/api/company/documents/YM-01", headers=self.headers("director", "courier")
        )
        self.assertEqual(pdf.content, b"%PDF-cabinet")

    def test_no_writes_login_side_effects_or_cross_profile_notifications(self):
        def snapshot():
            with connect() as db:
                return (
                    db.execute(
                        "SELECT id,must_change_password,last_login_at FROM staff ORDER BY id"
                    ).fetchall(),
                    db.execute(
                        "SELECT digest FROM api_tokens ORDER BY digest"
                    ).fetchall(),
                    db.execute(
                        "SELECT * FROM cashbook_months ORDER BY cashbook_id,year,month"
                    ).fetchall(),
                )

        before = snapshot()
        h = self.headers("operations", "office")
        for method, path in (
            ("POST", "auth/logout"),
            ("POST", "auth/login"),
            ("POST", "auth/change-password"),
            ("POST", "notifications/read-all"),
            ("POST", "orders"),
            ("POST", "company/warehouse/upload-orders"),
            ("POST", "company/transfers/upload"),
            ("POST", "company/transfers/" + str(uuid4()) + "/files"),
            ("PATCH", "tasks/" + str(uuid4())),
            ("PUT", "shipments/" + str(uuid4()) + "/courier"),
            ("DELETE", "push/subscribe"),
        ):
            r = self.http.request(method, "/api/" + path, headers=h, json={})
            self.assertEqual(r.status_code, 403, (method, path))
            self.assertEqual(r.json()["detail"], "preview_read_only")
        for path in (
            "admin/staff",
            "company/cabinets",
            "company/warehouse/couriers",
            "notes",
            "notifications",
            "notifications/unread-count",
            "push/vapid-public-key",
        ):
            self.get("operations", path, "office", 403)
        profile = self.get("operations", "auth/me", "office")
        self.assertEqual(profile["id"], self.ids["office"])
        self.assertFalse(profile["must_change_password"])
        self.assertIsNone(profile["last_login_at"])
        self.assertIsNone(profile["login"])
        report = self.get(
            "operations", "cashbooks/office/entries?year=2029&month=4", "office"
        )
        self.assertEqual(report["entries"], [])
        self.get(
            "operations", "cashbooks/tver/entries?year=2029&month=4", "office", 404
        )
        self.assertEqual(before, snapshot())
        self.get("office", "orders", expected=403)

    def test_warehouse_files_follow_the_selected_site(self):
        body = packing_pdf("ЦБ-9902")
        path = "company/warehouse/upload-orders"
        for employee, other in (("warehouse", "warehouse2"), ("warehouse2", "warehouse")):
            site = self.get(employee, "auth/me")["warehouses"][0]
            created = self.http.post(
                "/api/" + path,
                headers=self.headers("director"),
                data={"warehouse_id": site},
                files={"files": ("test.pdf", body, "application/pdf")},
            )
            self.assertEqual(created.status_code, 201)
            job = created.json()["job"]["id"]
            f = created.json()["meta"]["files"][0]
            url = "/api/company/warehouse/upload-files/" + f["id"]
            for lead in ("director", "operations"):
                visible = self.get(lead, path, employee)
                self.assertIn(job, visible["items"])
                self.assertEqual(visible, self.get(employee, path))
                self.assertNotIn(job, self.get(lead, path, other)["items"])
                self.assertEqual(
                    self.http.get(url, headers=self.headers(lead, employee)).content, body
                )
                for denied in (other, "courier", "sales"):
                    response = self.http.get(
                        url + "?download=1", headers=self.headers(lead, denied)
                    )
                    self.assertEqual(response.status_code, 403)
        self.get("sales", path, "warehouse", 403)
        self.get("director", path, "sales", 403)

    def test_transfer_files_follow_the_selected_site_without_initializing_tables(self):
        path = "company/transfers/upload-meta"
        self.assertEqual(self.get("director", path, "warehouse"), {"items": {}})
        self.get("director", "company/transfers/upload-files/" + str(uuid4()), "warehouse", 404)
        with connect() as db:
            self.assertIsNone(db.execute(
                "SELECT to_regclass('crm.transfer_upload_meta') AS name"
            ).fetchone()["name"])
        body = packing_pdf("ЦБ-9902")
        created = self.http.post(
            "/api/company/transfers/upload",
            headers=self.headers("director"),
            data={"from_warehouse": "balashikha", "to_warehouse": "tver"},
            files={"files": ("test.pdf", body, "application/pdf")},
        )
        self.assertEqual(created.status_code, 201)
        tid = created.json()["transfer"]["id"]
        url = created.json()["meta"]["files"][0]["download_url"]
        for employee in ("warehouse", "warehouse2"):
            self.assertIn(tid, self.get("operations", path, employee)["items"])
            self.assertEqual(
                self.http.get(url, headers=self.headers("director", employee)).content, body
            )
        self.get("director", path, "sales", 403)
        uid = self.ids["warehouse"]
        with connect() as db:
            member = db.execute(
                "DELETE FROM warehouse_staff WHERE staff_id=%s RETURNING warehouse_id", (uid,)
            ).fetchone()
        try:
            self.assertEqual(self.get("director", path, "warehouse"), {"items": {}})
            self.assertEqual(
                self.http.get(url, headers=self.headers("director", "warehouse")).status_code,
                404,
            )
        finally:
            with connect() as db:
                db.execute(
                    "INSERT INTO warehouse_staff(warehouse_id,staff_id) VALUES (%s,%s)",
                    (member["warehouse_id"], uid),
                )

    def test_cash_link_uses_the_selected_employees_cashbook_scope(self):
        created = self.http.post(
            "/api/cashbooks/office/entries",
            headers=self.headers("director"),
            json={
                "entry_date": "2026-07-14",
                "op_type": "income",
                "category": "Приход",
                "income_rub": 100,
            },
        )
        self.assertEqual(created.status_code, 201)
        path = "cashbook-entries/" + created.json()["id"]
        self.assertEqual(
            self.get("director", path, "office"),
            {"cashbook_code": "office", "year": 2026, "month": 7},
        )
        self.get("operations", path, "tel", 404)

    def test_recipient_and_observer_checked_at_every_request(self):
        for role in ("sales", "warehouse", "coordinator", "courier", "office"):
            self.get(role, "company/cabinets", expected=403)
            self.get(role, "clients", "sales2", 403)
        for target in ("director", "operations", str(uuid4()), "invalid", ""):
            self.get("operations", "company/board", target, 403)
        self.get("invalid", "company/board", "sales2", 401)
        self.get("operations", "company/board", "sales2")
        try:
            with connect() as db:
                db.execute("UPDATE staff SET active=false WHERE login='sales2'")
            self.get("operations", "company/board", "sales2", 403)
            self.assertFalse(
                any(
                    r["id"] == self.ids["sales2"]
                    for r in self.get("director", "company/cabinets")
                )
            )
            with connect() as db:
                db.execute("UPDATE staff SET active=true WHERE login='sales2'")
                db.execute(
                    "INSERT INTO staff_roles VALUES(%s,'director')",
                    (self.ids["sales2"],),
                )
            self.get("operations", "company/board", "sales2", 403)
            with connect() as db:
                db.execute(
                    "DELETE FROM staff_roles WHERE staff_id=%s AND role='operations'",
                    (self.ids["operations"],),
                )
            self.get("operations", "tasks", "courier", 403)
        finally:
            with connect() as db:
                db.execute("UPDATE staff SET active=true WHERE login='sales2'")
                db.execute(
                    "DELETE FROM staff_roles WHERE staff_id=%s AND role='director'",
                    (self.ids["sales2"],),
                )
                db.execute(
                    "INSERT INTO staff_roles(staff_id, role) VALUES(%s,'operations') ON CONFLICT DO NOTHING",
                    (self.ids["operations"],),
                )

    def test_remembered_session_still_needs_cookie_and_cannot_chain(self):
        login = self.http.post(
            "/api/auth/login",
            json={
                "login": "director",
                "password": self.passwords["director"],
                "remember": True,
            },
        )
        self.assertEqual(login.status_code, 200)
        handle = login.json()["access_token"]
        self.assertTrue(handle.startswith("device."))
        self.assertEqual(self.get(handle, "auth/me", "tel")["id"], self.ids["tel"])
        self.assertEqual(self.get(handle, "auth/me")["id"], self.ids["director"])
        headers = list(self.headers(handle, "tel").items()) + [
            ("X-CRM-Preview", self.ids["courier"])
        ]
        self.assertEqual(
            self.http.get("/api/auth/me", headers=headers).status_code, 403
        )
        self.http.cookies.clear()
        self.get(handle, "company/board", "tel", 401)
