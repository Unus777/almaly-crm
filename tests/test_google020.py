"""No Google credentials, network connections or snapshots are used in these tests."""

import base64
import json
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from scripts import google020 as google
from scripts import install019
from scripts.access019 import BOOKS
from tests.test_company_read import ozon, values

SCRIPT = {
    "reader_url": "https://script.google.com/macros/s/test/exec",
    "reader_secret": "fixture-only",
}
ECHO = "https://script.googleusercontent.com/macros/echo?user_content_key=test"


def fixture():
    raw = values()
    raw.update(
        month=google._month(datetime.now(UTC)),
        versions=dict.fromkeys(install019.SOURCES, "2024-12-02T08:15:00Z"),
        clients=[install019.CLIENTS.split("|"), ["A", "", "", "", "Чингиз"]],
        warehouse=[install019.SHIP.split("|"), ["", "A", "private", "yes"]],
        tasks=[install019.TASKS.split("|"), ["", "Test"]],
        stock=[
            [h.split("|"), ["SKU", "Tile", size, "", "2", "1"]]
            for h, size in zip(install019.STOCK, ("60x60", "60x120"), strict=True)
        ],
    )
    for k in BOOKS:
        raw[k] = [(install019.OFFICE if k == "office" else install019.CASH).split("|")]
    raw["office"].append(
        ["01.12.2026", "Приход", "x", "y", "10", "10", "", "", "1 234,50"]
    )
    return raw


