"""020 provisioning tests with synthetic contacts and an isolated PostgreSQL."""

import os
import unittest
from pathlib import Path
from stat import S_IMODE
from unittest.mock import patch

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row
from pydantic import SecretStr

from api import auth
from api.access import Session
from api.auth import verify
from api.cabinets import employees
from api.rest import staff_options
from scripts import bootstrap020
from scripts.bootstrap020 import bootstrap, import_clients
from scripts.local import temporary_cluster


def sample():
    return {
        "clients": [
            [
                "Компания А",
                "Контакт 1",
                "8 (999) 000-00-01, +79990000002",
                "Адрес 1",
                " Чингиз ",
            ],
            ["Компания Б", "Контакт 2", "79990000003", "Адрес 2", "Эмиль"],
            ["Компания В", "Контакт 3", "", "", "ЧИНГИЗ"],
            ["Компания Г", "Контакт 4", "", "", "Чингиз/Эмиль"],
        ]
    }


class Bootstrap020Test(unittest.TestCase):
    @classmethod
    def connect(cls):
        return psycopg.connect(
            host=str(cls.root / "socket"),
            dbname="postgres",
            user="crm_local",
            row_factory=dict_row,
            options="-c search_path=crm,pg_catalog",
        )

    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cls.root = cluster.home
        with cls.connect() as db:
            cls.stats = bootstrap(db, sample(), cls.root)

    def setUp(self):
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        self.query = self.db.execute

    def test_scopes_and_credentials(self):
        self.assertEqual(
            self.stats,
            {
                "staff_created": 15,
                "created": 3,
                "skipped": 0,
                "conflicts": 0,
                "unassigned": 1,
                "contacts": 4,
            },
        )
        access = self.root / "access"
        self.assertEqual(S_IMODE(access.stat().st_mode), 0o700)
        files = list(access.glob("*.txt"))
        self.assertEqual(len(files), 15)
        self.assertTrue(all(S_IMODE(p.stat().st_mode) == 0o600 for p in files))
        self.assertEqual(len({p.read_text() for p in files}), 15)
        self.assertTrue(
            self.query("""SELECT bool_and(identity_subject=login AND must_change_password
            AND password_hash LIKE 'scrypt$%%') ok FROM staff""").fetchone()["ok"]
        )
        self.assertTrue(
            verify(
                SecretStr((access / "director.txt").read_text().strip()),
                self.query(
                    "SELECT password_hash FROM staff WHERE login='director'"
                ).fetchone()["password_hash"],
            )
        )
        self.assertEqual(
            {
                r["login"]: (r["display_name"], r["code"])
                for r in self.query(
                    """SELECT login,s.display_name,code FROM warehouses w JOIN warehouse_staff m ON m.warehouse_id=w.id
                JOIN staff s ON s.id=m.staff_id"""
                )
            },
            {"warehouse": ("Нурид", "balashikha"), "warehouse2": ("Нусрат", "tver")},
        )
        self.assertEqual(
            {
                r["login"]: r["code"]
                for r in self.query(
                    """SELECT login,code FROM cashbooks b JOIN cashbook_staff m ON m.cashbook_id=b.id
                JOIN staff s ON s.id=m.staff_id"""
                )
            },
            {
                "tel": "balashikha",
                "office": "office",
                "tver": "tver",
                "yauza": "yauza",
                "lyublino": "lyublino",
            },
        )
        self.assertEqual(
            {
                r["role"]
                for r in self.query(
                    "SELECT role FROM staff_roles JOIN staff ON staff.id=staff_id WHERE login='tel'"
                )
            },
            {"sales", "coordinator"},
        )
        self.assertEqual(
            {
                r["login"]: r["n"]
                for r in self.query(
                    "SELECT login,count(*) n FROM clients c JOIN staff ON staff.id=c.manager_id GROUP BY login"
                )
            },
            {"sales": 2, "sales2": 1},
        )
        self.assertEqual(self.query("SELECT count(*) n FROM orders").fetchone()["n"], 0)
        self.assertEqual(
            self.query(
                "SELECT count(*) n FROM activity WHERE actor_id IS NOT NULL"
            ).fetchone()["n"],
            0,
        )

    def test_repeated_boot_keeps_human_edits(self):
        self.query(
            "UPDATE staff SET active=false,login='changed',must_change_password=false WHERE login='courier'"
        )
        self.query(
            "UPDATE clients SET address='CRM', name='Edit', phone=NULL WHERE name='Компания А'"
        )
        self.query(
            "DELETE FROM contacts WHERE client_id IN (SELECT id FROM clients WHERE name='Edit')"
        )
        path = self.root / "access" / "director.txt"
        before = path.read_bytes()
        stats = bootstrap(
            self.db, {"clients": list(reversed(sample()["clients"]))}, self.root
        )
        self.assertEqual(
            (stats["staff_created"], stats["created"], stats["skipped"]), (0, 0, 3)
        )
        self.assertTrue(path.read_bytes() == before)
        self.assertTrue(
            self.query("""SELECT EXISTS(SELECT FROM staff WHERE login='changed'
             AND NOT active AND NOT must_change_password) ok""").fetchone()["ok"]
        )
        self.assertTrue(
            self.query(
                "SELECT EXISTS(SELECT FROM clients WHERE name='Edit' AND address='CRM' AND phone IS NULL) ok"
            ).fetchone()["ok"]
        )
        self.assertEqual(
            self.query("SELECT count(*) n FROM contacts").fetchone()["n"], 2
        )
        result = import_clients(
            self.db, {"clients": [["Другой", "", "9990000002", "", "Эмиль"]]}
        )
        self.assertEqual(result["conflicts"], 1)

    @patch.dict(os.environ, CRM_REPORTS_021="1")
    def test_archive_only_branch_accounts_and_keep_history(self):
        people = {r["login"]: r["id"] for r in self.query("SELECT id,login FROM staff")}
        lead = Session(self.db, people["director"], {"director"}, [])
        retired = {"yauza", "lyublino"}
        self.query(
            "INSERT INTO api_tokens SELECT login,id,now()+interval '1 hour' FROM staff"
        )
        # A regular employee with the same display name must not disappear.
        self.query("UPDATE staff SET display_name='Яуза' WHERE login='sales'")
        self.query("UPDATE staff SET active=false WHERE login='warehouse2'")
        for _ in range(2):
            bootstrap020.archive_closed_points(self.db)
        self.assertEqual(
            {p["login"] for p in auth.staff_list(lead)}, set(people) - retired
        )
        self.assertEqual(
            {r["digest"] for r in self.query("SELECT digest FROM api_tokens")},
            set(people) - retired,
        )
        self.assertEqual(
            {r["id"] for r in staff_options(lead, "sales")},
            {people[k] for k in ("sales", "sales2", "tel", "tver")},
        )
        self.assertTrue(
            {people[k] for k in retired}.isdisjoint(r["id"] for r in employees(lead))
        )
        self.assertEqual(
            self.query("SELECT count(*) n FROM cashbook_staff").fetchone()["n"], 5
        )
        for code in retired:
            with self.assertRaises(HTTPException) as e:
                auth.save_staff(self.db, auth.StaffEdit(active=True), people[code])
            self.assertEqual(e.exception.status_code, 404)
            with self.assertRaises(HTTPException) as e:
                auth.save_staff(
                    self.db, auth.StaffEdit(cashbooks=[code]), people["office"]
                )
            self.assertEqual(e.exception.status_code, 422)
        self.assertEqual(
            self.query("SELECT count(*) n FROM staff WHERE active").fetchone()["n"], 12
        )

    @patch.dict(os.environ, CRM_REPORTS_021="1")
    def test_reprovision_skips_closed_points_and_keeps_mixed_membership(self):
        self.query(
            "DELETE FROM cashbook_staff WHERE staff_id IN (SELECT id FROM staff WHERE login IN ('lyublino','yauza'))"
        )
        self.query(
            "DELETE FROM staff_roles WHERE staff_id IN (SELECT id FROM staff WHERE login IN ('lyublino','yauza'))"
        )
        self.query("DELETE FROM staff WHERE login IN ('lyublino','yauza')")
        self.assertEqual(list(bootstrap020._provision(self.db)), [])
        uid = self.query("SELECT id FROM staff WHERE login='office'").fetchone()["id"]
        self.query(
            "INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code='yauza'",
            (uid,),
        )
        user = auth.save_staff(self.db, auth.StaffEdit(cashbooks=["tver"]), uid)
        self.assertEqual(user["cashbooks"], ["tver"])
        self.assertEqual(
            {
                r["code"]
                for r in self.query(
                    """SELECT code FROM cashbooks b JOIN cashbook_staff m
            ON b.id=m.cashbook_id WHERE staff_id=%s""",
                    (uid,),
                )
            },
            {"tver", "yauza"},
        )

    def test_collisions_and_unknown_manager(self):
        data = {
            "clients": [
                ["Новая организация", "", "79990000002", "", "Чингиз"],
                ["Неверный номер", "", "123", "", "Чингиз"],
                ["Компания А", "", "", "", "Эмиль"],
                ["Две строки", "", "", "", "Эмиль"],
                ["ДВЕ   СТРОКИ", "", "", "", "Чингиз"],
                ["Без менеджера", "", "", "", ""],
                ["Только эта", "", "79990000004", "", "Чингиз"],
            ]
        }
        result = import_clients(self.db, data)
        self.assertEqual(
            (result["conflicts"], result["unassigned"], result["created"]), (5, 1, 1)
        )
        self.assertEqual(
            self.query("SELECT count(*) n FROM clients").fetchone()["n"], 4
        )
        self.assertEqual(import_clients(self.db, data)["created"], 0)

    def test_skip_disabled_manager(self):
        self.query("UPDATE staff SET active=false WHERE login='sales2'")
        result = import_clients(self.db, {"clients": [["Точка", "", "", "", "Эмиль"]]})
        self.assertEqual(result["conflicts"], 1)
        self.assertEqual(result["created"], 0)

    def test_wrong_socket_and_malformed_snapshot(self):
        with self.assertRaises(ValueError):
            bootstrap(self.db, sample(), Path(self.root) / "other")
        with self.assertRaises(ValueError):
            import_clients(self.db, {"clients": [["missing columns"]]})
        self.assertEqual(
            self.query("SELECT count(*) n FROM clients").fetchone()["n"], 3
        )
