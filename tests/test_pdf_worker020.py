"""Remote calls to delivery use one operation and never follow a foreign redirect."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from scripts import pdf_worker020 as worker


class PDFReaderTest(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "delivery.json"
        self.path = path
        self.enterContext(patch.object(worker, "CONFIG", path))
        self.config = {
            "url": "https://script.google.com/macros/s/test/exec",
            "key": "fixture-only",
        }
        self.path.write_text(json.dumps(self.config))

    def test_only_document_read(self):
        with patch.object(
            worker.live_sources, "script", return_value={"result": {"ok": True}}
        ) as send:
            self.assertTrue(worker.reader()("fixture")["ok"])
            send.assert_called_once_with(
                self.config["url"],
                {"action": "get_doc", "posting": "fixture", "key": "fixture-only"},
            )
        for url in (
            "http://script.google.com/macros/s/test/exec",
            worker.live_sources.OZON,
            "https://other.invalid/macros/s/test/exec",
        ):
            self.path.write_text(json.dumps({**self.config, "url": url}))
            with self.assertRaises(ValueError):
                worker.reader()

    def test_disallow_offsite_redirect(self):
        requests = []

        def dispatch(request):
            requests.append(request)
            return httpx.Response(
                302, headers={"Location": "https://other.invalid/file"}
            )

        client = httpx.Client(transport=httpx.MockTransport(dispatch))
        with (
            patch.object(worker.live_sources.httpx, "Client", return_value=client),
            self.assertRaises(ValueError),
        ):
            worker.reader()("fixture")
        self.assertEqual(len(requests), 1)
