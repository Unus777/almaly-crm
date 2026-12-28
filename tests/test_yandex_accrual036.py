"""Synthetic DBS orders, no network or private snapshots."""

import unittest

import httpx

from scripts import market020
from scripts.yandex_accrual036 import load, price_data


def money(value):
    return {"value": value, "currencyId": "RUR"}


def order(oid=100):
    goods = {"payment": money(6400), "cashback": money(100), "subsidy": money(1500)}
    return {
        "orderId": oid,
        "campaignId": market020.CAMPAIGN,
        "programType": "DBS",
        "paymentType": "PREPAID",
        "status": "DELIVERED",
        "buyer": {"name": "hidden"},
        "prices": {**goods, "delivery": {"payment": money(450), "subsidy": money(50)}},
        "items": [
            {
                "offerId": "VHP600813",
                "count": 2,
                "prices": goods,
                "subsidies": [{"amount": 1500}],
                "offerName": "hidden",
            }
        ],
    }


def stat(oid=100):
    return {
        "id": oid,
        "status": "DELIVERED",
        "currency": "RUR",
        "paymentType": "PREPAID",
        "items": [
            {
                "shopSku": "VHP600813",
                "count": 2,
                "prices": [
                    {"type": "BUYER", "total": 6400, "costPerItem": 3200},
                    {"type": "CASHBACK", "total": 100},
                    {"type": "MARKETPLACE", "total": 1500},
                ],
            },
            {
                "offerName": "Доставка",
                "count": 1,
                "prices": [
                    {"type": "BUYER", "total": 450},
                    {"type": "MARKETPLACE", "total": 50},
                ],
            },
        ],
        "commissions": [
            {"type": "FEE", "actual": 3900.22},
            {"type": "AGENCY", "actual": 0.12},
            {"type": "PAYMENT_TRANSFER", "actual": 220},
            {"type": "AUCTION_PROMOTION", "actual": 120},
            {"type": "FEE", "actual": -0.02},
        ],
        "subsidies": [
            {"type": "SUBSIDY", "operationType": "ACCRUAL", "amount": 1500},
            {"type": "YANDEX_CASHBACK", "operationType": "ACCRUAL", "amount": 100},
            {"type": "DELIVERY", "operationType": "ACCRUAL", "amount": 50},
        ],
        "payments": [{"source": "BUYER", "type": "PAYMENT", "total": 6850}],
    }


