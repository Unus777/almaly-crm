import hashlib
import json
import os
import secrets
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from requests import Response

from api import push
from api.access import connect
from api.rest import app
from scripts.generate_vapid import encode, generate
from scripts.local import temporary_cluster


def device(name):
    return {
        "endpoint": "https://web.push.apple.com/" + name,
        "expirationTime": None,
        "keys": {"auth": encode(secrets.token_bytes(16)), "p256dh": generate()["VAPID_PUBLIC_KEY"]},
    }


class PushTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cluster.migrate()
        dsn = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(
            patch.dict(
                os.environ,
                CRM_DATABASE_URL=dsn,
                VAPID_PUBLIC_KEY="",
                VAPID_PRIVATE_KEY="",
                VAPID_SUBJECT="mailto:test@example.com",
            )
        )
        # No test may contact a push service, even if an endpoint sends synchronously.
        cls.enterClassContext(patch("requests.Session.send", side_effect=AssertionError("unexpected network")))
        # Start with the loop disabled. Each test advances its queue deterministically.
        cls.http = cls.enterClassContext(TestClient(app))
        cls.ids = {}
        with connect() as db:
            for label in (
                "director",
                "director2",
                "sales",
                "sales2",
                "operations",
                "coordinator",
                "coordinator2",
                "courier",
                "courier2",
            ):
                uid = db.execute(
                    "INSERT INTO staff(identity_subject,display_name) VALUES(%s,%s) RETURNING id",
                    (label, label),
                ).fetchone()["id"]
                cls.ids[label] = str(uid)
                db.execute("INSERT INTO staff_roles VALUES(%s,%s)", (uid, label.rstrip("2")))
                db.execute(
                    "INSERT INTO api_tokens VALUES(%s,%s,now()+interval '1 hour')",
                    (hashlib.sha256(label.encode()).hexdigest(), uid),
                )
                if label.startswith("sales"):
                    db.execute(
                        "INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code='yauza'",
                        (uid,),
                    )

    def setUp(self):
        with connect() as db:
            db.execute("TRUNCATE notifications,web_push_subscriptions CASCADE")
            db.execute("UPDATE staff SET active=true")
        self.keys = generate()
        self.enterContext(patch.dict(os.environ, self.keys))

    def call(self, user, method, path, body=None, status=200):
        r = self.http.request(
            method, "/api/" + path, headers={"Authorization": "Bearer " + user}, json=body
        )
        self.assertEqual(r.status_code, status, (method, path, r.text))
        return r.json() if r.content else None

    def inbox(self, user, unread=True):
        return self.call(user, "GET", "notifications?unread=" + str(unread).lower())

    def test_devices(self):
        self.call("invalid", "GET", "push/vapid-public-key", status=401)
        self.assertEqual(
            self.call("sales", "GET", "push/vapid-public-key"),
            {"public_key": self.keys["VAPID_PUBLIC_KEY"], "enabled": True},
        )
        sub = device("test")
        first = self.call("sales", "POST", "push/subscribe", sub)
        self.assertEqual(self.call("sales", "POST", "push/subscribe", sub), first)
        self.assertEqual(set(first), {"id", "created_at"})
        self.call("sales2", "POST", "push/subscribe", sub, 409)
        target = {"endpoint": sub["endpoint"]}
        self.call("sales2", "DELETE", "push/subscribe", target, 204)
        self.call("sales2", "POST", "push/subscribe", sub, 409)
        self.call("sales", "DELETE", "push/subscribe", target, 204)
        self.call("sales", "DELETE", "push/subscribe", target, 204)
        self.call("sales2", "POST", "push/subscribe", sub)
        for url in [
            "https://127.0.0.1/x",
            "http://web.push.apple.com/a",
            "https://web.push.apple.com@localhost/a",
            "https://web.push.apple.com.example.com/abc",
        ]:
            result = self.call("sales", "POST", "push/subscribe", sub | {"endpoint": url}, 422)
            self.assertEqual(result, {"detail": "invalid_fields"})
        self.call("sales", "POST", "push/subscribe", sub | {"keys": {"auth": "bad", "p256dh": "x"}}, 422)

    def test_missing_keys_task_handoff_and_read(self):
        with patch.dict(os.environ, VAPID_PRIVATE_KEY=""):
            self.assertEqual(
                self.call("sales", "GET", "push/vapid-public-key"),
                {"enabled": False, "public_key": None},
            )
            self.call("sales", "POST", "push/subscribe", device("offline"))
            task = self.call(
                "director",
                "POST",
                "tasks",
                {"title": "Сверить остатки", "owner_id": self.ids["sales"]},
                201,
            )
            (notice,) = self.inbox("sales")
            self.assertEqual((notice["kind"], notice["entity_id"]), ("task.created", task["id"]))
            self.assertIsNone(notice["push_sent_at"])
            self.assertEqual(self.inbox("director"), [])
            path = f"notifications/{notice['id']}/read"
            self.call("director", "POST", path, status=404)
            first = self.call("sales", "POST", path)
            self.assertIsNotNone(first["read_at"])
            self.assertEqual(self.call("sales", "POST", path), first)
            self.assertEqual(self.inbox("sales"), [])
            self.assertEqual(self.inbox("sales", False), [first])
            result = self.call("sales", "POST", "push/test")
            self.assertEqual(result["error"], "vapid_not_configured")
            self.assertFalse(result["sent"] or result["enabled"])
            self.assertEqual(result["devices"], [])
            self.assertEqual(result["server_subscriptions"], 1)
        self.assertFalse(push.deliver_one(push.settings()))
        client = self.call("sales", "POST", "clients", {"kind": "dealer", "name": "Тест"}, 201)
        deal = self.call("sales", "POST", "deals", {"client_id": client["id"]}, 201)
        self.call(
            "sales",
            "POST",
            f"deals/{deal['id']}/handoff",
            {"coordinator_id": self.ids["coordinator"]},
            201,
        )
        self.assertEqual(self.inbox("coordinator")[0]["entity_id"], deal["id"])
        self.assertEqual(self.inbox("coordinator")[0]["link_tab"], "dash")
        self.assertEqual(self.inbox("coordinator2"), [])

    def test_correction_rbac(self):
        row = self.call(
            "sales",
            "POST",
            "cashbooks/yauza/entries",
            {"entry_date": "2026-12-17", "category": "Продажа", "op_type": "income", "income_rub": 300},
            201,
        )
        prefix = f"cashbook-entries/{row['id']}/correction-"
        self.call("sales2", "POST", prefix + "request", {"reason": "Ошибочная сумма"})
        for user in ("sales", "operations", "courier"):
            self.assertEqual(self.inbox(user), [])
        (first,) = self.inbox("director")
        self.assertEqual(first["kind"], "cashbook.correction_requested")
        self.call("director", "POST", f"notifications/{first['id']}/read")
        self.assertEqual(len(self.inbox("director2")), 1)
        self.call("operations", "POST", prefix + "decision", {"approved": True}, 403)
        self.assertEqual(self.inbox("sales2"), [])
        self.call("director", "POST", prefix + "decision", {"approved": True})
        self.assertEqual(self.inbox("sales2")[0]["kind"], "cashbook.correction_decided")
        self.assertEqual(self.inbox("sales"), [])

    def test_transfer_rbac(self):
        order = self.call(
            "coordinator",
            "POST",
            "orders",
            {
                "coordinator_id": self.ids["coordinator"],
                "channel": "dealer",
                "items": [{"sku": "X", "name": "Тест", "quantity": 2, "unit": "шт", "unit_price": 10}],
            },
            201,
        )
        shipment = self.call(
            "coordinator",
            "POST",
            f"orders/{order['id']}/shipments",
            {
                "method": "courier",
                "courier_id": self.ids["courier"],
                "items": [{"item_id": order["items"][0]["id"], "planned": 2}],
            },
            201,
        )
        req = self.call(
            "courier",
            "POST",
            f"shipments/{shipment['id']}/transfer-requests",
            {"target_id": self.ids["courier2"], "reason": "Смена маршрута"},
            201,
        )
        for user in ("director", "operations", "coordinator"):
            (n,) = self.inbox(user)
            self.assertEqual((n["kind"], n["entity_id"]), ("transfer.requested", shipment["id"]))
        for user in ("coordinator2", "courier", "courier2", "sales"):
            self.assertEqual(self.inbox(user), [])
        self.call("operations", "POST", f"transfer-requests/{req['id']}/decision", {"state": "approved"})
        self.assertEqual(self.inbox("courier2")[0]["kind"], "transfer.approved")
        self.assertEqual(self.inbox("courier"), [])

    def test_vapid_encrypted_delivery_and_expiry(self):
        for name in ("ok", "gone", "missing"):
            self.call("sales", "POST", "push/subscribe", device(name))
        self.call("director", "POST", "push/subscribe", device("unrelated"))
        def provider(request, **kwargs):
            response = Response()
            response.status_code = {"ok": 201, "gone": 410, "missing": 404}[request.url.split("/")[-1]]
            response._content = b""
            return response

        with patch("requests.Session.send", side_effect=provider) as transport:
            test = self.call("sales", "POST", "push/test")
            self.assertEqual(test["queued"], 3)
            self.assertEqual(test["server_subscriptions"], 3)
            self.assertCountEqual([r["http_status"] for r in test["devices"]], [201, 410, 404])
            self.assertFalse(test["sent"])
            self.call("sales", "POST", "push/test", status=429)
            self.assertFalse(push.deliver_one(push.settings()))
            self.assertEqual(transport.call_count, 3)
            for call in transport.call_args_list:
                request = call.args[0]
                self.assertFalse(call.kwargs["allow_redirects"])
                self.assertTrue(request.headers["Authorization"].startswith("vapid "))
                self.assertEqual(request.headers["Content-Encoding"], "aes128gcm")
                self.assertNotIn(test["notification_id"].encode(), request.body)
        with connect() as db:
            rows = db.execute(
                "SELECT endpoint,last_sent_at FROM web_push_subscriptions ORDER BY endpoint"
            ).fetchall()
        self.assertEqual([r["endpoint"].split("/")[-1] for r in rows], ["ok", "unrelated"])
        self.assertIsNotNone(rows[0]["last_sent_at"])
        self.assertIsNone(rows[1]["last_sent_at"])
        # A partial send is not a complete delivery.
        self.assertIsNone(self.inbox("sales")[0]["push_sent_at"])

    def test_immediate_push_success(self):
        self.call("sales", "POST", "push/subscribe", device("test"))
        with patch("api.push.webpush") as sender:
            sender.return_value.status_code = 201
            result = self.call("sales", "POST", "push/test")
            self.assertTrue(result["sent"])
            self.assertEqual(result["http_status"], 201)
            self.assertIsNone(result["error"])
            self.assertIsNotNone(self.inbox("sales")[0]["push_sent_at"])
            self.assertFalse(push.deliver_one(push.settings()))
            sender.assert_called_once()

    def test_event_retry_and_no_leak(self):
        self.call("sales", "POST", "push/subscribe", device("retry"))
        self.call(
            "director",
            "POST",
            "tasks",
            {"title": "Секретная информация", "owner_id": self.ids["sales"]},
            201,
        )
        with patch("api.push.webpush") as sender:
            sender.return_value.status_code = 503
            self.assertTrue(push.deliver_one(push.settings()))
            payload = json.loads(sender.call_args.kwargs["data"])
            self.assertEqual(payload["kind"], "task.created")
            self.assertNotIn("Секретная", payload["body"])
            self.assertFalse(push.deliver_one(push.settings()))
            self.assertIsNone(self.inbox("sales")[0]["push_sent_at"])
            with connect() as db:
                self.assertEqual(
                    db.execute("SELECT failed_count FROM web_push_subscriptions").fetchone()[
                        "failed_count"
                    ],
                    1,
                )
                db.execute("UPDATE web_push_deliveries SET next_attempt_at=now()")
            sender.return_value.status_code = 201
            self.assertTrue(push.deliver_one(push.settings()))
            self.assertIsNotNone(self.inbox("sales")[0]["push_sent_at"])

    def test_lifespan_drains_committed_jobs(self):
        self.call("sales", "POST", "push/subscribe", device("background"))
        with connect() as db:
            _, queued, _ = push.notify(db, "test", "Тест", None, None, recipient=self.ids["sales"])
            self.assertEqual(queued, 1)
        with patch("api.push.webpush", return_value=Response()) as sender:
            sender.return_value.status_code = 201
            self.enterContext(TestClient(app))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not self.inbox("sales")[0]["push_sent_at"]:
                time.sleep(0.05)
            self.assertIsNotNone(self.inbox("sales")[0]["push_sent_at"])
            sender.assert_called_once()

    def test_rollback_and_deactivation(self):
        self.call("sales", "POST", "push/subscribe", device("deactivate"))
        with connect() as db:
            push.notify(db, "test", "Тест", None, None, recipient=self.ids["sales"])
            db.rollback()
        self.assertEqual(self.inbox("sales"), [])
        self.assertFalse(push.deliver_one(push.settings()))
        with connect() as db:
            _, queued, _ = push.notify(db, "test", "Тест", None, None, recipient=self.ids["sales"])
            self.assertEqual(queued, 1)
        with connect() as db:
            db.execute("UPDATE staff SET active=false WHERE id=%s", (self.ids["sales"],))
        self.assertFalse(push.deliver_one(push.settings()))
        self.call("sales", "GET", "notifications", status=401)
