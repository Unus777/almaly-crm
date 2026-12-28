"""Use the real CRM projection and a synthetic Apps Script HTTP transport."""

import json
import unittest
from functools import partial
from unittest.mock import patch

import httpx

from scripts import company_read, company_sheets
from scripts import portal021 as portal

CONFIG = {
    "url": "https://script.google.com/macros/s/test-021/exec",
    "code": "synthetic",
}
ECHO = "https://script.googleusercontent.com/macros/echo?token=example"


class PortalTest(unittest.TestCase):
    def setUp(self):
        self.item = {
            "art": "TEST01",
            "name": "Tile",
            "format": "60x60",
            "wh": "Demo",
            "packs": 3,
            "sqm": 1.44,
            "kg": 31.5,
            "photo": "ignored",
            "need": 4,
        }
        self.order = {
            "no": "АК-261221-00A",
            "customer": "Demo",
            "status": "new",
            "person": "A",
            "phone": "+70000000000",
            "city": "Town",
            "address": "",
            "delivery": "Самовывоз",
            "payment": "Карта",
            "ship": "2026-12-28",
            "received": "2026-12-20T21:15:00.000Z",
            "date": "2026-12-21",
            "items": [self.item],
        }
        o = self.order
        values = [
            company_sheets.PORTAL.split("|"),
            [
                o["no"],
                "21.12.2026 0:15:00",
                "new",
                "'2026-12-21",
                "Demo",
                "",
                "A",
                "'+70000000000",
                "",
                "Town",
                "Самовывоз",
                "",
                "Карта",
                "'2026-12-28",
                "",
                "3",
                "4,32",
                json.dumps(o["items"]),
            ],
        ]
        snapshot = {
            "portal": company_sheets.requests_data({"portal": values}),
            "docs": [],
            "delivery": [],
            "asof": "",
        }
        self.row = company_read.compile_view(snapshot, {"orders": [], "asof": ""})[
            "rows"
        ][0]
        self.requests = []
        self.replies = []
        self.client = patch.object(
            portal.httpx,
            "Client",
            partial(httpx.Client, transport=httpx.MockTransport(self.handle)),
        )
        self.client.start()
        self.addCleanup(self.client.stop)

    def handle(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json=reply)

    def listing(self, *orders):
        self.replies.append({"ok": True, "orders": list(orders)})

    def test_check_only_counts(self):
        self.listing(self.order)
        self.listing(self.order, self.order)
        self.assertEqual(portal.check(CONFIG), {"count": 1, "unique": True})
        self.assertEqual(portal.check(CONFIG), {"count": 2, "unique": False})

    def test_transition_and_track_without_key(self):
        for old, new in (("new", "work"), ("work", "done")):
            row = dict(self.row, status=old)
            self.listing(dict(self.order, status=old))
            self.replies.extend(
                [{"ok": True}, {"ok": True, "statuses": {row["number"]: new}}]
            )
            self.assertEqual(portal.set_status(CONFIG, row=row, target=new), new)
            self.assertEqual(
                [json.loads(r.content) for r in self.requests[-3:]],
                [
                    {"action": "list", "code": CONFIG["code"]},
                    {
                        "action": "status",
                        "code": CONFIG["code"],
                        "no": row["number"],
                        "status": new,
                    },
                    {"action": "track", "nos": [row["number"]]},
                ],
            )

    def test_reconciliation_compares_snapshot_except_status(self):
        self.listing(
            dict(
                self.order,
                status="cancel",
                items=[dict(self.item, photo="new", kg="31.50")],
            )
        )
        self.assertEqual(portal.inspect_order(CONFIG, row=self.row), "cancel")

    def test_block_invalid_identity_and_transitions_before_network(self):
        for row, target in [
            (self.row, "done"),
            (self.row, "cancel"),
            (self.row, "new"),
            (dict(self.row, status="done"), "work"),
            (dict(self.row, status="cancel"), "done"),
            (dict(self.row, channel="Дилеры"), "work"),
            (dict(self.row, id="other"), "work"),
            (dict(self.row, number="other"), "work"),
            (dict(self.row, delivery=True), "work"),
        ]:
            with self.assertRaises(portal.Conflict):
                portal.set_status(CONFIG, row=row, target=target)
        self.assertFalse(self.requests)

    def test_no_write_to_stale_missing_or_duplicate_order(self):
        for orders in (
            [],
            [self.order, self.order],
            [dict(self.order, no="other")],
            [dict(self.order, status="work")],
            [dict(self.order, status="cancel")],
        ):
            self.listing(*orders)
            with self.assertRaises(portal.Conflict):
                portal.set_status(CONFIG, row=self.row, target="work")
        self.assertTrue(
            all(json.loads(r.content)["action"] == "list" for r in self.requests)
        )

    def test_all_projected_fields_and_items_are_checked(self):
        changes = [
            {k: "changed"}
            for k in (
                "customer",
                "person",
                "phone",
                "delivery",
                "payment",
                "address",
                "city",
            )
        ]
        changes += [{"ship": ""}, {"received": "2026-12-20T20:59:59Z"}, {"items": []}]
        changes += [
            {"items": [dict(self.item, **{k: v})]}
            for k, v in (
                ("packs", 4),
                ("sqm", 1.3),
                ("art", "X"),
                ("kg", 30),
                ("wh", "Y"),
                ("format", "X"),
                ("name", "T"),
            )
        ]
        for changed in changes:
            self.listing(dict(self.order, **changed))
            with self.subTest(field=changed), self.assertRaises(portal.Conflict):
                portal.set_status(CONFIG, row=self.row, target="work")
        for packs in ("4 уп. · 4,32 м²", "3 уп. · 4,30 м²", ""):
            self.listing(self.order)
            with self.assertRaises(portal.Conflict):
                portal.set_status(
                    CONFIG, row=dict(self.row, packs=packs), target="work"
                )
        self.assertTrue(
            all(json.loads(r.content)["action"] == "list" for r in self.requests)
        )

    def test_unconfirmed_write_never_retried(self):
        for failure in (
            [httpx.ReadTimeout("private")],
            [{"ok": False, "error": "private"}],
            [{"ok": True}, {"ok": True, "statuses": {self.row["number"]: "new"}}],
            [{"ok": True}, httpx.ReadTimeout("private")],
            [{"ok": True}, {"ok": True, "statuses": {}}],
        ):
            self.requests.clear()
            self.listing(self.order)
            self.replies.extend(failure)
            with self.assertRaises(portal.Uncertain) as caught:
                portal.set_status(CONFIG, row=self.row, target="work")
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(
                sum(json.loads(r.content)["action"] == "status" for r in self.requests),
                1,
            )

    def test_no_offsite_redirects_or_credential_reposts(self):
        for code, location in (
            (307, ECHO),
            (308, ECHO),
            (302, ECHO.replace("https:", "http:")),
            (303, ECHO.replace(".com/", ".com.other/")),
            (302, ECHO.replace("echo", "redirect")),
        ):
            self.replies.append(httpx.Response(code, headers={"location": location}))
            with self.assertRaises(portal.Uncertain):
                portal.check(CONFIG)
        self.assertEqual(len(self.requests), 5)
        self.replies.append(httpx.Response(302, headers={"location": ECHO}))
        self.listing(self.order)
        self.assertEqual(portal.check(CONFIG)["count"], 1)
        self.assertEqual(self.requests[-1].method, "GET")
        self.assertEqual(self.requests[-1].content, b"")
        self.assertNotIn(CONFIG["code"], str(self.requests[-1].headers))

    def test_no_other_hosts_actions_or_empty_codes(self):
        for url in (
            CONFIG["url"] + "?x=1",
            CONFIG["url"].replace("https:", "http:"),
            CONFIG["url"].replace("google.com", "google.com.other"),
        ):
            with self.assertRaises(portal.Uncertain):
                portal.check(dict(CONFIG, url=url))
        with self.assertRaises(portal.Uncertain):
            portal.check(dict(CONFIG, code=""))
        for action in ("delete", "create", "login"):
            with self.assertRaises(portal.Uncertain):
                portal._call(CONFIG, action)
        self.assertFalse(self.requests)
