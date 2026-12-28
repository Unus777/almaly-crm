"""020 integration. Disposable database, dummy orders and mocked external reads."""

import base64
import hashlib
import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from api.access import connect
from api.sources020 import initialize
from scripts import company, company020, live_sources, pdf020
from scripts.bootstrap020 import bootstrap
from scripts.local import temporary_cluster


def source_data():
    rows = [
        {
            "id": "abc",
            "number": "YM-1",
            "channel": "Яндекс Маркет",
            "driver": "Михаил",
            "market": "delivering",
            "delivery": True,
            "doc": {"name": "ym.pdf", "at": "v1"},
        },
        {"id": "abc2", "number": "YM-2", "channel": "Яндекс Маркет", "delivery": False},
        {
            "id": "c",
            "number": "OZ-1",
            "channel": "Ozon",
            "delivery": True,
            "driver": "Рашад",
        },
        {"id": "e", "number": "DL-1", "channel": "Дилеры", "delivery": True},
        {"id": "f", "number": "F-1", "channel": "Заявки", "delivery": False},
    ]
    return {
        "rows": rows,
        "clients": [
            ["Фирма 1", "", "", "", "Эмиль"],
            ["Фирма 2", "", "", "", "Чингиз"],
            ["Фирма 3", "", "", "", ""],
        ],
        "warehouse": [["1", "2", "3", "4"]],
        "stock": [["1", "2", "3", "4", "5", "6", "7", "8"]],
        "books": {
            "office": [],
            "balashikha": [],
            "tver": [],
            "lyublino": [],
            "yauza": [],
        },
        "tasks": [],
        "sheetsAt": "2026-01-02T00:00:00+00:00",
        "ozonAt": "2026-01-02T00:00:00+00:00",
        "marketAt": "2026-01-02T00:00:00+00:00",
    }


class SourcesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PG", "CRM_", "VAPID"))
        }
        env["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        cls.ids = {}
        with connect() as db:
            initialize(db)
            data = source_data()
            bootstrap(db, data, cluster.home)
            data["finance036"] = {key: {"payout": 6321.88} for key in ("abc", "c")}
            db.execute(
                "INSERT INTO company_sources020(data) VALUES(%s)", (Jsonb(data),)
            )
            db.execute("UPDATE staff SET must_change_password=false")
            for r in db.execute("SELECT id,identity_subject FROM staff"):
                key = r["identity_subject"]
                cls.ids[key] = str(r["id"])
                db.execute(
                    "INSERT INTO api_tokens(digest,staff_id,expires_at) VALUES (%s,%s,now()+interval '1 hour')",
                    (hashlib.sha256(key.encode()).hexdigest(), r["id"]),
                )
        cls.http = cls.enterClassContext(
            TestClient(company.create_app(unified=True), base_url="http://localhost")
        )

    def call(self, role, path="company/board", body=None, code=200):
        res = self.http.request(
            "GET" if body is None else "POST",
            "/api/" + path,
            headers={"Authorization": "Bearer " + role},
            json=body,
        )
        self.assertEqual(res.status_code, code, (role, path, res.status_code))
        return res

    def test_marketplace_money_scoped_to_board(self):
        for role in self.ids:
            data = self.call(role).json()
            self.assertNotIn("finance036", data)
            if role in {"director", "operations", "yunus"}:
                self.assertEqual(
                    [x["economy036"]["payout"] for x in data["rows"] if x["id"] in {"abc", "c"}],
                    [6321.88, 6321.88],
                )
            else:
                self.assertNotIn("6321.88", json.dumps(data))

    def test_isolation(self):
        for url in (
            "/training/profiles",
            "/api/bridge/status",
            "/api/bridge/outbox",
            "/.local/company-020/access/director.txt",
        ):
            self.assertEqual(self.http.get(url).status_code, 404)
        self.assertEqual(self.http.get("/api/company/board").status_code, 401)
        self.assertEqual(
            self.http.post(
                "/api/orders", headers={"Origin": "http://unknown"}
            ).status_code,
            403,
        )
        index = self.http.get("/")
        csp = index.headers["content-security-policy"]
        # Live map: only the pinned MapLibre CDN, OpenFreeMap tiles and OSRM routes are added.
        self.assertIn("connect-src 'self' https://tiles.openfreemap.org https://router.project-osrm.org;", csp)
        self.assertIn("script-src 'self' 'unsafe-inline' https://unpkg.com;", csp)
        for locked in ("default-src 'self';", "object-src 'none';", "base-uri 'none';", "frame-ancestors 'self';", "form-action 'self'"):
            self.assertIn(locked, csp)
        self.assertNotIn("'unsafe-eval'", csp)
        self.assertIn("managers.js", index.text)
        self.assertIn("sources.js", index.text)
        self.assertNotIn("training/enter", self.http.get("/company/workspace.js").text)
        self.assertEqual(self.http.get("/dispatch/").status_code, 200)
        for slug in self.ids:
            data = self.call(slug).json()
            self.assertFalse(data["clients"])
            channels = {r["channel"] for r in data["rows"]}
            if slug in {"director", "operations"}:
                self.assertEqual(len(data["unassigned"]), 1)
                self.assertEqual(len(data["books"]), 5)
                self.assertEqual(len(data["rows"]), 5)
                continue
            self.assertNotIn("unassigned", data)
            if slug in {"coordinator", "office"}:
                self.assertEqual(channels, {"Дилеры", "Заявки"})
            elif slug == "yunus":
                self.assertEqual(channels, {"Ozon", "Яндекс Маркет"})
            elif slug in {"courier", "courier2"}:
                self.assertEqual(
                    [r["id"] for r in data["rows"]],
                    ["c" if slug == "courier" else "abc"],
                )
                self.assertNotIn("market", data["rows"][0])
            else:
                self.assertEqual(channels, set())
            self.assertEqual(
                len(data["books"]),
                int(slug in {"office", "tel", "tver", "yauza", "lyublino"}),
            )
            self.call(slug, "company/managers", code=403)
        for slug, client in (("sales", "Фирма 2"), ("sales2", "Фирма 1")):
            self.assertEqual(
                [r["name"] for r in self.call(slug, "clients").json()], [client]
            )

    def test_pdf_scope_and_content(self):
        blob = b"%PDF-1.6"
        doc = {
            "data": base64.b64encode(blob).decode(),
            "name": "ym.pdf",
            "mime": "application/pdf",
        }
        path = "company/documents/abc"
        with patch.object(live_sources, "document", return_value=doc) as fetch:
            self.call("courier", path, code=404)
            self.call("tel", path, code=404)
            self.call("coordinator", path, code=404)
            fetch.assert_not_called()
            self.assertEqual(self.call("courier2", path).content, blob)
            fetch.assert_called_once_with("YM-1")
            doc["name"] = "changed.pdf"
            self.call("yunus", path, code=502)
            doc.update(name="ym.pdf", data="QQ==")
            self.call("director", path, code=502)

    @staticmethod
    def install_data(data):
        with connect() as db:
            db.execute("UPDATE company_sources020 SET data=%s", (Jsonb(data),))

    def pdf_fixture(self):
        def cleanup():
            with connect() as db:
                db.execute("DELETE FROM company_pdfs020")
            self.install_data(source_data())

        self.addCleanup(cleanup)
        self.enterContext(patch.dict(os.environ, CRM_DOMAIN="test.invalid"))
        fetch = self.enterContext(patch.object(live_sources, "document"))
        self.addCleanup(fetch.assert_not_called)
        return "company/documents/abc"

    def test_pdf_import_and_access(self):
        path = self.pdf_fixture()
        self.call("director", path, code=502)
        blob = b"%PDF-1.6"
        item = {
            "id": "abc",
            "number": "YM-1",
            "doc": {"name": "ym.pdf", "at": "v1"},
            "data": base64.b64encode(blob).decode(),
        }

        def run(*items):
            return subprocess.run(
                [sys.executable, "-m", "scripts.pdf020"],
                input="".join(json.dumps(row) + "\n" for row in items),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

        result = run(item, item)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout), {"stored": 1, "unchanged": 1, "failed": 0}
        )
        bad = run(
            dict(item, id="bad"),
            dict(item, number="bad"),
            dict(item, doc={"name": "bad", "at": "v1"}),
            dict(item, doc={"name": "ym.pdf", "at": "old"}),
            dict(item, data="private"),
            dict(item, data=base64.b64encode(b"%PDF-2").decode()),
        )
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(bad.stderr, "")
        self.assertEqual(
            json.loads(bad.stdout), {"stored": 0, "unchanged": 0, "failed": 6}
        )
        for role in self.ids:
            if role in {"director", "operations", "yunus", "courier2"}:
                res = self.call(role, path)
                self.assertEqual(res.content, blob)
                self.assertEqual(res.headers["cache-control"], "no-store")
            else:
                self.call(role, path, code=404)
        for change in (
            {"number": "new"},
            {"doc": {"name": "other", "at": "v1"}},
            {"doc": {"name": "ym.pdf", "at": "v2"}},
        ):
            data = source_data()
            data["rows"][0].update(change)
            self.install_data(data)
            self.call("director", path, code=502)
        data["rows"][0].pop("doc")
        self.install_data(data)
        self.call("director", path, code=404)

    def test_pdf_sync_version_and_race(self):
        path = self.pdf_fixture()
        data = source_data()
        doc = {
            "name": "ym.pdf",
            "mime": "application/pdf",
            "data": base64.b64encode(b"%PDF-1").decode(),
        }
        with connect() as db:

            def fetch(posting):
                self.assertEqual(posting, "YM-1")
                self.assertEqual(db.info.transaction_status, TransactionStatus.IDLE)
                return doc

            def race(posting):
                data["rows"][0]["doc"]["at"] = "v2"
                self.install_data(data)
                return fetch(posting)

            self.assertEqual(pdf020.sync_missing(db, race)["failed"], 1)
            self.call("director", path, code=502)
            self.assertEqual(pdf020.sync_missing(db, fetch)["stored"], 1)
            self.assertEqual(pdf020.sync_missing(db, self.fail)["stored"], 0)
            self.assertEqual(self.call("courier2", path).content, b"%PDF-1")
            data["rows"][0]["doc"]["at"] = "v3"
            data["rows"][0]["driver"] = "Рашад"
            self.install_data(data)
            self.call("courier2", path, code=404)
            self.call("courier", path, code=502)
            doc["at"] = "v2"
            self.assertEqual(pdf020.sync_missing(db, fetch)["failed"], 1)
            doc.update(at="v3", data=base64.b64encode(b"%PDF-2").decode())
            self.assertEqual(pdf020.sync_missing(db, fetch)["stored"], 1)
            self.assertEqual(self.call("courier", path).content, b"%PDF-2")

    def test_pdf_sync_rotates_only_missing_versions(self):
        self.pdf_fixture()
        data = source_data()
        numbers = [f"YM-{i}" for i in range(12)]
        data["rows"] = [
            dict(data["rows"][0], id=number, number=number) for number in numbers
        ]
        self.install_data(data)
        calls = []

        def fetch(number):
            calls.append(number)
            if number in numbers[:10]:
                raise OSError("unavailable")
            return {
                "name": "ym.pdf",
                "mime": "application/pdf",
                "data": base64.b64encode(b"%PDF-1").decode(),
            }

        with connect() as db, patch.object(pdf020.time, "sleep"):
            self.assertEqual(pdf020.sync_missing(db, fetch)["failed"], 10)
            self.assertEqual(calls, numbers[:10])
            calls.clear()
            self.assertEqual(
                pdf020.sync_missing(db, fetch, limit=4, offset=10),
                {"stored": 2, "unchanged": 0, "failed": 2},
            )
            self.assertEqual(calls, numbers[10:] + numbers[:2])
            calls.clear()
            # Only ten versions remain. An oversized batch must not fetch twice.
            self.assertEqual(
                pdf020.sync_missing(db, fetch, limit=20, offset=29)["failed"], 10
            )
            self.assertEqual(calls, numbers[9:10] + numbers[:9])

    def test_pdf_size_limit(self):
        raw = b"%PDF-" + b"x" * (pdf020.MAX_BYTES - 5)
        doc = {
            "name": "ym.pdf",
            "mime": "application/pdf",
            "data": base64.b64encode(raw).decode(),
        }
        self.assertEqual(len(pdf020.fetched(doc, doc)), pdf020.MAX_BYTES)
        doc["data"] = base64.b64encode(raw + b"x").decode()
        with self.assertRaises(ValueError):
            pdf020.fetched(doc, doc)

    def order(self, slug, channel, code=201, target=None):
        data = {
            "channel": channel,
            "coordinator_id": self.ids[target or slug],
            "items": [
                {
                    "sku": "T",
                    "name": "Тест",
                    "quantity": 2,
                    "unit_price": 50,
                    "unit": "уп",
                }
            ],
        }
        return self.call(slug, "orders", data, code).json()

    def test_director_with_marketplace_duties(self):
        uid = self.ids["yunus"]
        before = self.call("yunus", "company/access").json()
        self.assertEqual(before["channels"], ["Ozon", "Яндекс Маркет"])
        self.assertIn(uid, before["dedicated"])
        with connect() as db:
            db.execute("INSERT INTO staff_roles(staff_id, role) VALUES(%s,'director')", (uid,))
        try:
            access = self.call("yunus", "company/access").json()
            self.assertEqual(access["channels"], [])
            self.assertEqual(access["dedicated"], before["dedicated"])
            self.assertEqual(access["channel_rules"][uid], before["channels"])
            self.assertEqual(self.call("yunus").json()["profile"], "director")
            self.call("yunus", "admin/staff")
            self.order("yunus", "Дилер", target="office")
            self.order("yunus", "Яндекс Маркет")
            self.order("yunus", "Ozon")
            self.order("yunus", "Дилер", 403, target="tel")
            self.order("office", "Ozon", 403, target="yunus")
            self.assertIn(uid, self.call("office", "company/access").json()["dedicated"])
        finally:
            with connect() as db:
                db.execute("DELETE FROM staff_roles WHERE staff_id=%s AND role='director'", (uid,))
        self.assertEqual(self.call("yunus", "company/access").json(), before)
        self.call("yunus", "admin/staff", code=403)

    def test_channel_and_external_write_barrier(self):
        self.order("tel", "Дилер", 403)
        self.order("director", "Яндекс Маркет", 403, "tel")
        self.order("yunus", "Дилер", 403)
        self.order("office", "Ozon", 403)
        self.order("director", "Яндекс Маркет", target="yunus")
        self.order("yunus", "Ozon")
        self.order("tel", "Авито")
        self.order("office", "Дилер")
        self.assertEqual(len(self.call("director").json()["rows"]), 5)
        self.call("director", "bridge/ingest", {}, 404)

    def test_parallel_payment_retry(self):
        order = self.order("yunus", "Яндекс Маркет")
        path = "orders/" + order["id"] + "/payments"
        pay = {"amount": "70.00", "paid_on": "2026-01-01", "method": "наличные"}
        self.call("yunus", path, pay, 422)
        pay.update(idempotency_key=str(uuid4()))

        def run(_):
            return self.call("yunus", path, pay, 201).json()["id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(len(set(pool.map(run, range(2)))), 1)
        self.call("yunus", path, dict(pay, amount="10.00"), 409)
        self.call("yunus", path, dict(pay, idempotency_key=str(uuid4())), 409)
        self.call(
            "yunus", path, dict(pay, amount="30", idempotency_key=str(uuid4())), 201
        )
        with connect() as db:
            row = db.execute(
                "SELECT count(*) n,sum(amount) amount FROM payments WHERE order_id=%s",
                (order["id"],),
            ).fetchone()
            self.assertEqual((row["n"], row["amount"]), (2, 100))

    def test_snapshot_rejects_regression(self):
        data = source_data()
        data["marketAt"] = "2025-01-01T00:00:00+00:00"
        with (
            patch.object(company020, "snapshot", return_value=({}, data)),
            connect() as db,
        ):
            with self.assertRaises(ValueError):
                company020._install(db)
            self.assertEqual(
                db.execute("SELECT data FROM company_sources020").fetchone()["data"],
                source_data(),
            )
        with self.assertRaises(ValueError):
            company020.sync_once()
