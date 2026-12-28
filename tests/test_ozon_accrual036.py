import json
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import httpx

from scripts.ozon_accrual036 import load, load_days

TYPES = [
    {"id": 1, "name": "SaleAmount", "description": "Реализация товара"},
    {"id": 2, "name": "SaleCommission", "description": "Комиссия за продажу"},
    {
        "id": 3,
        "name": "RfbsBuyerDelivery",
        "description": "Перечисление за доставку от покупателя",
    },
    {"id": 4, "name": "RfbsServiceFee", "description": "Сервисный сбор"},
    {"id": 5, "name": "Acquiring", "description": "Эквайринг"},
    {"id": 6, "name": "PayPerClick", "description": "Оплата за клик"},
    {"id": 7, "name": "ClientReturn", "description": "Возврат товара"},
    {"id": 41, "name": "PayPerOrder", "description": "Оплата за заказ"},
]


def order(num="1000-0010-1", **changes):
    return {
        "number": num,
        "status": "delivered",
        "items": [{"offer": "VHP600000", "qty": 10, "price": "3790"}],
        **changes,
    }


def charge(kind, amount, qty=10, sku=500):
    return {
        "type_id": kind,
        "sku": sku,
        "quantity": qty,
        "accrual_date": "2026-08-27",
        "accrued": {"amount": str(amount), "currency": "RUB"},
        "seller_price": {"amount": "3790", "currency": "RUB"},
    }


def packet(*charges, num="1000-0010-1"):
    return {"posting_number": num, "accruals": list(charges)}


sale = charge(1, 37900)
commission = charge(2, -17813)


