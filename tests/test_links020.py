"""Synthetic dealer reconciliation tests. Only a temporary Unix-socket cluster."""

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api import links020, sources020
from api.access import connect
from scripts.local import temporary_cluster


def delivery(key, phone, channel="Дилеры"):
    return {
        "id": key,
        "number": "DL-" + key,
        "delivery": True,
        "channel": channel,
        "phone": phone,
        "cb": "ЦБ-" + key,
        "day": "2026-01-02",
        "status": "В пути",
        "address": "hidden",
    }


class LinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cls.enterClassContext(
            patch.dict(
                os.environ,
                CRM_DATABASE_URL=make_conninfo(
                    host=str(cluster.socket), user="crm_local", dbname="postgres"
                ),
            )
        )
        app = FastAPI()
        app.include_router(links020.router)
        cls.http = cls.enterClassContext(TestClient(app))
        cls.staff = {}
        with connect() as db:
            sources020.initialize(db)
            links020.initialize(db)
            links020.initialize(db)
            for role in (
                "director",
                "operations",
                "sales",
                "sales2",
                "tel",
                "warehouse",
                "courier",
                "coordinator",
            ):
                user = db.execute(
                    """INSERT INTO staff(identity_subject,display_name)
                    VALUES(%s,%s) RETURNING id""",
                    (role, role),
                ).fetchone()["id"]
                cls.staff[role] = user
                db.execute(
                    "INSERT INTO staff_roles VALUES(%s,%s)",
                    (user, "sales" if role in {"sales2", "tel"} else role),
                )
                db.execute(
                    """INSERT INTO api_tokens(digest,staff_id,expires_at)
                    VALUES(%s,%s,now()+interval '1 hour')""",
                    (hashlib.sha256(role.encode()).hexdigest(), user),
                )

    def setUp(self):
        self.rows = [
            delivery("a", "8 (999) 000-00-01"),
            delivery("b", "999\u00a0000 00 02"),
            delivery("c", "+7-999-000-00-03"),
            delivery("d", "79990000001", "Заявки"),
            delivery("e", "79990000001", "Ozon"),
            delivery("f", "79990000001", "Возвраты"),
            delivery("g", "79990000001", "Яндекс Маркет"),
            {**delivery("h", "79990000001"), "delivery": False},
            delivery("i", "79990000001 доб."),
            delivery("j", "0000001"),
            delivery("k", "79999999999"),
            delivery("l", "79990000001,79990000002"),
            delivery("m", "79990000001"),
            delivery("m", "79990000002"),
        ]
        self.clients = {}
        with connect() as db:
            for table in (
                "company_delivery_links020",
                "activity",
                "contacts",
                "clients",
            ):
                db.execute(f"DELETE FROM {table}")
            for role, phone in (
                ("sales", "+7(999)0000001"),
                ("sales2", "89990000003"),
                ("tel", None),
            ):
                self.clients[role] = db.execute(
                    """INSERT INTO clients(manager_id,phone,kind,name)
                    VALUES(%s,%s,'Дилер','Одинаковое название') RETURNING id""",
                    (self.staff[role], phone),
                ).fetchone()["id"]
            for phone in ("+79990000001", "89990000002", "79999999999", "0000001"):
                db.execute(
                    "INSERT INTO contacts(client_id,name,phone) VALUES(%s,'hidden',%s)",
                    (self.clients["sales"], phone),
                )
        self.snapshot()

    def snapshot(self):
        with connect() as db:
            db.execute(
                """INSERT INTO company_sources020(data) VALUES(%s)
                ON CONFLICT(singleton) DO UPDATE SET data=excluded.data""",
                (Jsonb({"rows": self.rows}),),
            )

    def request(
        self, method="GET", role="director", key="a", client="sales", manager=None
    ):
        headers = {"Authorization": "Bearer " + role} if role else {}
        if method == "GET":
            return self.http.get(
                "/api/company/manager-deliveries/"
                + str(self.staff[manager or "sales"]),
                headers=headers,
            )
        path = "/api/company/delivery-links/" + key
        payload = {"client_id": str(self.clients[client])}
        if method == "PUT":
            params = {"manager_id": self.staff[manager]} if manager else {}
            return self.http.put(path, headers=headers, json=payload, params=params)
        return self.http.delete(path, headers=headers, params=payload)

    def test_leads_only(self):
        for method in ("GET", "PUT", "DELETE"):
            for role in (
                "sales",
                "sales2",
                "tel",
                "warehouse",
                "coordinator",
                "courier",
                None,
            ):
                self.assertEqual(
                    self.request(method, role).status_code, 403 if role else 401
                )
        self.assertEqual(self.request(manager="tel").status_code, 404)
        for role in ("director", "operations"):
            self.assertEqual(self.request(role=role).status_code, 200)

    def test_strict_candidates(self):
        first = self.request().json()
        self.assertEqual((first["confirmed"], first["candidates"]), (0, 2))
        self.assertEqual([x["id"] for x in first["items"]], ["a", "b"])
        self.assertEqual(
            set(first["items"][0]),
            {"id", "client_id", "client", "number", "cb", "status", "day", "confirmed"},
        )
        second = self.request(manager="sales2").json()
        self.assertEqual([x["id"] for x in second["items"]], ["c"])
        for key in ("d", "e", "h", "j", "k", "l", "m", "gone"):
            self.assertEqual(self.request("PUT", key=key).status_code, 409)
        with connect() as db:
            self.assertFalse(
                db.execute("SELECT FROM company_delivery_links020").fetchall()
            )
            self.assertFalse(db.execute("SELECT FROM activity").fetchall())

    def test_ambiguity_and_recheck(self):
        self.assertEqual(self.request("PUT", manager="sales2").status_code, 409)
        self.assertEqual(self.request("PUT", client="sales2").status_code, 409)
        with connect() as db:
            db.execute(
                """INSERT INTO contacts(client_id,name,phone)
                VALUES(%s,'shared','+79990000001')""",
                (self.clients["tel"],),
            )
        self.assertEqual(self.request().json()["candidates"], 1)
        self.assertEqual(self.request("PUT").status_code, 409)
        with connect() as db:
            db.execute(
                "UPDATE clients SET archived=true WHERE id=%s", (self.clients["tel"],)
            )
        self.assertEqual(self.request().json()["candidates"], 2)
        self.rows[0]["phone"] = "89990000003"
        self.snapshot()
        self.assertEqual(self.request("PUT").status_code, 409)
        self.assertEqual(self.request(manager="sales2").json()["candidates"], 2)

    def test_confirm_revoke_and_audit(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(lambda _: self.request("PUT", manager="sales"), range(2))
            )
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertTrue(responses[0].json()["confirmed"])
        self.rows[0]["phone"] = "89990000003"
        self.rows[0]["status"] = "Доставлен"
        self.snapshot()
        data = self.request().json()
        self.assertEqual((data["confirmed"], data["candidates"]), (1, 1))
        self.assertEqual(data["items"][0]["status"], "Доставлен")
        self.assertEqual(self.request(manager="sales2").json()["candidates"], 1)
        for m in ("PUT", "DELETE"):
            self.assertEqual(self.request(m, client="sales2").status_code, 409)
        self.rows = []
        self.snapshot()
        self.assertEqual(self.request().json()["confirmed"], 1)
        for _ in range(2):
            self.assertFalse(self.request("DELETE", "operations").json()["confirmed"])
        with connect() as db:
            audit = db.execute("SELECT * FROM activity ORDER BY id").fetchall()
            self.assertEqual(
                [r["actor_id"] for r in audit],
                [self.staff["director"], self.staff["operations"]],
            )
            self.assertEqual(
                [r["event_type"] for r in audit],
                ["client.delivery_linked", "client.delivery_unlinked"],
            )
            self.assertTrue(all(r["details"] == {"delivery_id": "a"} for r in audit))
            for table in ("orders", "shipments", "outbox", "company_delivery_links020"):
                self.assertFalse(db.execute(f"SELECT FROM {table}").fetchall())
            self.assertEqual(
                db.execute("SELECT data FROM company_sources020").fetchone()["data"],
                {"rows": []},
            )
