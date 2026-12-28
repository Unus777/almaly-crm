import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.rest import app
from scripts.bootstrap_director import bootstrap
from scripts.import_cashbook import MONTHS, prepare
from scripts.local import ROOT, temporary_cluster


class AuthImportTest(unittest.TestCase):
    password = "initial-test-secret"
    login = "admin@example.test"

    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cluster.migrate()
        dsn = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ, CRM_DATABASE_URL=dsn))
        cls.http = cls.enterClassContext(TestClient(app))
        cls.director = bootstrap(cls.login, "Директор", cls.password)
        cls.files = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))

    def login_as(self, login, password, status=200):
        response = self.http.post("/api/auth/login", json=dict(login=login, password=password))
        self.assertEqual(response.status_code, status, response.status_code)
        if status != 200:
            self.assertNotIn(password, response.text)
            return
        body = response.json()
        self.assertNotIn("password_hash", response.text)
        headers = {"Authorization": "Bearer " + body["access_token"]}
        self.assertEqual(body["user"], self.http.get("/api/auth/me", headers=headers).json())
        return headers

    def test_auth(self):
        headers = self.login_as(self.login.upper(), self.password)
        self.assertEqual(self.http.post("/api/auth/logout", headers=headers).status_code, 204)
        self.assertEqual(self.http.get("/api/auth/me", headers=headers).status_code, 401)
        admin = self.login_as(self.login, self.password)
        with connect() as db:
            row = db.execute(
                "SELECT password_hash,last_login_at FROM staff WHERE id=%s", (self.director,)
            ).fetchone()
            self.assertTrue(row["password_hash"].startswith("scrypt$"))
            self.assertIsNotNone(row["last_login_at"])
            warehouse = str(db.execute("SELECT id FROM warehouses WHERE code='tver'").fetchone()["id"])
        endpoint = "/api/admin/staff"
        payload = dict(
            display_name="Тест",
            email="Test@Example.test",
            roles=["warehouse"],
            warehouses=[warehouse],
            cashbooks=["yauza"],
            password="Temp1234",
        )
        bad = self.http.post(endpoint, json={**payload, "password": "short12"}, headers=admin)
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn("short12", bad.text)
        result = self.http.post(endpoint, json=payload, headers=admin)
        self.assertEqual(result.status_code, 201)
        uid = result.json()["id"]
        current = self.login_as(payload["email"], payload["password"])
        self.assertEqual(self.http.get("/api/cashbooks", headers=current).status_code, 403)
        change = dict(current_password=payload["password"], new_password="Пароль12")
        self.assertEqual(
            self.http.post("/api/auth/change-password", headers=current, json=change).status_code, 204
        )
        self.assertEqual(self.http.get("/api/auth/me", headers=current).status_code, 401)
        self.login_as(payload["email"], payload["password"], 401)
        new = self.login_as(payload["email"], change["new_password"])
        self.assertEqual(self.http.get(endpoint, headers=new).status_code, 403)
        self.assertEqual(
            self.http.patch(endpoint, json=dict(id=uid, active=False), headers=new).status_code, 403
        )
        self.assertEqual(self.http.get("/api/warehouses", headers=new).json()[0]["id"], warehouse)
        self.assertEqual(self.http.get("/api/cashbooks", headers=new).json()[0]["code"], "yauza")
        self.assertEqual(
            self.http.patch(endpoint, json=dict(id=uid, active=False), headers=admin).status_code, 200
        )
        self.assertEqual(self.http.get("/api/auth/me", headers=new).status_code, 401)
        self.login_as(payload["email"], change["new_password"], 401)
        with connect() as db:
            self.assertFalse(db.execute("SELECT FROM api_tokens WHERE staff_id=%s", (uid,)).fetchall())
        self.assertEqual(
            self.http.patch(
                endpoint + "/" + str(self.director), json={"active": False}, headers=admin
            ).status_code,
            409,
        )
        self.assertNotIn("password_hash", self.http.get(endpoint, headers=admin).text)

    def test_password_reset_bounds_and_required_change(self):
        admin = self.login_as(self.login, self.password)
        path = "/api/admin/staff"
        result = self.http.post(path, headers=admin, json=dict(
            display_name="Смена", login="reset-check", password="previous-password",
            roles=["sales"], must_change_password=False,
        ))
        self.assertEqual(result.status_code, 201)
        key = result.json()["id"]
        session = self.login_as("reset-check", "previous-password")
        for value in ("1234567", "a" * 257):
            rejected = self.http.patch(f"{path}/{key}", headers=admin, json={"password": value})
            self.assertEqual(rejected.status_code, 422)
            self.assertNotIn(value, rejected.text)
        self.assertEqual(self.http.get("/api/auth/me", headers=session).status_code, 200)
        updated = self.http.patch(path, headers=admin, json={"id": key, "password": "12345678"})
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(updated.json()["must_change_password"])
        self.assertEqual(self.http.get("/api/auth/me", headers=session).status_code, 401)
        fresh = self.login_as("reset-check", "12345678")
        self.assertEqual(self.http.get("/api/clients", headers=fresh).status_code, 403)

    def test_bootstrap_excludes_full_access_from_regular_staff_file(self):
        with patch("scripts.bootstrap_director.read_password", return_value="fixture-secret"):
            with self.assertRaises(ValueError):
                bootstrap(self.login, "Директор", self.password, [
                    dict(login="unsafe-import", display_name="Назначение", roles=["director_assistant"]),
                ])
        with connect() as db:
            self.assertIsNone(db.execute("SELECT id FROM staff WHERE login='unsafe-import'").fetchone())

    def test_throttle(self):
        for _ in range(5):
            self.login_as("missing", "wrong-secret", 401)
        self.login_as("MISSING", "wrong-secret", 429)

    def cli(self, path, mode, expected=0, code="yauza"):
        command = [sys.executable, "scripts/import_cashbook.py", str(path), "--code", code, mode]
        if mode == "--apply":
            command.extend(["--actor-id", str(self.director)])
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return result.stdout + result.stderr

    def test_import(self):
        path = self.files / "sample.json"
        months = [
            dict(month=i, expected_closing_safe="110.11", transfers_electronic=True, rows=[])
            for i in range(1, 13)
        ]
        months[0]["rows"] = [
            dict(
                row=8,
                entry_date="01.01.2026",
                op_type="income",
                category="Продажа",
                income_rub="10,01",
                balance_after="110,11",
                order_number="001",
            ),
            dict(
                row=9,
                entry_date="02.01.2026",
                op_type="income",
                category="Продажа",
                income_rub=25,
                pay_method="перевод",
                order_number="002",
            ),
        ]
        data = dict(opening_safe_rub="100.10", opening_elec_rub=40, months=months)
        path.write_text(json.dumps(data))
        self.cli(path, "--dry-run")
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM cashbook_entries").fetchone()["n"], 0)
            self.assertEqual(db.execute("SELECT count(*) n FROM cashbook_months").fetchone()["n"], 0)
        months[0]["rows"][0]["income_rub"] = "10.02"
        path.write_text(json.dumps(data))
        result = self.cli(path, "--apply", 2)
        self.assertIn("2026-01", result)
        self.assertIn("строка 8", result)
        self.assertIn("0.01 ₽", result)
        months[0]["rows"][0]["income_rub"] = "10.01"
        path.write_text(json.dumps(data))
        self.cli(path, "--apply")
        self.cli(path, "--apply")
        months[0]["rows"][1]["comment"] = "Правка источника"
        path.write_text(json.dumps(data))
        self.assertIn("2026-01:9", self.cli(path, "--apply", 1))
        with connect() as db:
            runs = db.execute("SELECT * FROM cashbook_import_runs ORDER BY imported_at").fetchall()
            self.assertEqual([r["imported_rows"] for r in runs], [2, 0])
            self.assertEqual(runs[0]["diff_rub"], 0)
            self.assertEqual(len(runs[0]["monthly_checks"]), 12)
            self.assertEqual(db.execute("SELECT count(*) n FROM cashbook_entries").fetchone()["n"], 2)
            self.assertEqual(db.execute("SELECT count(*) n FROM cashbook_months").fetchone()["n"], 12)
            self.assertEqual(
                db.execute("SELECT opening_elec_rub FROM cashbooks WHERE code='yauza'").fetchone()[
                    "opening_elec_rub"
                ],
                40,
            )

    def test_office_csv_and_workbooks(self):
        path = self.files / "office.csv"
        with path.open("w", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(
                [
                    "month",
                    "opening_safe_rub",
                    "expected_closing_safe",
                    "entry_date",
                    "op_type",
                    "category",
                    "amount",
                    "pay_method",
                ]
            )
            for m in range(1, 13):
                writer.writerow([m, 100, 100 - m, f"01.{m:02}.2026", "Расход", "Аренда", 1, "эквайринг"])
        self.cli(path, "--dry-run", code="office")
        for code in ("office", "tver"):
            file = self.files / (code + ".xlsx")
            w = Workbook()
            for month, name in enumerate(MONTHS, 1):
                sheet = w.active if month == 1 else w.create_sheet()
                sheet.title = name.title() + " 2026"
                sheet["A7"] = "Дата"
                sheet["A8"] = f"01.{month:02}.2026"
                if code == "office":
                    sheet["P1"] = 100 - month + 1
                    sheet["P2"] = 100 - month
                    sheet["B7"] = "Приход или Расход"
                    sheet["B8"] = "Расход"
                    sheet["C8"] = "Аренда"
                    sheet["D8"] = "Карта"
                    sheet["F8"] = 1
                    sheet["J8"] = 100 - month
                else:
                    sheet["V1"] = sheet["V2"] = 100
                    sheet["V5"] = "НЕТ"
                    sheet["C7"] = "Тип операции"
                    sheet["C8"] = "приход"
                    sheet["D8"] = "Продажа"
                    sheet["J8"] = "перевод"
                    sheet["L7"] = "Приход"
                    sheet["M7"] = "Расход"
                    sheet["L8"] = 1
                    sheet["P8"] = 100
            w.save(file)
            w.close()
            prepared = prepare(file, code, 2026)
            self.assertFalse(any(c["error"] for c in prepared[3]))
            self.assertEqual(len(prepared[2]), 12)

    def test_raw_csv_months(self):
        directory = self.files / "raw"
        directory.mkdir()
        for month, name in enumerate(MONTHS, 1):
            with (directory / f"{name.title()} 2026.csv").open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow([""] * 21 + [100])
                writer.writerow([""] * 21 + [100])
                writer.writerows([[], []])
                writer.writerow([""] * 20 + ["Считать переводы в сейфе", "НЕТ"])
                writer.writerow(["Дата", "", "Тип операции"] + [""] * 8 + ["Приход", "Расход"])
                writer.writerow(
                    [f"01.{month:02}.2026", "001", "Приход", "Продажа"]
                    + [""] * 5
                    + ["перевод", "", 100, "", "", "", 100]
                )
        self.cli(directory, "--dry-run")

    def test_bootstrap_update_and_assignments(self):
        with patch("scripts.bootstrap_director.read_password", return_value="demo-password-for-tests"):
            uid = bootstrap(
                self.login,
                "Директор",
                self.password,
                [
                    {
                        "login": "worker",
                        "display_name": "Тест склада",
                        "roles": ["warehouse"],
                        "warehouses": ["tver"],
                        "cashbooks": ["tver"],
                    }
                ],
            )
        self.assertEqual(uid, self.director)
        admin = self.login_as(self.login, self.password)
        team = self.http.get("/api/admin/staff", headers=admin).json()
        person = next(row for row in team if row["login"] == "worker")
        self.assertTrue(person["must_change_password"])
        self.assertEqual(person["cashbooks"], ["tver"])
        self.assertEqual(len(person["warehouses"]), 1)
        edit = self.http.patch(
            "/api/admin/staff/" + person["id"],
            headers=admin,
            json=dict(roles=["sales"], warehouses=[], cashbooks=["office", "yauza"]),
        )
        self.assertEqual(edit.status_code, 200)
        self.assertEqual(edit.json()["roles"], ["sales"])
        self.assertEqual(edit.json()["cashbooks"], ["office", "yauza"])
        self.assertEqual(edit.json()["warehouses"], [])
