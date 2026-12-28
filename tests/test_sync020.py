import contextlib
import io
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from scripts import sync020 as sync
from tests.test_company_read import ozon
from tests.test_google020 import fixture


class TestServerReader(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = d
        self.pending = d / "pending.json"
        keys = d / "markets.json"
        keys.write_text("{}")
        self.enterContext(
            patch.multiple(sync, STATE=d, PENDING=self.pending, KEYS=keys)
        )
        self.enterContext(
            patch.object(sync, "connect", return_value=contextlib.nullcontext())
        )
        self.publish = self.enterContext(
            patch.object(sync.company020, "_install", return_value={"rows": 1})
        )
        self.initial = {**ozon(), "asof": datetime.now(UTC).isoformat()}
        for name in sync.FILES:
            (d / name).write_text(json.dumps(self.initial))

    def test_isolated_failures_and_no_raw_messages(self):
        with (
            patch.object(
                sync.live_sources,
                "refresh_ozon",
                side_effect=ValueError("private message"),
            ),
            patch.object(sync.market020, "refresh_market") as market,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            sync.cycle()
        self.assertNotIn("private message", out.getvalue())
        market.assert_called_once()
        self.publish.assert_called_once()
        self.assertEqual(
            self.initial, json.loads((self.state / "ozon.json").read_bytes())
        )

    def test_database_failure_keeps_previous_file(self):
        def replace(path, config):
            sync.live_sources.save_private(
                path / "ozon.json", {**self.initial, "extra": "changed"}
            )

        self.publish.side_effect = ValueError("regression")
        with (
            patch.object(sync.live_sources, "refresh_ozon", side_effect=replace),
            self.assertRaises(ValueError),
        ):
            sync.update("ozon")
        self.assertEqual(
            self.initial, json.loads((self.state / "ozon.json").read_bytes())
        )

    def test_tables_once_and_stale_copy(self):
        raw = fixture()
        self.pending.write_text(json.dumps(raw))
        self.assertEqual(sync.update("sheets"), {"rows": 1})
        self.assertIsNone(sync.update("sheets"))
        self.publish.assert_called_once()
        path = self.state / "sheets.json"
        old = path.read_bytes()
        raw["versions"]["portal"] = "2021-12-01T10:00:00Z"
        self.pending.write_text(json.dumps(raw))
        (self.state / "applied").write_text("1")
        with self.assertRaises(ValueError):
            sync.update("sheets")
        self.assertEqual(old, path.read_bytes())

    def test_missing_recent_order(self):
        previous = {
            "orders": [{"created": datetime.now(UTC).isoformat(), "number": "1"}]
        }
        with self.assertRaises(ValueError):
            sync._orders({"orders": []}, previous)
        with self.assertRaises(ValueError):
            sync._orders({"orders": previous["orders"] * 2}, previous)
        previous["orders"][0]["created"] = "2021-01-01"
        sync._orders({"orders": []}, previous)
