import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import economy036 as unit
from scripts import live_sources
from scripts import ozon_accrual036 as ozon
from scripts import yandex_accrual036 as yandex


class Money(TestCase):
    def setUp(self):
        self.items = [
            {"offer": "VHP600123", "qty": 2, "price": "4280"},
            {"offer": "VHP612390", "qty": 1, "price": "4530"},
        ]
        self.raw = {"number": "12-33-1", "items": self.items, "status": "delivered"}
        self.r = {
            "id": "K",
            "number": self.raw["number"],
            "channel": "Ozon",
            "items": self.items,
            "active": False,
            "market": "delivered",
            "unit024": [["4280", 51], ["4530", 51]],
            "trip024": {"amount": "3200", "pay": "2700"},
        }

    def test_multi_sku_single_charge_and_missing_trip(self):
        r = unit.calculate(self.r, self.raw, {}, {})
        self.assertEqual((r["area"], r["sales"], r["cost"]), (5.04, 13090, 4716))
        self.assertEqual(r["status"], "estimate")
        self.assertEqual(r["payout"], round(13090 * (1 - 0.51 - 0.0124) - 20, 2))
        self.assertEqual(r["deliveryCost"], 2700)
        self.assertIsNone(r["profit"])
        self.assertIsNone(r["deliveryIncome"])
        self.assertEqual(
            r["net"],
            round(
                13090 * (1 - 0.51 - 0.0124 - 0.038)
                - 20
                - (13090 * (1 - 0.51 - 0.038) - 4716) * 22 / 122,
                2,
            ),
        )

    def test_fact_no_double_subtraction(self):
        fact = {
            "complete": True,
            "sales": 13090,
            "payout": 6100,
            "deliveryIncome": 3000,
            "commission": 6675.9,
            "service": 20,
            "hasAds": False,
            "details": [
                {"label": "Товар", "amount": 13090},
                {"label": "Услуги", "amount": -6990},
            ],
        }
        r = unit.calculate(self.r, self.raw, fact, {})
        self.assertEqual(
            (r["status"], r["payout"], r["deliveryIncome"]), ("actual", 6100, 3000)
        )
        self.assertAlmostEqual(r["profit"], r["net"] + 300 - 4716, places=2)
        self.assertAlmostEqual(r["net"], 6100 - r["vat"] - r["ads"] - 104.72, places=2)

    def test_incomplete_accrual_beats_current_tariff(self):
        self.r["unit024"] = [[4280, None], [4530, None]]
        self.assertEqual(unit.calculate(self.r, self.raw, {}, {})["status"], "missing")
        r = unit.calculate(
            self.r,
            self.raw,
            {"complete": False, "commission": 6000, "service": 20, "sales": 13090},
            {},
        )
        self.assertEqual(r["payout"], round(13090 - 6000 - 20 - 13090 * 0.0124, 2))
        self.assertEqual(r["status"], "estimate")

    def test_ym_does_not_spend_points_twice(self):
        raw = {
            "items": [{"offer": "VHP600123", "qty": 18}],
            "number": "YM-1",
            "status": "delivered",
        }
        pricing = {
            "vatFree": True,
            "sales": 90360,
            "buyer": 44175,
            "subsidy": 46185,
            "prepaid": True,
            "deliveryIncome": 3160,
            "lines": [{}, {}],
        }
        fact = {
            "complete": True,
            "sales": 90360,
            "payout": 40641.19,
            "deliveryIncome": 3160,
            "details": [
                {"label": "Оплата товаров покупателем", "amount": 44175},
                {"label": "Сервисы", "amount": -3533.81},
            ],
        }
        self.r.update(channel="Яндекс Маркет", number="YM-1", items=raw["items"])
        r = unit.calculate(self.r, raw, fact, pricing)
        self.assertEqual(r["status"], "actual")
        self.assertEqual(round(r["payout"] / r["area"], 2), 1254.36)
        self.assertEqual(r["profit"], round(40641.19 + 3160 - 2700 - 18 * 1602, 2))
        p = unit.calculate(self.r, raw, {}, pricing)
        self.assertEqual(p["status"], "estimate")
        self.assertAlmostEqual(p["payout"], 40641.20, delta=0.02)
        self.assertIsNone(p["profit"])
        self.assertEqual(
            unit.calculate(self.r, raw, {}, dict(pricing, subsidy=None))["status"],
            "missing",
        )

    def test_no_guessing_or_private_access(self):
        for state in ("cancelled", "returned", "partially_returned"):
            self.assertEqual(
                unit.calculate(dict(self.r, market=state), self.raw, {}, {})["status"],
                "missing",
            )
        for item in (
            {"offer": "AB123", "qty": 1},
            {"offer": "VHP600123", "name": "60×120", "qty": 1},
            {"offer": "VHP600123", "qty": 0},
        ):
            self.assertIsNone(
                unit.calculate(self.r, dict(self.raw, items=[item]), {}, {})["area"]
            )
        data = {"rows": [self.r]}
        unit.project(data, {"orders": [self.raw]}, {"orders": []})
        self.assertNotIn("economy036", self.r)
        for profile in (
            "director",
            "operations",
            "yunus",
            "warehouse",
            "courier",
            "courier2",
            "office",
            "coordinator",
            "sales",
        ):
            copy = {"rows": [self.r.copy()]}
            unit.expose(copy, profile, data)
            self.assertEqual(
                "economy036" in copy["rows"][0],
                profile in ("director", "operations", "yunus"),
            )

    def test_refresh_fallback_never_overwrites_complete(self):
        raw = {
            self.raw["number"]: {
                "order_number": "12-33",
                "products": [{"sku": 1}, {"sku": 2}],
            }
        }
        src = {"orders": [self.raw]}
        cfg = {"OZON_CLIENT_ID": live_sources.CLIENT, "OZON_API_KEY": "fixture"}
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ozon.json"
        current = {"12-33-1": {"payout": 6100, "complete": True}}
        with (
            patch.object(ozon, "_read_types", return_value={}),
            patch.object(ozon, "load_days", return_value=(current, {"day": {}})) as day,
            patch.object(ozon, "load", return_value={}) as partial,
        ):
            unit.refresh_ozon(src, raw, path, cfg)
            self.assertEqual(partial.call_args.args[1], [])
            self.assertEqual(src["settled036"], current)
            self.assertNotIn("sku", json.dumps(src))
            self.assertEqual(day.call_args.kwargs["limit"], 12)
            path.write_text(json.dumps(src))
            unit.refresh_ozon(src, raw, path, cfg)
            self.assertEqual(day.call_args.kwargs["limit"], 3)

    def test_finance_outage_keeps_logistics(self):
        src = {"orders": [self.raw]}
        old = json.dumps(src)
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ozon.json"
        raw = {
            self.raw["number"]: {
                "order_number": "12-33",
                "products": [{"sku": 1}, {"sku": 2}],
            }
        }
        cfg = {"OZON_CLIENT_ID": live_sources.CLIENT, "OZON_API_KEY": "fixture"}
        with patch.object(ozon, "_read_types", side_effect=TimeoutError()):
            unit.refresh_ozon(src, raw, path, cfg)
        self.assertEqual(src.pop("cache036"), {})
        self.assertEqual(json.dumps(src), old)
        with patch.object(yandex, "load", side_effect=TimeoutError()):
            res = unit.refresh_market(None, {"YM-1": {}})
        self.assertEqual(res["settled036"], {})
        self.assertIn("YM-1", res["prices036"])