class GoogleTest(unittest.TestCase):
    def setUp(self):
        self.raw = fixture()
        self.requests = []
        self.replies = []

        def dispatch(request):
            self.requests.append(request)
            if self.replies:
                return self.replies.pop(0)
            return self.api(request)

        client = httpx.Client

        def fake_client(**options):
            return client(transport=httpx.MockTransport(dispatch), **options)

        self.client = self.enterContext(
            patch.object(google.httpx, "Client", side_effect=fake_client)
        )

    def reply(self, raw):
        self.replies.append(httpx.Response(200, json={"ok": True, "raw": raw}))

    def test_content_redirect_and_legacy_dates(self):
        self.replies.append(httpx.Response(302, headers={"Location": ECHO}))
        self.reply(self.raw)
        previous = {
            k: "2024-12-02T11:15:00.000+03:00"
            + (self.raw["month"] if k in BOOKS else "")
            for k in install019.SOURCES
        }
        old = {"versions": previous, "month": self.raw["month"]}
        result = google.refresh(SCRIPT, old, ozon())
        self.client.assert_called_once_with(
            timeout=120, trust_env=False, follow_redirects=False
        )
        post, get = self.requests
        self.assertEqual(post.method, "POST")
        self.assertEqual(
            json.loads(post.content),
            {"action": "snapshot020", "key": SCRIPT["reader_secret"]},
        )
        self.assertEqual((get.method, str(get.url), get.content), ("GET", ECHO, b""))
        self.assertNotIn("authorization", get.headers)
        self.assertEqual(result["books"]["office"][0][-1], "1 234,50")
        self.assertEqual(result["clients"][0][-1], "Чингиз")
        self.assertEqual(result["delivery"][0][2], "001")
        for private in ("secret", "hidden", "private", "fixture-only"):
            self.assertNotIn(private, json.dumps(result))

    def test_reject_unsafe_reader_and_redirect(self):
        with self.assertRaises(ValueError):
            google.refresh(
                {**SCRIPT, "reader_url": "https://example.org/exec"}, {}, ozon()
            )
        self.assertFalse(self.requests)
        for status, url in [
            (302, "http://script.googleusercontent.com/macros/echo"),
            (303, ECHO.replace(".com", ".com.example.org")),
            (307, ECHO),
            (302, ECHO + "&key=fixture-only"),
        ]:
            with self.subTest(status=status, url=url):
                self.replies.append(httpx.Response(status, headers={"Location": url}))
                with self.assertRaisesRegex(ValueError, "^google_snapshot_invalid$"):
                    google.refresh(SCRIPT, {}, ozon())
                self.assertEqual(len(self.requests), 1)
                self.requests.clear()

    def test_reject_partial_older_and_inconsistent_snapshots(self):
        old = install019.prepare(self.raw, {"delivery": [], "portal": []}, ozon())
        before = deepcopy(old)
        bad = deepcopy(self.raw)
        bad["versions"]["portal"] = "2024-12-02T08:14:59.999Z"
        cases = [
            bad,
            {**self.raw, "month": "2004-01"},
            {**self.raw, "versions": {}},
            {**self.raw, "delivery": self.raw["delivery"][:1]},
            {**self.raw, "stock": self.raw["stock"][:1]},
            {**self.raw, "tasks": [["renamed"]]},
            {**self.raw, "office": self.raw["office"][:1]},
            {
                **self.raw,
                "versions": dict.fromkeys(install019.SOURCES, "2999-01-01T00:00:00Z"),
            },
        ]
        for i, raw in enumerate(cases):
            with self.subTest(i=i):
                self.reply(raw)
                with self.assertRaises(ValueError):
                    google.refresh(SCRIPT, old, ozon())
                self.assertEqual(old, before)

    def test_moscow_rollover(self):
        self.assertEqual(
            google._month(datetime(2026, 1, 31, 21, tzinfo=UTC)), "2026-02"
        )
        self.assertEqual(google._month(datetime(2027, 2, 1, tzinfo=UTC)), "2026-12")

    def account(self):
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return {
            "ids": {k: k.ljust(36, "_") for k in install019.SOURCES},
            "service_account": {
                "type": "service_account",
                "client_email": "test@example.org",
                "private_key": self.private.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ).decode(),
            },
        }

    def api(self, request):
        if str(request.url) == google.TOKEN:
            self.assertEqual(request.method, "POST")
            jwt = parse_qs(request.content)[b"assertion"][0]
            data, sig = jwt.rsplit(b".", 1)
            self.private.public_key().verify(
                base64.urlsafe_b64decode(sig + b"=="),
                data,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
            claims = json.loads(base64.urlsafe_b64decode(data.split(b".")[1] + b"=="))
            self.assertEqual(
                claims["scope"], "https://www.googleapis.com/auth/spreadsheets.readonly"
            )
            self.assertEqual(claims["aud"], google.TOKEN)
            return httpx.Response(200, json={"access_token": "fake"})
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, "sheets.googleapis.com")
        self.assertEqual(request.headers["authorization"], "Bearer fake")
        sid = request.url.path.split("/")[3]
        key = sid.rstrip("_")
        tabs = google._layout(self.raw["month"])[key]
        if request.url.path.endswith(sid):
            sheets = [
                {"properties": {"title": t[0], "gridProperties": {"rowCount": 100}}}
                for t in tabs
            ]
            return httpx.Response(200, json={"spreadsheetId": sid, "sheets": sheets})
        self.assertEqual(request.url.params["valueRenderOption"], "FORMATTED_VALUE")
        self.assertEqual(request.url.path, f"/v4/spreadsheets/{sid}/values:batchGet")
        ranges = request.url.params.get_list("ranges")
        if key == "delivery":
            self.assertEqual(
                ranges, ["'Доставки'!A1:V100", "'_docs'!A1:A100", "'_docs'!C1:E100"]
            )
        parts = []
        for n, (_, columns, _, skip) in enumerate(tabs):
            rows = self.raw[key]
            if key == "stock":
                rows = rows[n]
            if key == "delivery" and n:
                rows = self.raw["docs"]
            start = 0
            for a, b in columns:
                end = start + ord(b) - ord(a) + 1
                parts.append({"values": [[]] * skip + [row[start:end] for row in rows]})
                start = end
        return httpx.Response(200, json={"spreadsheetId": sid, "valueRanges": parts})

    def test_service_all_workbooks(self):
        result = google.refresh(self.account(), {}, ozon())
        self.assertEqual(len(self.requests), 1 + 11 * 3)
        expected = install019.prepare(self.raw, {"delivery": [], "portal": []}, ozon())
        for key in (
            "delivery",
            "portal",
            "clients",
            "warehouse",
            "docs",
            "stock",
            "books",
            "tasks",
        ):
            self.assertEqual(result[key], expected[key])
        self.assertEqual(set(result["versions"]), install019.SOURCES)

    def test_switch_to_three_cashbooks_and_keep_metadata_private(self):
        config = self.account()
        previous = google.refresh(config, {}, ozon())
        self.requests.clear()
        for k in ("yauza", "lyublino"):
            del config["ids"][k]
        result = google.refresh(config, previous, ozon())
        self.assertEqual(len(self.requests), 1 + 9 * 3)
        self.assertEqual(set(result["versions"]), install019.CURRENT)
        self.assertEqual(set(result["books"]), {"balashikha", "office", "tver"})
        self.assertIn("exchange_versions", result)

    def test_change_reader_preserves_drive_comparison(self):
        self.reply(self.raw)
        first = google.refresh(SCRIPT, {}, ozon())
        second = google.refresh(self.account(), first, ozon())
        self.assertNotEqual(first["versions"], second["versions"])
        self.reply(self.raw)
        third = google.refresh(SCRIPT, second, ozon())
        self.assertEqual(third["versions"], first["versions"])
        self.assertNotIn("google_modified", third)
        self.raw["versions"]["office"] = "2024-12-01T08:15:00Z"
        self.reply(self.raw)
        with self.assertRaises(ValueError):
            google.refresh(SCRIPT, second, ozon())

    def test_service_refuses_custom_token_target_and_redirect(self):
        config = self.account()
        config["service_account"]["token_uri"] = "https://example.org/token"
        with self.assertRaises(ValueError):
            google.refresh(config, {}, ozon())
        self.assertFalse(self.requests)
        config["service_account"]["token_uri"] = google.TOKEN
        self.replies.append(httpx.Response(307, headers={"Location": ECHO}))
        with self.assertRaises(ValueError):
            google.refresh(config, {}, ozon())
        self.assertEqual(len(self.requests), 1)

    def test_reject_invalid_workbook_before_authentication(self):
        config = self.account()
        config["ids"]["tver"] = "../invalid"
        with self.assertRaises(ValueError):
            google.refresh(config, {}, ozon())
        self.assertFalse(self.requests)

    def test_unstable_book(self):
        account = self.account()
        real = self.api

        def changing(request):
            if len(self.requests) == 4:
                self.raw["delivery"][1][2] = "different"
            return real(request)

        self.enterContext(patch.object(self, "api", side_effect=changing))
        with self.assertRaises(ValueError):
            google.refresh(account, {}, ozon())
        self.assertEqual(len(self.requests), 4)