class YandexAccrual(unittest.TestCase):
    def test_line_totals_are_not_unit_prices_or_extra_subsidies(self):
        self.assertEqual(
            price_data(order()),
            {
                "sales": 8000,
                "buyer": 6400,
                "vatFree": False,
                "subsidy": 1600,
                "deliveryIncome": 500,
                "prepaid": True,
                "lines": [{"offer": "VHP600813", "qty": 2, "sales": 8000}],
            },
        )

    def test_missing_amounts_and_currency_do_not_become_zero(self):
        self.assertEqual(
            price_data({}),
            {
                "sales": None,
                "buyer": None,
                "vatFree": False,
                "subsidy": None,
                "deliveryIncome": None,
                "prepaid": None,
                "lines": [],
            },
        )
        for value in (True, -3, float("inf"), "bad", None):
            raw = order()
            raw["prices"]["payment"]["value"] = value
            self.assertIsNone(price_data(raw)["sales"])
        raw = order()
        raw["prices"]["payment"]["currencyId"] = "KZT"
        self.assertIsNone(price_data(raw)["sales"])
        self.assertIsNone(price_data(order() | {"paymentType": "UNKNOWN"})["prepaid"])

    def test_multi_item_no_order_total_and_free_delivery(self):
        raw = order()
        raw.update(prices={"delivery": {"payment": money(0)}}, paymentType="POSTPAID")
        raw["items"].append(
            {
                "offerId": "VHP612887",
                "count": 4,
                "prices": {"payment": money(8500.10), "cashback": None},
            }
        )
        p = price_data(raw)
        self.assertEqual(
            (p["sales"], p["deliveryIncome"], p["prepaid"]), (16500.10, 0, False)
        )
        self.assertEqual(p["lines"][1]["sales"], 8500.10)
        self.assertEqual((p["buyer"], p["subsidy"]), (14900.10, 1600))

    def test_vat_and_discount_require_confirmation(self):
        raw = order()
        raw["items"][0]["vat"] = "NO_VAT"
        self.assertTrue(price_data(raw)["vatFree"])
        raw["items"].append({"offerId": "B", "count": 1, "vat": "VAT_20"})
        self.assertFalse(price_data(raw)["vatFree"])
        self.assertIsNone(price_data({"prices": {"payment": money(1200)}})["subsidy"])
        raw = order()
        raw["prices"]["payment"] = money(6300)
        self.assertIsNone(price_data(raw)["buyer"])
        self.assertIsNone(price_data(raw)["subsidy"])

    def fetch(self, data, raw=None):
        def fake(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(
                request.url.path, f"/v2/campaigns/{market020.CAMPAIGN}/stats/orders"
            )
            self.assertEqual(request.content, b'{"orders":[100]}')
            return httpx.Response(
                200, json={"status": "OK", "result": {"orders": [data]}}
            )

        with httpx.Client(
            base_url=market020.HOST, transport=httpx.MockTransport(fake)
        ) as client:
            return load(client, [raw or order()])

    def test_signed_charges_once_without_delivery(self):
        p = self.fetch(stat())["YM-100"]
        self.assertTrue(p["complete"])
        self.assertTrue(p["hasAds"])
        # 6400 cash, not 8000. Market points already offset actual fees.
        self.assertEqual(
            (p["sales"], p["deliveryIncome"], p["payout"]), (8000, 450, 2159.68)
        )
        self.assertAlmostEqual(sum(x["amount"] for x in p["details"]), p["payout"])
        self.assertNotIn("hidden", str(p))

    def test_points_are_not_cash_and_reduced_placement_is_charged_once(self):
        raw = order()
        raw["prices"] = {
            "payment": money(44175),
            "subsidy": money(46185),
            "delivery": {"payment": money(3160)},
        }
        raw["items"] = [
            {
                "offerId": "A",
                "count": 3,
                "vat": "NO_VAT",
                "prices": {"payment": money(7365), "subsidy": money(7695)},
            },
            {
                "offerId": "B",
                "count": 15,
                "vat": "NO_VAT",
                "prices": {"payment": money(36810), "subsidy": money(38490)},
            },
        ]
        price = price_data(raw)
        self.assertEqual(
            (price["buyer"], price["subsidy"], price["sales"], price["vatFree"]),
            (44175, 46185, 90360, True),
        )
        data = stat()
        data["payments"] = [
            {"type": "PAYMENT", "source": "BUYER", "total": n}
            for n in (7365, 36810, 3160)
        ]
        data["items"] = [
            {
                "shopSku": "A",
                "count": 3,
                "prices": [
                    {"type": "MARKETPLACE", "total": 7695},
                    {"type": "BUYER", "total": 7365},
                ],
            },
            {
                "shopSku": "B",
                "count": 15,
                "prices": [
                    {"type": "MARKETPLACE", "total": 38490},
                    {"type": "BUYER", "total": 36810},
                ],
            },
            {
                "offerName": "Доставка и подъем",
                "shopSku": "D1",
                "count": 1,
                "prices": [{"type": "BUYER", "total": 3160}],
            },
        ]
        data["subsidies"] = [
            {"operationType": "ACCRUAL", "type": "SUBSIDY", "amount": n}
            for n in (7695, 38490)
        ]
        data["commissions"] = [
            {"type": "AGENCY", "actual": 0.36},
            {"type": "PAYMENT_TRANSFER", "actual": 3086.16},
            {"type": "FEE", "actual": 447.29},
        ]
        actual = self.fetch(data, raw)["YM-100"]
        self.assertEqual(
            (actual["payout"], actual["sales"], actual["deliveryIncome"]),
            (40641.19, 90360, 3160),
        )
        self.assertAlmostEqual(sum(x["amount"] for x in actual["details"]), 40641.19)
        self.assertFalse(actual["hasAds"])

    def test_only_one_cash_matched_delivery_service(self):
        data = stat()
        service = data["items"][1]
        service.update(offerName="Доставка КГТ без подъёма", shopSku="D2")
        self.assertEqual(self.fetch(data)["YM-100"]["deliveryIncome"], 450)
        raw = order()
        raw["prices"]["delivery"] = {"payment": money(500)}
        self.assertEqual(self.fetch(data, raw), {})
        raw["prices"].pop("delivery")
        self.assertEqual(self.fetch(data, raw), {})
        data["items"].append(service)
        self.assertEqual(self.fetch(data), {})

    def test_reject_incomplete_or_stale_stats(self):
        for patch in (
            {"commissions": []},
            {"status": "PROCESSING"},
            {"status": "DELIVERY", "commissions": [{"type": "AGENCY", "actual": 0.36}]},
            {"payments": []},
            {"currency": "UAH"},
            {"fake": True},
            {"payments": [{"type": "REFUND", "total": 10}]},
            {"commissions": [{"type": "FEE", "actual": "bad"}]},
        ):
            result = self.fetch(stat() | patch).get("YM-100", {})
            self.assertFalse(result.get("complete"))
            self.assertIsNone(result.get("payout"))
        row = stat()
        row["items"][0]["count"] = 1
        self.assertFalse(self.fetch(row).get("YM-100", {}).get("complete"))

    def test_unrelated_orders_ignored_and_stats_fail_softly(self):
        self.assertEqual(self.fetch(stat(101)), {})

        def denied(req):
            return httpx.Response(403)

        with httpx.Client(
            base_url=market020.HOST, transport=httpx.MockTransport(denied)
        ) as cli:
            self.assertEqual(load(cli, [order()]), {})
            self.assertEqual(load(cli, [order() | {"campaignId": 10}]), {})

    def test_stats_pages_and_repeated_order_never_double_accrue(self):
        def fake(request):
            cursor = request.url.params.get("pageToken")
            page = {"orders": [stat(100)]}
            if not cursor:
                page["paging"] = {"nextPageToken": "more"}
            else:
                self.assertEqual(cursor, "more")
                page["orders"].append(stat(101))
            return httpx.Response(200, json={"result": page})

        with httpx.Client(
            base_url=market020.HOST, transport=httpx.MockTransport(fake)
        ) as cli:
            actual = load(cli, [order(100), order(101)])
            self.assertEqual(set(actual), {"YM-101"})
            self.assertEqual(load(cli, [order(100), order(100)]), {})

    def test_postpaid_does_not_invent_market_transfer(self):
        raw = order() | {"paymentType": "POSTPAID"}
        data = stat() | {
            "paymentType": "POSTPAID",
            "payments": [],
            "commissions": [{"type": "FEE", "actual": 3200}],
        }
        self.assertEqual(self.fetch(data, raw)["YM-100"]["payout"], 3200)

    def test_prepaid_fails_closed_when_transfer_is_not_confirmed(self):
        data = stat()
        data["commissions"] = [{"type": "FEE", "actual": 300}]
        self.assertFalse(self.fetch(data))
        data = stat()
        data["payments"][0]["total"] = 6400
        self.assertFalse(self.fetch(data))
        data = stat()
        data["subsidies"][0]["operationType"] = "DEDUCTION"
        self.assertFalse(self.fetch(data))
