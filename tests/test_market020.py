"""Only synthetic responses; no access to the actual connector, CRM or store."""

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from scripts import market020 as m


def order(number=10, state="DELIVERY"):
    return {
        "campaignId": m.CAMPAIGN,
        "orderId": number,
        "programType": "DBS",
        "status": state,
        "creationDate": "2026-01-03T11:00:00+03:00",
        "items": [
            {
                "offerId": "TEST",
                "offerName": "Tile",
                "count": 3,
                "prices": {"internal": "hidden"},
            }
        ],
        "delivery": {
            "dates": {
                "fromDate": "2026-01-05",
                "fromTime": "09:00:00",
                "toTime": "13:00:00",
            },
            "courier": {
                "address": {
                    "city": "Test",
                    "house": "3",
                    "gps": {"latitude": 55.0, "longitude": 37.0},
                }
            },
        },
    }


def trip(number="YM-10", shop=m.SOURCE):
    return [
        "03.01.2026",
        "ЦБ1",
        number,
        "Новый",
        "Test",
        "04.01.2026",
        "Home",
        "phone",
        "2 уп. + 1 уп. Вес 1С 7 кг",
        'Время доставки: 12:00–13:00\nOzon: {"customer":"Test","src":"ym_remi"}',
        "55,2",
        "37,6",
        shop,
    ]


class MarketTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(m.source, "PRIVATE", folder))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "YM_TOKEN": "synthetic",
                    "YM_BUSINESS_ID": str(m.BUSINESS),
                    "YM_CAMPAIGN_ID": str(m.CAMPAIGN),
                },
            )
        )
        self.path = folder / "market.json"
        self.path.write_text("before")
        self.campaign = {
            "id": m.CAMPAIGN,
            "business": {"id": m.BUSINESS},
            "placementType": "DBS",
            "apiAvailability": "AVAILABLE",
        }
        self.pages = [{"orders": []}, {"orders": []}, {"orders": []}]
        self.calls = []
        self.buyer_status = 200
        cls = httpx.Client
        self.enterContext(
            patch.object(
                m.httpx,
                "Client",
                side_effect=lambda **kw: cls(
                    transport=httpx.MockTransport(self.response), **kw
                ),
            )
        )

    def response(self, req):
        self.assertEqual(req.url.host, "api.partner.market.yandex.ru")
        self.assertEqual(req.headers["Api-Key"], "synthetic")
        self.calls.append(req)
        path = req.url.path
        if path == "/v2/campaigns":
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.params["businessId"], str(m.BUSINESS))
            return httpx.Response(200, json={"campaigns": [self.campaign]})
        if path == f"/v1/businesses/{m.BUSINESS}/orders":
            self.assertEqual(req.method, "POST")
            body = json.loads(req.content)
            self.assertEqual(set(body), {"campaignIds", "dates", "fake"})
            self.assertFalse(body["fake"])
            self.assertEqual(body["campaignIds"], [m.CAMPAIGN])
            item = self.pages.pop(0)
            if isinstance(item, int):
                return httpx.Response(item)
            return httpx.Response(200, json=item)
        self.assertEqual(req.method, "GET")
        self.assertEqual(path, f"/v2/campaigns/{m.CAMPAIGN}/orders/10/buyer")
        return httpx.Response(
            self.buyer_status,
            json={
                "result": {"firstName": "Client", "phone": "test", "email": "hidden"}
            },
        )

    def test_scoped_windows_pagination_and_privacy(self):
        self.pages[:1] = [
            {
                "orders": [order(), order(12) | {"fake": True}],
                "paging": {"nextPageToken": "a"},
            },
            {"orders": [order(), order(11, "DELIVERED")]},
        ]
        self.assertEqual(m.refresh_market(), 2)
        requests = [r for r in self.calls if r.method == "POST"]
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[1].url.params["pageToken"], "a")
        self.assertNotIn("pageToken", requests[2].url.params)
        periods = [json.loads(r.content)["dates"] for r in requests]
        self.assertEqual(periods[0], periods[1])
        periods = periods[1:]
        for window in periods:
            self.assertEqual(
                date.fromisoformat(window["creationDateTo"])
                - date.fromisoformat(window["creationDateFrom"]),
                timedelta(days=30),
            )
        self.assertEqual(periods[0]["creationDateFrom"], periods[1]["creationDateTo"])
        self.assertEqual(periods[1]["creationDateFrom"], periods[2]["creationDateTo"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        raw = self.path.read_text()
        self.assertNotIn("hidden", raw)
        self.assertNotIn("synthetic", raw)
        data = json.loads(raw)
        self.assertEqual(data["source"], "ym_remi")
        rows = m.market_rows({"delivery": []}, data)
        self.assertEqual(rows[0]["name"], "Client")
        self.assertEqual(rows[0]["window"], "09:00–13:00")
        self.assertEqual(rows[0]["pt"], [37.0, 55.0])
        self.assertEqual(rows[0]["day"], "2026-01-05")
        self.assertEqual(rows[0]["status"], "delivering")
        self.assertEqual(rows[0]["items"][0]["qty"], 3)
        self.assertTrue(rows[0]["active"])
        self.assertFalse(rows[1]["active"])
        self.assertFalse(rows[0]["delivery"])

    def test_buyer_fallback(self):
        self.buyer_status = 403
        self.pages[0] = {"orders": [order()]}
        self.assertEqual(m.refresh_market(), 1)
        self.assertFalse(json.loads(self.path.read_text())["orders"][0]["phone"])

    def test_wrong_env_or_disabled_campaign(self):
        for key in ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID"):
            with patch.dict(os.environ, {key: "other"}), self.assertRaises(ValueError):
                m.refresh_market()
        self.assertFalse(self.calls)
        self.campaign["apiAvailability"] = "MANUALLY_DISABLED"
        with self.assertRaises(ValueError):
            m.refresh_market()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.path.read_text(), "before")

    def test_wrong_returned_shop(self):
        self.pages[0] = {"orders": [order() | {"campaignId": 42}]}
        with self.assertRaises(ValueError):
            m.refresh_market()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.path.read_text(), "before")

    def test_empty_success_cannot_drop_recent_order(self):
        self.path.write_text(json.dumps({"orders": [{"created": "2099-12-01"}]}))
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "market_empty"):
            m.refresh_market()
        self.assertEqual(before, self.path.read_bytes())
        self.path.write_text(json.dumps({"orders": [{"created": "2000-01-01"}]}))
        self.pages = [{"orders": []}] * 3
        self.assertEqual(m.refresh_market(), 0)

    def test_bad_cursor_and_incomplete_page_preserve_previous_snapshot(self):
        self.pages = [{"orders": [], "paging": {"nextPageToken": "same"}}] * 2
        with self.assertRaises(ValueError):
            m.refresh_market()
        self.pages = [{"orders": [order(11, "CANCELLED")]}, 503]
        with self.assertRaises(httpx.HTTPStatusError):
            m.refresh_market()
        self.assertEqual(self.path.read_text(), "before")

    def test_merge_and_fallback(self):
        a = trip()
        data = {
            "orders": [
                m._order(order(10, "DELIVERED"), {}),
                m._order(order(11, "CANCELLED"), {}),
            ]
        }
        sheets = {
            "delivery": [
                a,
                trip("YM-10-R"),
                trip("DL-10", "dealer"),
                trip("YM-12", "other"),
                trip("10", "ozon_almaly"),
            ],
            "docs": [
                ["YM-10", "cb.pdf", "application/pdf", "date"],
                ["YM-11", "orphan.pdf", "application/pdf", "date"],
            ],
        }
        linked, ret, unlinked = m.market_rows(sheets, data)
        self.assertEqual(linked["number"], "YM-10")
        self.assertEqual(linked["channel"], "Яндекс Маркет")
        self.assertEqual(linked["source"], "ym_remi")
        self.assertEqual(linked["shop"], "Рэми Керамик")
        self.assertEqual(linked["status"], "Новый")
        self.assertEqual(linked["market"], "delivered")
        self.assertTrue(linked["different"])
        self.assertEqual(linked["packs"], a[8])
        self.assertEqual(linked["day"], "2026-01-04")
        self.assertEqual(linked["window"], "12:00–13:00")
        self.assertEqual(linked["pt"], [37.6, 55.2])
        self.assertEqual(linked["doc"]["name"], "cb.pdf")
        self.assertEqual(ret["number"], "YM-10-R")
        self.assertFalse(ret["market"])
        self.assertFalse(unlinked["doc"])
        self.assertFalse(unlinked["active"])
        self.assertEqual(m.market_rows(sheets)[0]["id"], linked["id"])
        with self.assertRaises(ValueError):
            m.market_rows(sheets, data | {"source": "other"})
