"""Synthetic Ozon snapshots only. No account keys, networks or external orders."""

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from scripts import live_sources as source


def posting(number="100-001-1", status="delivering", **extra):
    return {"posting_number": number, "status": status, **extra}


def shipping():
    return {
        "customer": {
            "name": "Получатель",
            "address": {
                "city": "Тверь",
                "address_tail": "Тестовая ул., 8",
                "longitude": "35,9",
                "latitude": 56.8,
                "comment": "private-comment",
            },
        },
        "addressee": {"phone": "+7 (999) 000-00-01", "pin": "private-pin"},
        "analytics_data": {
            "delivery_date_begin": "2026-12-25T21:15:00Z",
            "delivery_date_end": "2026-12-26T04:30:00+03:00",
        },
    }


class Ozon023Test(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = {"OZON_CLIENT_ID": source.CLIENT, "OZON_API_KEY": "fixture-only"}
        self.call = self.enterContext(patch.object(source, "request"))

    def refresh(self, rows, *details):
        self.call.side_effect = [{"postings": rows, "has_next": False}, *details]
        self.assertEqual(source.refresh_ozon(self.directory, self.config), len(rows))
        saved = (self.directory / "ozon.json").read_text()
        self.assertNotIn("private-", saved)
        return json.loads(saved)["orders"]

    def test_complete_list_needs_no_details(self):
        full = shipping()
        full["customer"]["address"]["address_tail"] = "г. Тверь, Тестовая ул., 8"
        (row,) = self.refresh([posting(**full)])
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(row["address"], "г. Тверь, Тестовая ул., 8")
        self.assertEqual(row["name"], "Получатель")
        self.assertEqual(row["phone"], "+79990000001")
        self.assertEqual(row["pt"], [35.9, 56.8])
        self.assertEqual(row["window"], "26.12.2026, 00:15 — 26.12.2026, 04:30")

    def test_details_for_exact_active_posting(self):
        (row,) = self.refresh(
            [
                posting(
                    customer={"name": "Из списка"},
                    products=[{"name": "Товар", "quantity": 3}],
                )
            ],
            {"result": posting(**shipping())},
        )
        self.assertEqual(self.call.call_count, 2)
        url, body, headers = self.call.call_args.args
        self.assertEqual(url, "https://api-seller.ozon.ru/v3/posting/fbs/get")
        self.assertEqual(
            body, {"posting_number": row["number"], "with": {"analytics_data": True}}
        )
        self.assertEqual(headers["Client-Id"], source.CLIENT)
        self.assertEqual(row["name"], "Из списка")
        self.assertEqual(row["address"], "Тверь, Тестовая ул., 8")
        self.assertEqual(row["pt"], [35.9, 56.8])
        self.assertEqual(row["phone"], "+79990000001")
        self.assertEqual(row["items"][0]["qty"], 3)

    def test_failures_keep_current_list_and_never_cross_postings(self):
        detail = shipping()
        rows = [
            posting(str(i), customer={"address": {"address": "Адрес " + str(i)}})
            for i in range(5)
        ]
        saved = self.refresh(
            rows,
            {"result": posting("99", **detail)},
            httpx.ReadTimeout("timeout"),
            {"result": None},
            {"result": posting("3", status="cancelled", **detail)},
            {"result": posting("4", **detail)},
        )
        for i, row in enumerate(saved[:4]):
            self.assertEqual(row["address"], "Адрес " + str(i))
            self.assertFalse(row["phone"])
            self.assertIsNone(row["pt"])
        self.assertEqual(saved[4]["phone"], "+79990000001")

    def test_masked_contacts_do_not_survive_refresh_or_trigger_archived_lookup(self):
        self.refresh([posting(**shipping())])
        self.call.reset_mock()
        saved = self.refresh(
            [
                posting(
                    status="delivered",
                    customer={
                        "name": "И***",
                        "phone": "+7 (***) 000-00-01",
                        "address": {"address_tail": "***"},
                    },
                ),
                posting("2", status="cancelled"),
                posting("3", substatus="posting_conditionally_delivered"),
            ]
        )
        self.assertEqual(self.call.call_count, 1)
        for row in saved:
            for k in ("name", "phone", "address", "pt"):
                self.assertFalse(row[k])

    def test_limit_and_rate_limit_keep_all_page_rows(self):
        rows = [posting(str(i)) for i in range(20)]
        with patch.object(source, "DETAIL_LIMIT", 2):
            self.refresh(rows, {}, {})
        self.assertEqual(self.call.call_count, 3)
        self.call.reset_mock()
        self.refresh(
            rows,
            httpx.HTTPStatusError(
                "limit",
                request=httpx.Request("POST", source.OZON_GET),
                response=httpx.Response(429),
            ),
        )
        self.assertEqual(self.call.call_count, 2)
        self.call.reset_mock()
        with patch.object(
            source.time, "monotonic", side_effect=[0, source.DETAIL_SECONDS + 1]
        ):
            self.refresh(rows)
        self.assertEqual(self.call.call_count, 1)

    def test_different_seller_is_rejected_before_fetch(self):
        self.config["OZON_CLIENT_ID"] = "not-selected"
        with self.assertRaises(ValueError):
            source.refresh_ozon(self.directory, self.config)
        self.call.assert_not_called()

    def test_explicit_archive_window_and_network_free_projection(self):
        end = datetime(2026, 8, 1, tzinfo=source.MOSCOW)
        start = end - timedelta(days=90)
        self.call.return_value = {
            "postings": [posting(status="delivered", **shipping())]
        }
        (raw,) = source.ozon(self.config, since=start, to=end)
        self.assertEqual(
            self.call.call_args.args[1]["filter"],
            {
                "since": start.astimezone(UTC).isoformat(),
                "to": end.astimezone(UTC).isoformat(),
            },
        )
        self.call.reset_mock()
        order = source.order_ozon(raw)
        self.assertEqual(order["address"], "Тверь, Тестовая ул., 8")
        self.assertEqual(order["status"], "delivered")
        self.assertNotIn("private-", json.dumps(order))
        self.call.assert_not_called()

    def test_invalid_archive_windows_do_not_fetch(self):
        end = datetime(2026, 8, 1, tzinfo=UTC)
        start = end - timedelta(days=90)
        for since, to in (
            (None, end),
            (start, None),
            (end, start),
            (end, end),
            (start.replace(tzinfo=None), end),
            (start, end + timedelta(seconds=1)),
        ):
            with self.assertRaises(ValueError):
                source.ozon(self.config, since=since, to=to)
        self.call.assert_not_called()
