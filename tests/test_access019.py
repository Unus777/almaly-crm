"""Synthetic tests for the 019 reader. Never connect to business systems."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts import company_read as app
from scripts import install019
from scripts.access019 import BOOKS, NAMES, project
from tests.test_company_read import ozon, values


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.data = {
            "rows": [
                {
                    "id": "a",
                    "channel": "Ozon",
                    "delivery": True,
                    "driver": "Рашад",
                    "doc": {"name": "f"},
                    "number": "1",
                    "market": "cancelled",
                },
                {
                    "id": "b",
                    "channel": "Дилеры",
                    "delivery": True,
                    "driver": "Михаил",
                    "doc": {"name": "g"},
                    "number": "2",
                },
                {"id": "c", "channel": "Заявки", "driver": "Михаил"},
            ],
            "books": {b: [[b]] for b in BOOKS},
            "warehouse": [["order"]],
            "tasks": [
                ["", "", "", "Марьям / Камила", ""],
                ["", "", "", "Чингиз", ""],
                ["", "", "", "Камила2", ""],
            ],
            "sheetsAt": "a",
            "ozonAt": "b",
        }
        self.client = TestClient(
            app.create_app("boss", staff_tickets={k: "one-" + k for k in NAMES}),
            base_url=app.ORIGIN,
        )
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(app, "view", return_value=self.data))

    def login(self, role):
        r = self.client.get(
            "/enter", headers={"X-Launch": "boss" if role == "owner" else "one-" + role}
        )
        return {"Authorization": "Bearer " + r.json()["session"]}

    def test_staff_isolation(self):
        for role in NAMES:
            with self.subTest(role=role):
                h = self.login(role)
                self.assertEqual(
                    list(self.client.get("/session", headers=h).json()["profiles"]),
                    [role],
                )
                self.assertEqual(
                    self.client.get("/data", headers=h).json(), project(self.data, role)
                )
                for other in (
                    "owner",
                    "director" if role != "director" else "operations",
                ):
                    self.assertEqual(
                        self.client.get(
                            "/data?profile=" + other, headers=h
                        ).status_code,
                        403,
                    )
                self.assertEqual(self.client.post("/data", headers=h).status_code, 405)
                self.assertEqual(
                    self.client.get(
                        "/enter", headers={"X-Launch": "one-" + role}
                    ).status_code,
                    401,
                )

    def test_owner_preview(self):
        h = self.login("owner")
        for role in NAMES:
            self.assertEqual(
                self.client.get("/data?profile=" + role, headers=h).json(),
                project(self.data, role),
            )
        self.assertEqual(
            self.client.get("/data?profile=unknown", headers=h).status_code, 403
        )

    def test_documents_and_refresh(self):
        h = self.login("courier")
        with (
            patch.object(app.source, "document") as doc,
            patch.object(app.source, "refresh_ozon") as refresh,
        ):
            self.assertEqual(self.client.get("/pdf/b", headers=h).status_code, 404)
            self.assertEqual(
                self.client.get("/pdf/b?profile=director", headers=h).status_code, 403
            )
            self.assertEqual(self.client.get("/refresh", headers=h).status_code, 403)
            doc.assert_not_called()
            refresh.assert_not_called()

    def test_sessions_independent(self):
        h = self.login("courier")
        h2 = self.login("courier2")
        self.client.get("/lock", headers=h)
        self.assertEqual(self.client.get("/data", headers=h).status_code, 401)
        self.assertEqual(self.client.get("/data", headers=h2).status_code, 200)

    def test_exact_orders(self):
        for role, expected in {
            "courier": "a",
            "courier2": "b",
            "yunus": "a",
            "office": "bc",
            "coordinator": "bc",
            "sales": "",
            "sales2": "",
            "warehouse": "",
            "warehouse2": "",
            "tel": "",
            "operations": "abc",
        }.items():
            data = project(self.data, role)
            self.assertEqual("".join(v["id"] for v in data["rows"]), expected)
        self.assertNotIn("market", project(self.data, "courier")["rows"][0])

    def test_warehouse_tasks_follow_the_named_responsible_employee(self):
        first = ["", "Сборка", "", "Нурид", ""]
        second = ["", "Приёмка", "", "Нусрат", ""]
        self.data["tasks"] = [first, second]
        self.assertEqual(project(self.data, "warehouse")["tasks"], [first])
        self.assertEqual(project(self.data, "warehouse2")["tasks"], [second])

    def test_books_tasks_warehouse(self):
        for role, count in {
            "coordinator": 1,
            "office": 1,
            "sales": 1,
            "sales2": 0,
            "director": 3,
        }.items():
            self.assertEqual(len(project(self.data, role)["tasks"]), count)
        for role, expected in {
            "tel": ["Балашиха"],
            "office": ["Офис"],
            "tver": ["Тверь"],
            "yauza": ["Яуза"],
            "lyublino": ["Люблино"],
            "warehouse": [],
            "coordinator": [],
        }.items():
            self.assertEqual(list(project(self.data, role)["books"]), expected)
        self.assertTrue(project(self.data, "warehouse")["warehouse"])
        self.assertFalse(project(self.data, "warehouse2")["warehouse"])

    def test_interval_and_failure(self):
        auto = app.AutoRefresh()
        with (
            patch.object(app.source, "refresh_ozon", side_effect=[OSError(), 1]) as f,
            patch.object(app.time, "monotonic", return_value=1) as clock,
        ):
            self.assertTrue(auto.run())
            self.assertTrue(auto.error)
            clock.return_value = 900
            self.assertFalse(auto.run())
            clock.return_value = 901
            self.assertTrue(auto.run())
            self.assertFalse(auto.error)
            self.assertEqual(f.call_count, 2)

    def test_clients_and_stock_scoped(self):
        self.data["clients"] = [
            [n, "", "", "", name]
            for n, name in [
                ("one", " Чингиз"),
                ("two", "Эмиль"),
                ("three", "Эмиль 2"),
                ("four", ""),
            ]
        ]
        self.data["stock"] = [
            ["A", "tile", "60x60", "gloss", "private", "12", "hidden", "2"],
            ["B", "tile", "60x120", "gloss", "12", "", "3", ""],
        ]
        for role, expected in {
            "sales": ["one"],
            "sales2": ["two"],
            "coordinator": [],
            "courier": [],
            "director": ["one", "two", "three", "four"],
        }.items():
            h = self.login(role)
            data = self.client.get("/data", headers=h).json()
            self.assertEqual([r[0] for r in data["clients"]], expected)
        for role in ("tver", "warehouse2"):
            result = project(self.data, role)
            self.assertEqual(
                result["stock"], [["A", "tile", "60x60", "gloss", "12", "2"]]
            )
            self.assertFalse(result["clients"])
        self.assertFalse(project(self.data, "warehouse")["stock"])
        self.assertEqual(project(self.data, "operations")["stock"], self.data["stock"])

    def test_read_only_snapshot(self):
        raw = values()
        raw.update(
            month="2026-12",
            versions=dict.fromkeys(install019.SOURCES, "a"),
            clients=[install019.CLIENTS.split("|"), ["A", "", "", "", "Чингиз"]],
            stock=[
                [h.split("|"), ["SKU", "Tile", "60x60", "", "", "", "", "1"]]
                for h in install019.STOCK
            ],
            warehouse=[
                install019.SHIP.split("|"),
                ["today", "A", "hidden", "yes", "yes"],
            ],
            tasks=[install019.TASKS.split("|")],
        )
        for key in BOOKS:
            raw[key] = [
                (install019.OFFICE if key == "office" else install019.CASH).split("|")
            ]
        raw["office"].append(
            ["today", "in", "cat", "method", "20", "20", "", "", "120"]
        )
        out = install019.prepare(raw, {"delivery": [], "portal": []}, ozon())
        self.assertNotIn("hidden", out["warehouse"][0])
        self.assertEqual(len(out["clients"]), 1)
        self.assertEqual(len(out["stock"]), 2)
        with self.assertRaises(ValueError):
            install019.prepare({**raw, "stock": raw["stock"][:1]}, out, ozon())
        self.assertEqual(out["books"]["office"][0][-1], "120")
        unchanged = {"month": raw["month"], "versions": raw["versions"]}
        self.assertEqual(
            install019.prepare(unchanged, out, ozon())["books"], out["books"]
        )
        with self.assertRaises(ValueError):
            install019.prepare({**unchanged, "versions": {}}, out, ozon())
        raw["office"].pop()
        with self.assertRaises(ValueError):
            install019.prepare(raw, out, ozon())
