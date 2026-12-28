"""018. Synthetic data only. No DB, Sheets, Ozon or Apps Script connections."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts import company_read as app
from scripts import company_sheets as sheets
from scripts import live_sources as source


def values():
    return {
        "asof": "2025-01-01T10:00:00+00:00",
        "delivery": [
            sheets.DELIVERY.split("|"),
            [
                "01.01.2025",
                "ЦБ1",
                "001",
                "Новый",
                "Test",
                "02.01.2025",
                "A",
                "P",
                "",
                "1 уп. + 2 уп. Вес 1С 20 кг",
                "",
                "",
                "",
                "",
                'private\nOzon: {"customer":"A","unnecessary":"secret"}',
                "",
                "",
                "55,6",
                "37.3",
                "",
                "",
                "ozon_almaly",
            ],
        ],
        "docs": [
            ["posting", "name", "mime", "at"],
            ["001", "file.pdf", "application/pdf", "date"],
        ],
        "portal": [
            sheets.PORTAL.split("|"),
            [
                "001",
                "01.01.2025",
                "new",
                "",
                "A",
                "secret",
                "A",
                "P",
                "hidden",
                "B",
                "delivery",
                "A",
                "wire",
                "",
                "secret",
                "3",
                "10",
                '[{"name":"tile","extra":"secret"}]',
            ],
        ],
    }


def ozon():
    return {
        "asof": "2025-01-01T10:00:00+00:00",
        "orders": [
            {"number": "001", "status": "delivered"},
            {"number": "002", "status": "delivering"},
        ],
    }


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.raw = values()
        self.snapshot = sheets.reduce_values(self.raw)
        self.data = app.compile_view(self.snapshot, ozon())
        self.http = TestClient(app.create_app("once"), base_url=app.ORIGIN)
        self.addCleanup(self.http.close)

    def enter(self):
        token = self.http.get("/enter", headers={"X-Launch": "once"}).json()["session"]
        self.http.headers.update({"Authorization": "Bearer " + token})

    def test_exact_merge_and_privacy(self):
        self.assertNotIn("secret", json.dumps(self.snapshot))
        self.assertNotIn("hidden", json.dumps(self.snapshot))
        self.assertEqual(self.data["matches"], 1)
        self.assertEqual(self.data["conflicts"], 1)
        order, other, request = self.data["rows"]
        self.assertEqual(order["pt"], [37.3, 55.6])
        self.assertEqual(order["day"], "2025-01-02")
        self.assertEqual(order["status"], "Новый")
        self.assertEqual(order["market"], "delivered")
        self.assertEqual(order["packs"], self.raw["delivery"][1][9])
        self.assertNotEqual(order["id"], request["id"])
        self.assertNotIn("doc", other)
        self.assertNotIn("doc", request)

    def test_exclude_other_accounts(self):
        for account in ("ozon_remi", "ria_market", "unknown"):
            self.snapshot["delivery"][0][-1] = account
            self.assertEqual(app.compile_view(self.snapshot, ozon())["matches"], 0)

    def test_access(self):
        for url in ["/data", "/refresh", "/lock", "/session", "/pdf/invalid"]:
            self.assertEqual(self.http.get(url).status_code, 401)
        self.enter()
        self.assertEqual(
            self.http.get("/enter", headers={"X-Launch": "once"}).status_code, 401
        )
        self.assertEqual(self.http.get("/session").status_code, 200)
        with patch.object(app, "view", return_value=self.data):
            r = self.http.get("/data")
            self.assertEqual(r.json(), self.data)
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.assertIn("connect-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(self.http.get("/lock").status_code, 204)
        self.assertEqual(self.http.get("/session").status_code, 401)

    def test_surface(self):
        self.enter()
        for verb in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            self.assertEqual(self.http.request(verb, "/data").status_code, 405)
        for url in [
            "/api/orders",
            "/training/profiles",
            "/docs",
            "/sheets.json",
            "/ozon.json",
            "/.env",
            "/live_sources.py",
            "/enter.html",
        ]:
            self.assertEqual(self.http.get(url).status_code, 404)
        for h in [{"Host": "example.org"}, {"Origin": "http://127.0.0.1:8801"}]:
            self.assertEqual(self.http.get("/session", headers=h).status_code, 403)

    def test_pdf(self):
        self.enter()
        with (
            patch.object(app, "view", return_value=self.data),
            patch.object(source, "document") as doc,
        ):
            key = self.data["rows"][0]["id"]
            self.assertEqual(self.http.get("/pdf/001").status_code, 404)
            doc.assert_not_called()
            for payload, filename, status in [
                (b"%PDF-1.7", "file.pdf", 200),
                (b"<html>", "file.pdf", 502),
                (b"%PDF-", "other.pdf", 502),
                (b"%PDF-" + bytes(8 * 1024 * 1024), "file.pdf", 502),
            ]:
                doc.return_value = {
                    "name": filename,
                    "mime": "application/pdf",
                    "data": base64.b64encode(payload).decode(),
                }
                self.assertEqual(self.http.get("/pdf/" + key).status_code, status)
                doc.assert_called_with("001")

    def test_refresh(self):
        self.enter()
        with (
            patch.object(source, "refresh_ozon") as refresh,
            patch.object(app, "view", return_value=self.data),
        ):
            self.assertEqual(self.http.get("/refresh").status_code, 200)
            self.assertEqual(self.http.get("/refresh").status_code, 429)
            refresh.assert_called_once_with()

    def test_unsafe_actions_refused_before_network(self):
        with patch.object(source.httpx, "Client") as client:
            for action in ("list", "upload_doc", "delete_doc", "assign"):
                with self.assertRaises(ValueError):
                    source.request(
                        "https://script.google.com/macros/s/test/exec",
                        {"action": action, "posting": "001", "key": "test"},
                        {},
                    )
            client.assert_not_called()

    def test_snapshot_replay_and_refuse_corruption(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(source, "PRIVATE", Path(folder)),
        ):
            path = Path(folder) / "sheets.json"
            source.save_private(Path(folder) / "ozon.json", ozon())
            self.assertEqual(sheets.install(self.raw), 3)
            before = path.read_bytes()
            self.assertEqual(sheets.install(self.raw), 3)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.raw["delivery"].append(self.raw["delivery"][1])
            with self.assertRaises(ValueError):
                sheets.install(self.raw)
            self.raw["delivery"][0].reverse()
            with self.assertRaises(ValueError):
                sheets.install(self.raw)
            self.assertEqual(path.read_bytes(), before)

    def test_failed_ozon_preserves_cache(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(source, "PRIVATE", Path(folder)),
            patch.object(source, "ozon", return_value=[]),
        ):
            path = Path(folder) / "ozon.json"
            source.save_private(path, ozon())
            with self.assertRaises(ValueError):
                source.refresh_ozon()
            self.assertEqual(json.loads(path.read_text()), ozon())

    def test_scope_and_pagination(self):
        with (
            patch.object(source, "value", side_effect=[source.CLIENT, "dummy"]),
            patch.object(
                source,
                "request",
                side_effect=[
                    {
                        "postings": [{"posting_number": "001"}],
                        "has_next": True,
                        "cursor": "abc",
                    },
                    {"postings": [{"posting_number": "002"}], "has_next": False},
                ],
            ) as remote,
        ):
            self.assertEqual(len(source.ozon()), 2)
            self.assertEqual(remote.call_count, 2)
            self.assertTrue(
                all(call.args[0] == source.OZON for call in remote.call_args_list)
            )
            self.assertEqual(remote.call_args.args[1]["cursor"], "abc")
        with (
            patch.object(source, "value", return_value="other"),
            patch.object(source, "request") as remote,
        ):
            with self.assertRaises(ValueError):
                source.ozon()
            remote.assert_not_called()
