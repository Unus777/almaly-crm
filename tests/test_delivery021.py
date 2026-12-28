"""Synthetic Apps Script responses only. Every transport is intercepted."""

import base64
import hashlib
import json
import unittest
from unittest.mock import patch

import httpx

from scripts import delivery021 as delivery

CONFIG = {
    "url": "https://script.google.com/macros/s/test-021/exec",
    "key": "fixture-only",
}
ECHO = "https://script.googleusercontent.com/macros/echo?user_content_key=test&lib=fake"
ASSIGN = {"number": "DL-0123", "cid": "c1", "target": "c2", "ver": "7"}
ROW = {"posting": "DL-0123", "courier_id": "c2", "ver": "8"}
DRAFT = {
    "cb": "ЦБ-42",
    "address": "Тестовый город, улица Примерная 1",
    "phone": "+70000000000",
    "packs": "3 уп.",
    "day": "2026-12-29",
    "reference": "CRM-021-ec3cfbc2-efa1-4c7a-b78e-13e9c81ae1af",
}
NEW = {
    "posting": "DL-0124",
    "ver": "1",
    "courier_id": "",
    "courier": "Не назначен",
    "status": "Новый",
    "comment": DRAFT["reference"] + '\nДилер: {"id":"DL-0124","sent":"manual_none"}',
}
PACKING = {
    "number": "DL-0124",
    "cb": "УУЦБ-0017",
    "packs": "2 уп · VHP600001; 3 уп · VHFZ612001 | Всего упаковок: 5 | Вес 1С: 158,4 кг",
    "content": b"%PDF-1.6\nsynthetic\n%%EOF",
    "ver": "1",
    "cid": "",
    "created": True,
}
EMPTY = {"ok": False, "error": "Накладная к заказу не прикреплена"}
META = {
    "name": f"{PACKING['cb']}-{hashlib.sha256(PACKING['content']).hexdigest()[:16]}.pdf",
    "mime": "application/pdf",
    "at": "2026-12-25 18:02",
}
DOCUMENT = {
    "ok": True,
    "name": META["name"],
    "mime": META["mime"],
    "data": base64.b64encode(PACKING["content"]).decode("ascii"),
}
UPDATED = {**NEW, "ver": "2", "cb": PACKING["cb"], "packs": PACKING["packs"]}


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.replies = []
        client = httpx.Client

        def dispatch(request):
            self.requests.append(request)
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        def fake(**kwargs):
            return client(transport=httpx.MockTransport(dispatch), **kwargs)

        self.client = self.enterContext(patch.object(delivery.httpx, "Client", fake))

    def reply(self, result):
        self.replies.append(httpx.Response(200, json={"ok": True, "result": result}))

    def test_packing_attachment_verifies_file_before_minimal_update(self):
        for number, ver, cid, created in (
            ("DL-0124", "1", "", True),
            ("DL-0032", "4", "c1", False),
            ("12345678-1000-1", "7", "c2", False),
            ("YM-987654", "123", "c1", False),
        ):
            expected_ver = str(int(ver) + 1)
            self.replies.append(httpx.Response(200, json=EMPTY))
            self.reply({"ok": True, "doc": META})
            self.reply(DOCUMENT)
            self.reply(
                {
                    **UPDATED,
                    "posting": number,
                    "ver": expected_ver,
                    "courier_id": cid,
                    "status": "Новый" if created else "Согласован",
                }
            )
            out = delivery.attach_packing(
                CONFIG,
                **dict(PACKING, number=number, ver=ver, cid=cid, created=created),
            )
            self.assertEqual(
                out,
                {
                    "posting": number,
                    "ver": expected_ver,
                    "at": META["at"],
                    "name": META["name"],
                },
            )
            common = {"posting": number, "key": CONFIG["key"]}
            self.assertEqual(
                [json.loads(r.content) for r in self.requests],
                [
                    {**common, "action": "get_doc"},
                    {
                        **common,
                        "action": "upload_doc",
                        "name": META["name"],
                        "mime": META["mime"],
                        "data": DOCUMENT["data"],
                    },
                    {**common, "action": "get_doc"},
                    {
                        **common,
                        "action": "update",
                        "data": {"cb": PACKING["cb"], "packs": PACKING["packs"]},
                    },
                ],
            )
            self.requests.clear()

    def test_existing_identical_document_never_uploaded_twice(self):
        self.reply(dict(DOCUMENT, name="Прежняя.pdf"))
        self.reply(UPDATED)
        out = delivery.attach_packing(CONFIG, **PACKING)
        self.assertEqual((out["name"], out["at"]), ("Прежняя.pdf", ""))
        self.assertEqual(
            [json.loads(r.content)["action"] for r in self.requests],
            ["get_doc", "update"],
        )

    def test_draft_then_full_cargo_preserves_real_units_and_zero_packages(self):
        for items, count in (
            ("1 палл. · VHP600001", 0),
            ("1 шт · VHP600001; 3 ед. · Клей", 0),
            (
                "1 палл. + 2 уп · VHP600001; 1 шт · VHFZ612001; Клей (количество уточнить)",
                2,
            ),
            ("1 палл. + 2 уп + 3 шт · VHP600001; 2 уп · VHFZ612001", 4),
        ):
            packs = f"{items} | Всего упаковок: {count} | Вес 1С: 12,5 кг"
            self.reply(
                {"row": {**NEW, "packs": "1 уп"}, "pushed": 0, "sheet_written": True}
            )
            delivery.draft(CONFIG, **dict(DRAFT, cb=PACKING["cb"], packs=packs))
            self.assertEqual(
                json.loads(self.requests[0].content)["data"]["packs"], packs
            )
            self.reply(DOCUMENT)
            self.reply(dict(UPDATED, packs=packs))
            delivery.attach_packing(CONFIG, **dict(PACKING, packs=packs))
            self.assertEqual(
                json.loads(self.requests[-1].content)["data"]["packs"], packs
            )
            self.requests.clear()

    def test_another_file_blocks_attachment_even_on_new_draft(self):
        for change in (
            {"data": "YWJj"},
            {"mime": "image/jpeg", "name": "existing.jpg"},
        ):
            self.reply({**DOCUMENT, **change})
            with self.assertRaisesRegex(
                delivery.Rejected, "^delivery_document_exists$"
            ):
                delivery.attach_packing(CONFIG, **PACKING)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(json.loads(self.requests[0].content)["action"], "get_doc")
            self.requests.clear()

    def test_only_exact_missing_document_error_allows_upload(self):
        for reply in (
            {**EMPTY, "ok": 0},
            {**EMPTY, "error": "Error: " + EMPTY["error"]},
            {
                **EMPTY,
                "error": "Файл накладной не найден — попросите менеджера прикрепить заново",
            },
            {**EMPTY, "error": CONFIG["key"]},
            {**EMPTY, "result": None},
            {"ok": True, "result": None},
            {"ok": True, "result": {**DOCUMENT, "data": "%%%%"}},
        ):
            self.replies.append(httpx.Response(200, json=reply))
            with self.assertRaisesRegex(delivery.Uncertain, "^delivery_unconfirmed$"):
                delivery.attach_packing(CONFIG, **PACKING)
            self.assertEqual(len(self.requests), 1)
            self.requests.clear()

    def test_partial_or_mismatched_upload_never_changes_cargo(self):
        for failure in (
            httpx.ReadTimeout(CONFIG["key"]),
            httpx.Response(200, json=EMPTY),
            httpx.Response(
                200, json={"ok": True, "result": {**DOCUMENT, "data": "YWJj"}}
            ),
            httpx.Response(
                200, json={"ok": True, "result": {**DOCUMENT, "name": "other.pdf"}}
            ),
            httpx.Response(
                200, json={"ok": True, "result": {**DOCUMENT, "at": "2026-12-25 20:05"}}
            ),
        ):
            self.replies.append(httpx.Response(200, json=EMPTY))
            self.reply({"ok": True, "doc": META})
            self.replies.append(failure)
            with self.assertRaises(delivery.Uncertain):
                delivery.attach_packing(CONFIG, **PACKING)
            self.assertEqual(
                [json.loads(r.content)["action"] for r in self.requests],
                ["get_doc", "upload_doc", "get_doc"],
            )
            self.requests.clear()
        self.replies.append(httpx.Response(200, json=EMPTY))
        self.reply({"ok": True, "doc": {**META, "name": "other.pdf"}})
        with self.assertRaises(delivery.Uncertain):
            delivery.attach_packing(CONFIG, **PACKING)
        self.assertEqual(len(self.requests), 2)

    def test_uncertain_after_any_post_write_conflict(self):
        for change in (
            {"posting": "DL-0001"},
            {"ver": "1"},
            {"ver": "3"},
            {"courier_id": "c2"},
            {"status": "Доставлен"},
            {"status": "Согласован"},
            {"cb": "ЦБ-999"},
            {"packs": "2 уп"},
        ):
            self.reply(DOCUMENT)
            self.reply({**UPDATED, **change})
            with self.assertRaises(delivery.Uncertain):
                delivery.attach_packing(CONFIG, **PACKING)
            self.assertEqual(len(self.requests), 2)
            self.requests.clear()

    def test_reject_incomplete_packing_and_non_document_mutations(self):
        for change in (
            {"number": "YM-1"},
            {"number": "YM-1-R", "created": False},
            {"ver": "2"},
            {"ver": ""},
            {"cid": "c2"},
            {"cb": "=SUM()"},
            {"content": b"invalid"},
            {"content": b"%PDF-" + b"0" * (8 * 1024 * 1024)},
            {"packs": "2 уп"},
            {"packs": PACKING["packs"].replace(": 5 |", ": 6 |")},
            {"packs": PACKING["packs"].replace("158,4", "0")},
            {"packs": "1 палл. · A | Всего упаковок: 1 | Вес 1С: 2 кг"},
            {
                "packs": "=FORMULA() (количество уточнить) | Всего упаковок: 0 | Вес 1С: 2 кг"
            },
        ):
            with self.assertRaises(delivery.Rejected):
                delivery.attach_packing(CONFIG, **{**PACKING, **change})
        for field in ("status", "courier_id", "delivery", "date", "source", "comment"):
            with self.assertRaises(delivery.Rejected):
                delivery._request(
                    CONFIG,
                    "update",
                    posting=PACKING["number"],
                    data={
                        "cb": PACKING["cb"],
                        "packs": PACKING["packs"],
                        field: "other",
                    },
                )
        with self.assertRaises(delivery.Rejected):
            delivery._request(CONFIG, "delete_doc", posting=PACKING["number"])
        self.assertFalse(self.requests)

    def test_only_active_public_couriers_and_bodyless_redirect(self):
        self.replies.append(
            httpx.Response(
                302,
                headers={"Location": ECHO, "Set-Cookie": "session=test; Path=/"},
            )
        )
        self.reply(
            [
                {"id": "c1", "name": "Анна", "active": True, "main": True, "load": {}},
                {"id": "c2", "name": "Борис", "active": False},
                {"id": "c3", "name": "Виктор", "active": True, "key": "private"},
            ]
        )
        self.assertEqual(
            delivery.couriers(CONFIG),
            [{"id": "c1", "name": "Анна"}, {"id": "c3", "name": "Виктор"}],
        )
        post, get = self.requests
        self.assertEqual((post.method, str(post.url)), ("POST", CONFIG["url"]))
        self.assertEqual(post.headers["content-type"], "text/plain;charset=utf-8")
        self.assertEqual(
            json.loads(post.content), {"action": "couriers", "key": CONFIG["key"]}
        )
        self.assertEqual((get.method, str(get.url), get.content), ("GET", ECHO, b""))
        for field in ("authorization", "cookie", "content-type"):
            self.assertNotIn(field, get.headers)

    def test_one_assignment_with_version_and_notifications(self):
        self.reply({"rows": [{**ROW, "phone": "private"}], "errors": [], "pushed": 1})
        self.assertEqual(delivery.assign(CONFIG, **ASSIGN), ROW)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(
            json.loads(self.requests[0].content),
            {
                "action": "assign",
                "key": CONFIG["key"],
                "postings": ["DL-0123"],
                "courier_id": "c2",
                "expect": {"DL-0123": {"ver": "7", "cid": "c1"}},
                "data": {"notify": True},
            },
        )

    def test_confirmed_cas_conflict(self):
        for reason in ("изменили", "у другого", "сняли с курьера"):
            error = {
                "posting": ASSIGN["number"],
                "error": f"Заказ ЦБ-42 уже {reason} — обновите список",
            }
            self.reply({"rows": [], "errors": [error], "pushed": 0})
            with self.assertRaisesRegex(delivery.Rejected, "^delivery_conflict$"):
                delivery.assign(CONFIG, **ASSIGN)
        self.assertEqual(len(self.requests), 3)

    def test_ambiguous_assignments_always_require_reconciliation(self):
        conflict = {
            "posting": "DL-0123",
            "error": "Заказ X уже изменили — обновите список",
        }
        for rows, errors in (
            ([], []),
            ([], [{**conflict, "posting": "DL-9999"}]),
            ([], [{**conflict, "error": CONFIG["key"]}]),
            ([ROW, ROW], []),
            ([ROW], [conflict]),
            ([{**ROW, "posting": "DL-9999"}], []),
            ([{**ROW, "courier_id": "c3"}], []),
            ([{**ROW, "ver": "7"}], []),
        ):
            self.reply({"rows": rows, "errors": errors})
            with self.assertRaisesRegex(delivery.Uncertain, "^delivery_unconfirmed$"):
                delivery.assign(CONFIG, **ASSIGN)

    def test_unassigned_draft_preserves_partial_success(self):
        for written, day in ((True, DRAFT["day"]), (False, "")):
            self.reply({"row": NEW, "pushed": 0, "sheet_written": written})
            result = delivery.draft(CONFIG, **{**DRAFT, "day": day})
            self.assertEqual(
                result, {"posting": "DL-0124", "ver": "1", "sheet_written": written}
            )
            self.assertEqual(
                json.loads(self.requests[-1].content),
                {
                    "action": "dealer_create",
                    "key": CONFIG["key"],
                    "data": {
                        "cb": DRAFT["cb"],
                        "address": DRAFT["address"],
                        "phone": DRAFT["phone"],
                        "packs": DRAFT["packs"],
                        "date": "29.12.2026" if day else "",
                        "note": DRAFT["reference"],
                        "courier_id": "",
                        "notify": False,
                    },
                },
            )
        self.assertEqual(len(self.requests), 2)

    def test_unconfirmed_draft(self):
        for change in (
            {"sheet_written": "false"},
            {"pushed": 1},
            {"row": {**NEW, "courier_id": "c1"}},
            {"row": {**NEW, "comment": "private"}},
            {"row": {**NEW, "comment": DRAFT["reference"]}},
            {"row": {**NEW, "comment": NEW["comment"].replace("manual_none", "")}},
            {"row": {**NEW, "comment": NEW["comment"].replace("0124", "0125")}},
            {"row": {**NEW, "posting": "YM-1234"}},
        ):
            self.reply({"row": NEW, "pushed": 0, "sheet_written": True, **change})
            with self.assertRaises(delivery.Uncertain):
                delivery.draft(CONFIG, **DRAFT)

    def test_local_rejections_never_open_a_connection(self):
        for invalid in (
            {"ver": None},
            {"ver": ""},
            {"ver": True},
            {"ver": "1.5"},
            {"target": "auto"},
            {"target": ""},
            {"target": "c1"},
            {"cid": None},
            {"number": ["DL-0123", "DL-0124"]},
        ):
            with self.assertRaises(delivery.Rejected):
                delivery.assign(CONFIG, **{**ASSIGN, **invalid})
        for invalid in (
            {"address": "  =FORMULA()"},
            {"cb": "ЦБ-1\nДилер: {}"},
            {"day": "2026-02-29"},
            {"day": "20260101"},
            {"reference": "arbitrary"},
            {"packs": "0 уп."},
            {"phone": "=FORMULA()"},
        ):
            with self.assertRaises(delivery.Rejected):
                delivery.draft(CONFIG, **{**DRAFT, **invalid})
        for action in ("list", "update", "create", "pay", "couriers_admin"):
            with self.assertRaises(delivery.Rejected):
                delivery._request(CONFIG, action)
        for url in (
            CONFIG["url"].replace("https:", "http:"),
            CONFIG["url"].replace("script.google.com", "scriptXgoogleXcom"),
            CONFIG["url"] + "?key=private",
        ):
            with self.assertRaises(delivery.Rejected):
                delivery.couriers({**CONFIG, "url": url})
        self.assertEqual(self.requests, [])

    def test_no_post_replay_no_credentials_off_site(self):
        for status, url in (
            (307, ECHO),
            (308, ECHO),
            (302, ECHO.replace("https:", "http:")),
            (303, ECHO.replace(".com", ".com.example.org")),
            (302, ECHO.replace("/macros/echo", "/other")),
            (302, ECHO + "&key=fixture%2Donly"),
        ):
            self.replies.append(httpx.Response(status, headers={"Location": url}))
            with self.assertRaises(delivery.Uncertain):
                delivery.assign(CONFIG, **ASSIGN)
            self.assertEqual([r.method for r in self.requests], ["POST"])
            self.requests.clear()
        self.replies.extend([httpx.Response(303, headers={"Location": ECHO})] * 2)
        with self.assertRaises(delivery.Uncertain):
            delivery.draft(CONFIG, **DRAFT)
        self.assertEqual([r.method for r in self.requests], ["POST", "GET"])

    def test_write_timeout_after_redirect_is_never_replayed(self):
        self.replies.extend(
            [
                httpx.Response(303, headers={"Location": ECHO}),
                httpx.ReadTimeout(CONFIG["key"]),
            ]
        )
        with self.assertRaisesRegex(
            delivery.Uncertain, "^delivery_unconfirmed$"
        ) as caught:
            delivery.draft(CONFIG, **DRAFT)
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual([request.method for request in self.requests], ["POST", "GET"])

    def test_no_retries_no_raw_failure_details(self):
        for reply in (
            httpx.ReadTimeout(CONFIG["key"]),
            httpx.Response(503, text=CONFIG["key"]),
            httpx.Response(200, text=CONFIG["key"]),
            httpx.Response(200, json={"ok": False, "error": CONFIG["key"]}),
            httpx.Response(200, json={"ok": 1, "result": []}),
            httpx.Response(200, json={"ok": True, "result": {}}),
            httpx.Response(200, json={"ok": True, "result": [{"id": "c1"}]}),
        ):
            self.replies.append(reply)
            with self.assertRaises(delivery.Uncertain) as error:
                delivery.couriers(CONFIG)
            self.assertEqual(str(error.exception), "delivery_unconfirmed")
            self.assertIsNone(error.exception.__context__)
            self.assertEqual(len(self.requests), 1)
            self.requests.clear()