class OzonAccrual(unittest.TestCase):
    def run_load(self, packets, orders=None, types=TYPES):
        requests = []

        def responder(request):
            self.assertEqual(request.method, "POST")
            body = json.loads(request.content)
            if request.url.path == "/v1/finance/accrual/types":
                self.assertEqual(body, {})
                return httpx.Response(200, json={"accrual_types": types})
            self.assertEqual(request.url.path, "/v1/finance/accrual/postings")
            self.assertEqual(body.keys(), {"posting_numbers"})
            batch = body["posting_numbers"]
            requests.append(batch)
            self.assertTrue(1 <= len(batch) <= 200)
            if callable(packets):
                return packets(batch)
            return httpx.Response(200, json={"posting_accruals": packets})

        with httpx.Client(
            base_url="https://ozon.invalid", transport=httpx.MockTransport(responder)
        ) as client:
            result = load(client, orders if orders is not None else [order()])
        return result, requests

    def test_signed_total_and_delivery_are_separate(self):
        # Archived realization, delivery compensation and an rFBS service fee.
        packets = [
            packet(sale, commission, charge(3, 4799), charge(4, -20), charge(5, -303))
        ]
        result, calls = self.run_load(packets)
        row = result["1000-0010-1"]
        self.assertEqual(calls, [["1000-0010-1"]])
        self.assertTrue(row["complete"])
        self.assertEqual(row["sales"], 37900)
        self.assertEqual(row["deliveryIncome"], 4799)
        self.assertEqual(row["payout"], 19764)
        self.assertEqual(row["payout"] + row["deliveryIncome"], 24563)
        self.assertEqual(sum(d["amount"] for d in row["details"]), 19764)
        self.assertFalse(row["hasAds"])

    def test_commission_and_service_only_are_not_the_payout(self):
        items = [{"qty": 5, "price": "4530"}]
        fee = charge(4, -20, 1)
        c = dict(
            charge(2, "-11551.50", 5),
            seller_price={"amount": "4530", "currency": "RUB"},
        )
        for entries in [[c, fee], [c, fee, charge(1, 22650, 5)]]:
            actual = self.run_load([packet(*entries)], [order(items=items)])[0]
            self.assertEqual(
                actual["1000-0010-1"],
                {
                    "complete": False,
                    "fees": 11571.5,
                    "commission": 11551.5,
                    "service": 20.0,
                    "sales": 22650.0,
                    "details": [],
                },
            )
        for invalid in [
            dict(c, quantity=4),
            dict(c, seller_price={"amount": "10", "currency": "RUB"}),
            dict(c, seller_price={"amount": "4530", "currency": "USD"}),
        ]:
            self.assertEqual(
                self.run_load([packet(invalid, fee)], [order(items=items)])[0], {}
            )

    def test_all_lines_required_for_partial_fees(self):
        items = [{"qty": 10, "price": "3790"}, {"qty": 2, "price": "3500"}]
        fee = charge(4, -20, 1)
        other = dict(
            charge(2, -3570, 2, 600), seller_price={"amount": "3500", "currency": "RUB"}
        )
        self.assertEqual(
            self.run_load([packet(commission, fee)], [order(items=items)])[0], {}
        )
        data = self.run_load([packet(commission, fee, other)], [order(items=items)])[0]
        self.assertEqual(data["1000-0010-1"]["fees"], 21403)
        self.assertFalse(data["1000-0010-1"]["complete"])

    def test_mixed_goods_and_signed_correction(self):
        items = [
            {"sku": "500", "qty": 10, "price": "3790"},
            {"sku": 600, "qty": 2, "price": 3500},
        ]
        p = packet(
            sale,
            commission,
            charge(1, 7000, 2, 600),
            dict(
                charge(2, -3570, 2, 600),
                seller_price={"amount": "3500", "currency": "RUB"},
            ),
            charge(5, "-10.90"),
            charge(5, ".30"),
            charge(5, "-5", 2, 600),
            charge(6, "-20"),
            charge(4, "-20"),
        )
        row = self.run_load([p], [order(items=items)])[0]["1000-0010-1"]
        self.assertEqual(row["payout"], 23461.40)
        self.assertEqual(row["sales"], 44900)
        self.assertTrue(row["hasAds"])
        self.assertIsNone(row["deliveryIncome"])
        p["accruals"].pop(6)
        self.assertEqual(self.run_load([p], [order(items=items)])[0], {})
        items[1]["sku"] = 700
        self.assertEqual(self.run_load([p], [order(items=items)])[0], {})

    def test_no_guessing_from_partial_or_ambiguous_responses(self):
        p = packet(sale, commission)
        for packets in (
            [],
            [p, p],
            [packet()],
            [packet(commission)],
            [packet(sale)],
            [packet(sale, commission, charge(999, -5))],
            [packet(sale, commission, charge(7, -1))],
            [packet(sale, commission, charge(5, "NaN"))],
            [packet(sale, commission, charge(5, "1e10"))],
            [packet(sale, commission, charge(5, 15), charge(4, -20))],
            [
                packet(
                    sale, commission, charge(5, -303), charge(4, -20), charge(4, -20, 1)
                )
            ],
            [packet(sale, commission, charge(5, -12), charge(5, -12))],
            [packet(charge(1, 37900, 9), commission)],
            [packet(charge(1, 37899), commission)],
            [packet(sale, charge(2, 17813))],
            [
                packet(
                    sale,
                    dict(commission, accrued={"amount": "-17813", "currency": "USD"}),
                )
            ],
            [packet(sale, commission, num="unrequested")],
        ):
            with self.subTest(packets=packets):
                self.assertEqual(self.run_load(packets)[0], {})

    def test_eligibility_and_no_network_when_empty(self):
        p = packet(sale, commission)
        for orders in (
            [],
            [order(), order()],
            [order(conditional=True)],
            [order(status="cancelled")],
            [order(status="partially_returned")],
            [order(status="returned")],
            [order(status="delivering")],
            [order(num="YM-1000")],
        ):
            self.assertEqual(self.run_load([p], orders), ({}, []))

    def test_chunking_and_rate_limit(self):
        orders = [order(str(i) + "-0010-1", fbs=True) for i in range(430)]

        def reply(batch):
            if batch[0].startswith("200-"):
                return httpx.Response(429)
            return httpx.Response(
                200,
                json={
                    "posting_accruals": [
                        packet(sale, commission, charge(5, -303), num=num)
                        for num in batch
                    ]
                },
            )

        rows, calls = self.run_load(reply, orders)
        self.assertEqual([len(x) for x in calls], [200, 200])
        self.assertEqual(len(rows), 200)

    def test_failure_does_not_break_logistics(self):
        def fail(_):
            raise httpx.ReadTimeout("test")

        for send in (
            fail,
            lambda _: httpx.Response(
                200,
                json={"has_next": True, "posting_accruals": [packet(sale, commission)]},
            ),
        ):
            self.assertEqual(self.run_load(send)[0], {})
        self.assertEqual(
            self.run_load([packet(sale, commission)], types=TYPES + [TYPES[0]])[0], {}
        )


def rub(value):
    return {"amount": str(value), "currency": "RUB"}


