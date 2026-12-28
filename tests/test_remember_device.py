"""Remembered sign-in on an isolated CRM database, with real cookies and revocation."""

import os
import secrets
import unittest
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.auth import StaffCreate, save_staff
from api.sources020 import initialize
from scripts import company
from scripts.bootstrap_director import bootstrap
from scripts.local import temporary_cluster


ORIGIN = "https://localhost"
COOKIE = "__Host-almaly-crm"
MONTH = timedelta(days=30)
SHIFT = timedelta(hours=8)


class RememberDeviceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CRM_", "PG", "VAPID"))}
        env["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        with connect() as db:
            initialize(db)
        cls.password = secrets.token_urlsafe(24)
        bootstrap("director", "Директор", cls.password)
        cls.app = company.create_app(unified=True)

    def setUp(self):
        self.http = self.enterContext(TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}))

    def employee(self, login, *, first_login=False):
        with connect() as db:
            return save_staff(db, StaffCreate(
                login=login, display_name=login, password=self.password, roles=["sales"],
                must_change_password=first_login,
            ))["id"]

    def login(self, login="director", *, remember=True, duration=MONTH, password=None, client=None):
        http = client or self.http
        data = {"login": login, "password": password or self.password}
        if remember is not None:
            data["remember"] = remember
        response = http.post("/api/auth/login", json=data)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["token_type"], "Bearer")
        self.assertEqual(body["user"]["login"], login)
        expires = datetime.fromisoformat(body["expires_at"])
        self.assertAlmostEqual(expires - datetime.now(UTC), duration, delta=timedelta(seconds=10))
        token = body["access_token"]
        if duration == MONTH:
            self.assertTrue(token.startswith("device.") and len(token) > len("device."))
            cookie = SimpleCookie(response.headers["set-cookie"])[COOKIE]
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual(cookie["samesite"].lower(), "strict")
            self.assertEqual(cookie["path"], "/")
            self.assertFalse(cookie["domain"])
            self.assertEqual(int(cookie["max-age"]), int(MONTH.total_seconds()))
            self.assertTrue(cookie.value and cookie.value not in response.text)
        else:
            self.assertFalse(token.startswith("device."))
            self.assertNotIn(COOKIE, http.cookies)
        auth = {"Authorization": "Bearer " + token}
        me = http.get("/api/auth/me", headers=auth)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["login"], login)
        return auth

    def test_device_requires_both_parts_and_rejects_stale_tab(self):
        self.employee("second")
        first = self.login()
        self.assertEqual(self.http.get("/api/auth/me").status_code, 401)
        self.assertEqual(self.http.get("/api/auth/me", headers={**first, "Cookie": ""}).status_code, 401)
        second = self.login("second")
        self.assertEqual(self.http.get("/api/auth/me", headers=first).status_code, 401)
        self.assertEqual(self.http.post("/api/auth/logout", headers=first).status_code, 401)
        self.assertEqual(self.http.get("/api/auth/me", headers=second).json()["login"], "second")

    def test_default_and_http_logins_keep_short_bearer(self):
        self.login(remember=None, duration=SHIFT)
        self.login(remember=False, duration=SHIFT)
        origin = "http://localhost"
        with TestClient(self.app, base_url=origin, headers={"Origin": origin}) as plain:
            self.login(client=plain, duration=SHIFT)

    def test_standalone_api_does_not_remember(self):
        from api.rest import app

        with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as standalone:
            self.login(client=standalone, duration=SHIFT)

    def test_first_login_cannot_persist_before_password_change(self):
        self.employee("first", first_login=True)
        auth = self.login("first", duration=SHIFT)
        self.assertEqual(self.http.get("/api/clients", headers=auth).status_code, 403)
        new = secrets.token_urlsafe(24)
        changed = self.http.post("/api/auth/change-password", headers=auth,
                                 json={"current_password": self.password, "new_password": new})
        self.assertEqual(changed.status_code, 204)
        self.login("first", password=new)

    def test_logout_clears_cookie_and_revokes_remembered_session(self):
        auth = self.login()
        replay = {**auth, "Cookie": f"{COOKIE}={self.http.cookies[COOKIE]}"}
        self.assertEqual(self.http.post("/api/auth/logout", headers=auth).status_code, 204)
        self.assertNotIn(COOKIE, self.http.cookies)
        self.assertEqual(self.http.get("/api/auth/me", headers=replay).status_code, 401)

    def test_password_change_revokes_all_devices_even_with_saved_cookie(self):
        self.employee("changing")
        with TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as other:
            old = self.login("changing", client=other)
            current = self.login("changing")
            replay = {**current, "Cookie": f"{COOKIE}={self.http.cookies[COOKIE]}"}
            result = self.http.post("/api/auth/change-password", headers=current,
                                    json={"current_password": self.password,
                                          "new_password": secrets.token_urlsafe(24)})
            self.assertEqual(result.status_code, 204)
            self.assertEqual(other.get("/api/auth/me", headers=old).status_code, 401)
            self.assertEqual(self.http.get("/api/auth/me", headers=replay).status_code, 401)

    def test_deactivation_revokes_device_even_after_reactivation(self):
        uid = self.employee("deactivated")
        director = self.login(remember=None, duration=SHIFT)
        auth = self.login("deactivated")
        for active in (False, True):
            change = self.http.patch(f"/api/admin/staff/{uid}", headers=director, json={"active": active})
            self.assertEqual(change.status_code, 200)
            self.assertEqual(self.http.get("/api/auth/me", headers=auth).status_code, 401)

    def test_expired_device_is_rejected_server_side(self):
        uid = self.employee("expiring")
        auth = self.login("expiring")
        with connect() as db:
            row = db.execute(
                "SELECT expires_at - now() AS ttl FROM api_tokens WHERE staff_id=%s", (uid,)
            ).fetchone()
            self.assertAlmostEqual(row["ttl"], MONTH, delta=timedelta(seconds=10))
            db.execute("UPDATE api_tokens SET expires_at=now()-interval '1 second' WHERE staff_id=%s", (uid,))
        self.assertEqual(self.http.get("/api/auth/me", headers=auth).status_code, 401)
