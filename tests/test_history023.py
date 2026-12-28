"""Historical Ozon postings, delivery precedence and rolling-window regression."""

import unittest
from datetime import timedelta
from unittest.mock import patch

from scripts import company_read, company_sheets, ozon_archive023
from tests.test_company_read import ozon, values


class History023(unittest.TestCase):
    def test_merge_prefers_dispatch_and_keeps_marketplace_only_points(self):
        source = company_sheets.reduce_values(values())
        current = ozon()
        for item in current["orders"]:
            item.update(
                address="Тверь, Тестовая улица 1",
                phone="market",
                pt=[35.8, 56.8],
                window="12–15",
            )
        delivery, posting, _ = company_read.compile_view(source, current)["rows"]
        self.assertEqual(
            (delivery["address"], delivery["phone"], delivery["pt"]),
            ("A", "P", [37.3, 55.6]),
        )
        for key in ("address", "pt", "phone", "window"):
            self.assertEqual(posting[key], current["orders"][1][key])
        self.assertFalse(posting.get("delivery"))
        row = source["delivery"][0] = list(source["delivery"][0])
        row[7] = row[10] = row[11] = ""
        delivery = company_read.compile_view(source, current)["rows"][0]
        self.assertIsNone(delivery["pt"])  # driver address differs
        self.assertEqual(delivery["phone"], "market")
        row[6] = " "
        delivery = company_read.compile_view(source, current)["rows"][0]
        self.assertEqual(delivery["pt"], [35.8, 56.8])
        self.assertEqual(delivery["address"], "Тверь, Тестовая улица 1")

    def test_window_rollover_does_not_duplicate_or_drop_deliveries(self):
        previous = ozon()
        previous["orders"][0].update(address="old", phone="old", pt=[1, 2], name="old")
        current = ozon()
        current["orders"].pop(0)
        old = {
            "posting_number": "003",
            "status": "cancelled",
            "customer": {"name": "private"},
        }
        with patch("scripts.live_sources.ozon", return_value=[old]) as fetch:
            ozon_archive023.supplement(current, previous, {})
            self.assertEqual(fetch.call_count, 4)
            for call in fetch.call_args_list:
                self.assertLessEqual(
                    call.kwargs["to"] - call.kwargs["since"], timedelta(days=90)
                )
            self.assertEqual(
                {row["number"] for row in current["history"]}, {"001", "003"}
            )
            for row in current["history"]:
                self.assertEqual(set(row), {"number", "created", "status", "items"})
            source = company_sheets.reduce_values(values())
            source["delivery"][0] = list(source["delivery"][0])
            source["delivery"][0][-1] = ""
            board = company_read.compile_view(source, current)
            self.assertEqual(board["matches"], 1)
            self.assertEqual(
                [r["number"] for r in board["rows"] if r["channel"] == "Ozon"],
                ["001", "002", "003"],
            )
            self.assertEqual(board["rows"][0]["address"], "A")
            self.assertEqual(
                board["rows"][0]["id"], company_read.identifier("Ozon", "001")
            )
            self.assertFalse(board["rows"][2]["active"])
            latest = ozon()
            ozon_archive023.supplement(latest, current, {})
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual([r["number"] for r in latest["history"]], ["003"])

    def test_unavailable_history_does_not_hide_recent_or_older_orders(self):
        previous = ozon()
        previous["history"] = [{"number": "003", "status": "cancelled"}]
        current = ozon()
        with patch(
            "scripts.live_sources.ozon", side_effect=ValueError("test")
        ) as fetch:
            ozon_archive023.supplement(current, previous, {})
            self.assertEqual(len(current["orders"]), 2)
            self.assertEqual(current["history"][0]["number"], "003")
            self.assertFalse(current["history_since"])
            ozon_archive023.supplement(ozon(), current, {})
            fetch.assert_called_once()