def daily_order(**kwargs):
    return order(
        items=[{"sku": 500, "qty": 10, "price": "3790"}],
        created="2026-08-26T14:00:00Z",
        order_number="1000-0010",
        **kwargs,
    )


def accrual(key, value, category="NON_ITEM", **data):
    return {
        "unit_number": "1000-0010-1",
        "accrual_id": key,
        "total_amount": rub(value),
        "accrued_category": category,
        **data,
    }


def day_report():
    product = {
        "sku": 500,
        "commission": {
            "sale_amount": rub(37900),
            "seller_price": rub(3790),
            "sale_price": rub(30000),
            "bonus": rub(7900),
            "sale_commission": rub(-17813),
        },
        "delivery": {"services": [], "total_accrued": rub(0)},
    }
    return [
        accrual(1, 20087, "POSTING", posting={"products": [product]}),
        accrual(2, 4799, non_item_fee={"type_id": 3, "accrued": rub(4799)}),
        accrual(3, -20, non_item_fee={"type_id": 4}),
        accrual(
            4,
            -303,
            "ITEM",
            unit_number="1000-0010",
            item_fees={
                "fees": [{"sku": 500, "fees": [{"type_id": 5, "accrued": rub(-303)}]}]
            },
        ),
    ]


class OzonDaily(unittest.TestCase):
    now = datetime(2026, 8, 27, 8, tzinfo=UTC)

    def run_days(self, data, orders=None, cache=None, now=None, limit=3):
        requests = []

        def responder(request):
            self.assertEqual(request.method, "POST")
            if request.url.path == "/v1/finance/accrual/types":
                return httpx.Response(200, json={"accrual_types": TYPES})
            self.assertEqual(request.url.path, "/v1/finance/accrual/by-day")
            body = json.loads(request.content)
            day, cursor = body["date"], body.get("last_id", "")
            requests.append((day, cursor))
            if callable(data):
                return data(day, cursor)
            rows = data.get(day, [])
            return httpx.Response(200, json={"last_id": "", "accruals": rows})

        with (
            httpx.Client(
                base_url="https://ozon.invalid",
                transport=httpx.MockTransport(responder),
            ) as client,
            patch("scripts.ozon_accrual036.time.sleep") as throttle,
        ):
            result, updated = load_days(
                client,
                [daily_order()] if orders is None else orders,
                cache or {},
                now or self.now,
                limit=limit,
            )
            if len(requests) > 1:
                self.assertTrue(throttle.called)
        return result, json.loads(json.dumps(updated)), requests

    def test_signed_goods_and_parent_fee_paginated_and_cached(self):
        rows = day_report()
        rows[0]["private"] = "NO_CUSTOMER_DATA"

        def reply(day, cursor):
            if day.endswith("-26"):
                entries, next_id = rows[3:], ""
            elif cursor:
                entries, next_id = rows[1:3], ""
            else:
                entries, next_id = (
                    rows[:2] + [dict(rows[0], unit_number="999-999-999")],
                    "more",
                )
            return httpx.Response(200, json={"accruals": entries, "last_id": next_id})

        result, cache, requests = self.run_days(reply)
        self.assertEqual(len(requests), 3)
        row = result["1000-0010-1"]
        self.assertTrue(row["complete"])
        self.assertFalse(row["hasAds"])
        self.assertEqual(
            (row["sales"], row["commission"], row["service"]), (37900, 17813, 20)
        )
        self.assertEqual(row["payout"], 19764)
        self.assertEqual(row["deliveryIncome"], 4799)
        self.assertEqual(sum(r["amount"] for r in row["details"]), 19764)
        for token in ("NO_CUSTOMER_DATA", "999-999-999"):
            self.assertNotIn(token, json.dumps(cache))
        cached, _, requests = self.run_days(
            {}, cache=cache, now=self.now + timedelta(hours=1)
        )
        self.assertEqual((cached, requests), (result, []))
        refreshed, _, requests = self.run_days(
            {}, cache=cache, now=self.now + timedelta(hours=6)
        )
        self.assertTrue(requests)
        self.assertEqual(refreshed, {})

    def test_no_fact_on_missing_acquiring_bad_totals_or_ambiguous_orders(self):
        rows = day_report()
        for bad in [
            rows[:3],
            rows[1:],
            [dict(rows[0], total_amount=rub(20088)), *rows[1:]],
            rows + [accrual(5, -12, non_item_fee={"type_id": 999})],
            rows + [accrual(5, -12, non_item_fee={"type_id": 7})],
            rows + [dict(rows[2], accrual_id=9)],
            rows + [dict(rows[2], total_amount=rub(-22))],
            rows + [dict(rows[1], accrual_id=9)],
        ]:
            with self.subTest(entries=len(bad)):
                self.assertEqual(self.run_days({"2026-08-27": bad})[0], {})
        for orders in [
            [daily_order(), daily_order(num="1000-0010-2")],
            [daily_order(status="cancelled")],
            [daily_order(conditional=True)],
        ]:
            self.assertEqual(self.run_days({"2026-08-27": rows}, orders=orders)[0], {})

    def test_rolling_limit_horizon_and_failed_pages(self):
        order1 = dict(daily_order(), created="2026-01-01")
        _, cache, calls = self.run_days({}, orders=[order1])
        self.assertEqual(len(calls), 3)
        _, _, calls = self.run_days({}, orders=[order1], cache=cache, limit=90)
        self.assertEqual(len(calls), 87)
        self.assertEqual(
            min(calls)[0], (self.now.date() - timedelta(days=89)).isoformat()
        )
        _, _, calls = self.run_days(
            {},
            now=date(2026, 8, 27),
            orders=[dict(daily_order(), created="2026-08-26T23:30:00Z")],
        )
        self.assertEqual(calls, [("2026-08-27", "")])
        for fail in [
            lambda *_: httpx.Response(429),
            lambda *_: httpx.Response(
                200, json={"accruals": day_report(), "last_id": "loop"}
            ),
        ]:
            result, _, calls = self.run_days(fail)
            self.assertLessEqual(len(calls), 2)
            self.assertEqual(result, {})

    def test_day_gap_and_ads(self):
        rows = day_report() + [accrual(5, -10, non_item_fee={"type_id": 6})]
        result, cache, _ = self.run_days({"2026-08-27": rows}, limit=1)
        self.assertEqual(result, {})
        result, _, _ = self.run_days({}, cache=cache)
        row = result["1000-0010-1"]
        self.assertTrue(row["hasAds"])
        self.assertEqual(row["payout"], 19754)

    def test_delivery_charges_and_cpo_on_fbs(self):
        rows = day_report()
        rows.pop(2)
        rows[0]["total_amount"] = rub(20067)
        rows[0]["posting"]["products"][0]["delivery"] = {
            "services": [{"type_id": 41, "accrued": rub(-20)}],
            "total_accrued": rub(-20),
        }
        orders = [daily_order(fbs=True)]
        row = self.run_days({"2026-08-27": rows}, orders=orders)[0]["1000-0010-1"]
        self.assertTrue(row["hasAds"])
        self.assertEqual(row["service"], 0)
        self.assertEqual(row["payout"], 19764)
        rows[0]["posting"]["products"][0]["delivery"]["total_accrued"] = rub(-40)
        self.assertEqual(self.run_days({"2026-08-27": rows}, orders=orders)[0], {})

    def test_distinct_skus_can_share_parent_but_not_acquiring(self):
        other = dict(
            daily_order(num="1000-0010-2"),
            items=[{"sku": "501", "price": 3790, "qty": 10}],
        )
        rows = day_report()
        rows[-1]["item_fees"]["fees"].append(
            {"sku": 501, "fees": [{"type_id": 5, "accrued": rub(-15)}]}
        )
        rows[-1]["total_amount"] = rub(-318)
        result = self.run_days({"2026-08-27": rows}, orders=[daily_order(), other])[0]
        self.assertEqual(list(result), ["1000-0010-1"])
        self.assertEqual(result["1000-0010-1"]["payout"], 19764)

    def test_seller_price_differs_from_actual_sale(self):
        rows = day_report()
        product = rows[0]["posting"]["products"][0]
        product.update(
            quantity=3,
            delivery=None,
            commission={
                "seller_price": rub(4214),
                "sale_price": rub(8922),
                "sale_amount": rub(8922),
                "sale_commission": None,
                "commission": rub("-2727.42"),
            },
        )
        rows[0]["total_amount"] = rub("6194.58")
        orders = [dict(daily_order(), items=[{"sku": "500", "price": 4214, "qty": 3}])]
        row = self.run_days({"2026-08-27": rows}, orders=orders)[0]["1000-0010-1"]
        self.assertEqual(
            (row["sales"], row["commission"], row["service"]), (12642, 6447.42, 20)
        )
        self.assertEqual(row["payout"], 5871.58)
        self.assertEqual([x["amount"] for x in row["details"]][:2], [8922, -2727.42])
