"""Synthetic requests only. No database or external clients."""

import asyncio
import json
import os
import stat
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from scripts import inbox020 as inbox

ENROLL = "/service/enroll020"
SHEETS = "/service/sheets020"
PIN = "ab" * 16
SECRET = "dummy-private-upload-credential"
IDS = {k: "synthetic-" + k for k in inbox.SOURCES}


def headers(token):
    return {"Authorization": "Bearer " + token}


def snapshot():
    raw = {k: [["Заголовок"]] for k in inbox.SOURCES}
    raw.update(
        month="2026-12",
        versions=dict.fromkeys(inbox.SOURCES, "2026-12-01T10:00:00Z"),
        docs=[["doc"]],
        stock=[[["a"]], [["b"]]],
    )
    return raw


class InboxTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(inbox, "INBOX", self.root))
        self.client = self.enterContext(TestClient(inbox.app))
        self.config = self.root / "config.json"
        self.config.write_text(
            json.dumps({"ids": IDS, "secret": SECRET, "extra": "private"})
        )
        self.pin = self.root / "pin"
        self.pin.write_text(PIN + "\n")
        self.pending = self.root / "pending.json"

    def denied(self, res, code):
        self.assertEqual(res.status_code, code)
        self.assertEqual(res.json(), {"ok": False})
        self.assertIn("no-store", res.headers["cache-control"])

    def test_one_success_under_contention(self):
        def claim(_):
            return self.client.post(ENROLL, headers=headers(PIN), json={})

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(claim, range(16)))
        success = [r for r in results if r.status_code == 200]
        self.assertEqual(len(success), 1)
        self.assertEqual(success[0].json(), {"ids": IDS, "secret": SECRET})
        self.assertIn("no-store", success[0].headers["cache-control"])
        self.assertFalse(self.pin.exists())
        self.denied(claim(None), 401)

    def test_expired_wrong_and_incomplete_enrollment(self):
        for token in ("bad", "cc" * 16, SECRET):
            self.denied(self.client.post(ENROLL, headers=headers(token), json={}), 401)
        self.denied(
            self.client.post(ENROLL, headers=headers(PIN), json={"data": PIN}), 400
        )
        for age in (1801, -60):
            stamp = time.time() - age
            os.utime(self.pin, (stamp, stamp))
            self.denied(self.client.post(ENROLL, headers=headers(PIN), json={}), 401)
        self.pin.touch()
        self.config.write_text("invalid")
        self.denied(self.client.post(ENROLL, headers=headers(PIN), json={}), 503)
        self.assertTrue(self.pin.exists())

    def test_authentication_and_malformed_payload(self):
        self.assertEqual(self.client.get("/docs").status_code, 404)
        for auth in (
            {},
            headers(PIN),
            headers("oops"),
            list(headers(SECRET).items()) * 2,
        ):
            self.denied(self.client.post(SHEETS, headers=auth, json=snapshot()), 401)
        for body in (b"", b"\xff", b'{"a":1,"a":2}', b'{"test":NaN}'):
            self.denied(
                self.client.post(SHEETS, headers=headers(SECRET), content=body), 400
            )
        raw = snapshot()
        for bad in (
            [],
            {},
            dict(raw, versions={}),
            dict(raw, stock=[[]]),
            dict(raw, docs=[]),
            dict(raw, month="2026-14"),
            dict(raw, secret=SECRET),
        ):
            self.denied(
                self.client.post(SHEETS, headers=headers(SECRET), json=bad), 422
            )
        self.assertFalse(self.pending.exists())

    def test_replacement_is_atomic_and_private(self):
        raw = snapshot()

        def upload():
            return self.client.post(SHEETS, headers=headers(SECRET), json=raw)

        self.assertEqual(upload().status_code, 202)
        self.assertEqual(stat.S_IMODE(self.pending.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.pending.read_bytes()), raw)
        raw["clients"].append(["новая строка"])
        raw["versions"]["clients"] = "2026-12-01T11:00:00Z"
        before = self.pending.read_bytes()
        with patch.object(inbox.os, "replace", side_effect=OSError(SECRET)):
            self.denied(upload(), 503)
        self.assertEqual(self.pending.read_bytes(), before)
        self.assertEqual(
            set(self.root.iterdir()), {self.config, self.pin, self.pending}
        )
        self.assertEqual(upload().status_code, 202)
        self.assertEqual(json.loads(self.pending.read_bytes()), raw)

    def test_content_length_boundary(self):
        self.assertEqual(inbox.MAX_BYTES, 19_999_999)
        body = json.dumps(snapshot()).encode().ljust(inbox.MAX_BYTES)
        res = self.client.post(SHEETS, headers=headers(SECRET), content=body)
        self.assertEqual(res.status_code, 202)
        self.assertEqual(self.pending.stat().st_size, inbox.MAX_BYTES)
        self.denied(
            self.client.post(SHEETS, headers=headers(SECRET), content=body + b" "), 413
        )
        self.assertEqual(self.pending.stat().st_size, inbox.MAX_BYTES)

    def test_chunked_timeout_and_busy(self):
        async def run():
            async def chunks(delay=0):
                yield b"12345"
                await asyncio.sleep(delay)
                yield b"6789"

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=inbox.app),
                base_url="http://test",
                headers=headers(SECRET),
            ) as client:
                with patch.object(inbox, "MAX_BYTES", 8):
                    self.denied(await client.post(SHEETS, content=chunks()), 413)
                with patch.object(inbox, "TIMEOUT", 0.01):
                    self.denied(await client.post(SHEETS, content=chunks(1)), 408)
                with inbox.UPLOADS:
                    self.denied(await client.post(SHEETS, json=snapshot()), 429)

        asyncio.run(run())
        self.assertFalse(self.pending.exists())
