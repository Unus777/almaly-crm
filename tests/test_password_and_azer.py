"""Tests for voluntary password change and founder Azer provisioning."""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api.access import connect
from api.sources020 import initialize
from scripts import company
from scripts.bootstrap020 import bootstrap
from scripts.ensure_founder_azer import ensure_founder
from scripts.local import ROOT, temporary_cluster


def _read_creds(path: Path) -> dict[str, str]:
    pairs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            pairs[k.strip()] = v.strip()
    return pairs


class PasswordAndAzerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PG", "CRM_", "VAPID"))
        }
        cls.dsn = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        env["CRM_DATABASE_URL"] = cls.dsn
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        cls.tmpdir = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.seed_data = {
            "rows": [
                {"id": "r1", "number": "OZ-1", "channel": "Ozon", "driver": "Рашад", "delivery": True},
            ],
            "clients": [["Фирма Тест", "", "", "", "Чингиз"]],
            "warehouse": [["1", "2", "3", "4"]],
            "stock": [["1", "2", "3", "4", "5", "6", "7", "8"]],
            "books": {
                "office": [],
                "balashikha": [],
                "tver": [],
                "lyublino": [],
                "yauza": [],
            },
            "tasks": [],
            "sheetsAt": "2026-01-02T00:00:00+00:00",
            "ozonAt": "2026-01-02T00:00:00+00:00",
            "marketAt": "2026-01-02T00:00:00+00:00",
        }
        with connect() as db:
            initialize(db)
            bootstrap(db, cls.seed_data, cluster.home)
            db.execute("INSERT INTO company_sources020(data) VALUES(%s)", (Jsonb(cls.seed_data),))
        init_dir_pass = (cluster.home / "access" / "director.txt").read_text(encoding="utf-8").strip()
        cls.http = cls.enterClassContext(
            TestClient(company.create_app(unified=True), base_url="http://localhost")
        )

        # Complete director first-login password change so director has must_change_password=False.
        first = cls.http.post(
            "/api/auth/login", json={"login": "director", "password": init_dir_pass}
        )
        assert first.status_code == 200
        tok = first.json()["access_token"]
        cls.director_pass = "Director-Permanent-Pass-2026!"
        res = cls.http.post(
            "/api/auth/change-password",
            headers={"Authorization": f"Bearer {tok}"},
            json={"current_password": init_dir_pass, "new_password": cls.director_pass},
        )
        assert res.status_code == 204

    def _login(self, login: str, password: str, status: int = 200):
        resp = self.http.post("/api/auth/login", json={"login": login, "password": password})
        self.assertEqual(resp.status_code, status)
        if status != 200:
            return None
        body = resp.json()
        return {"Authorization": f"Bearer {body['access_token']}"}, body["user"]

    def test_voluntary_password_change_flow(self):
        # 1. Unauthenticated call is rejected.
        unauth = self.http.post(
            "/api/auth/change-password",
            json={"current_password": "any-password-123", "new_password": "New-Strong-Password-1!"},
        )
        self.assertEqual(unauth.status_code, 401)

        # Open two active sessions for director (must_change_password is already False).
        session1, user1 = self._login("director", self.director_pass)
        session2, _ = self._login("director", self.director_pass)
        self.assertFalse(user1["must_change_password"])

        # 2. Wrong current password -> 403.
        bad_cur = self.http.post(
            "/api/auth/change-password",
            headers=session1,
            json={"current_password": "Wrong-Current-Password!", "new_password": "New-Strong-Password-2!"},
        )
        self.assertEqual(bad_cur.status_code, 403)
        self.assertEqual(bad_cur.json().get("detail"), "wrong_password")

        # 3. Seven characters must fail without revoking either session.
        short_pw = self.http.post(
            "/api/auth/change-password",
            headers=session1,
            json={"current_password": self.director_pass, "new_password": "short12"},
        )
        self.assertEqual(short_pw.status_code, 422)

        # 4. Same password -> 422 password_unchanged.
        same_pw = self.http.post(
            "/api/auth/change-password",
            headers=session1,
            json={"current_password": self.director_pass, "new_password": self.director_pass},
        )
        self.assertEqual(same_pw.status_code, 422)
        self.assertEqual(same_pw.json().get("detail"), "password_unchanged")

        # 5. Valid voluntary password change -> 204 and revokes all existing sessions.
        next_pass = "NewPass8"
        ok = self.http.post(
            "/api/auth/change-password",
            headers=session1,
            json={"current_password": self.director_pass, "new_password": next_pass},
        )
        self.assertEqual(ok.status_code, 204)
        self.assertEqual(self.http.get("/api/auth/me", headers=session1).status_code, 401)
        self.assertEqual(self.http.get("/api/auth/me", headers=session2).status_code, 401)
        self._login("director", self.director_pass, status=401)

        # 6. Login with new password works and must_change_password stays False.
        session3, user3 = self._login("director", next_pass)
        self.assertFalse(user3["must_change_password"])
        self.assertEqual(self.http.get("/api/auth/me", headers=session3).status_code, 200)

        self.__class__.director_pass = next_pass

    def test_assistant_has_director_access_only_while_assigned(self):
        admin, _ = self._login("director", self.director_pass)
        endpoint = "/api/admin/staff"
        data = dict(login="lana", display_name="Лана", roles=["director_assistant"],
                    password="temporary-fixture")
        created = self.http.post(endpoint, headers=admin, json=data)
        self.assertEqual(created.status_code, 201)
        person = created.json()
        self.assertEqual(person["roles"], ["director", "director_assistant"])
        self.assertTrue(person["must_change_password"])
        first, _ = self._login("lana", data["password"])
        self.assertEqual(self.http.get(endpoint, headers=first).status_code, 403)
        changed = self.http.post("/api/auth/change-password", headers=first, json={
            "current_password": data["password"], "new_password": "Плитка42",
        })
        self.assertEqual(changed.status_code, 204)
        live, user = self._login("lana", "Плитка42")
        self.assertEqual(user["roles"], person["roles"])
        for path in (endpoint, "/api/cashbooks", "/api/company/access", "/api/warehouses"):
            response = self.http.get(path, headers=live)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.json(), self.http.get(path, headers=admin).json(), path)
        self.assertEqual(self.http.get("/api/company/board", headers=live).json()["profile"], "director")
        for path in ("/api/company/cabinets", "/api/staff?role=director", "/api/staff?role=director_assistant"):
            result = self.http.get(path, headers=admin)
            self.assertEqual(result.status_code, 200, path)
            ids = [row["id"] for row in result.json()]
            self.assertEqual(ids.count(person["id"]), 0 if "cabinets" in path else 1)
            if "director_assistant" in path:
                self.assertEqual(ids, [person["id"]])
        target = endpoint + "/" + person["id"]
        replay = self.http.patch(target, headers=admin, json={"roles": user["roles"]})
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["roles"], user["roles"])
        live, _ = self._login("lana", "Плитка42")
        demoted = self.http.patch(target, headers=admin, json={"roles": ["operations"]})
        self.assertEqual(demoted.json()["roles"], ["operations"])
        self.assertEqual(self.http.get(endpoint, headers=live).status_code, 401)
        limited, _ = self._login("lana", "Плитка42")
        self.assertEqual(self.http.get(endpoint, headers=limited).status_code, 403)
        self.assertEqual(self.http.patch(target, headers=limited, json={"roles": ["director_assistant"]}).status_code, 403)

    def test_failed_secret_output_does_not_leave_an_inaccessible_account(self):
        target = self.tmpdir / "preserve.txt"
        target.write_text("unchanged")
        with self.assertRaises(FileExistsError):
            ensure_founder(login="qa-existing-file", out_file=target)
        self.assertEqual(target.read_text(), "unchanged")
        with patch("scripts.ensure_founder_azer._write_secret_file", side_effect=OSError):
            with self.assertRaises(OSError):
                ensure_founder(login="qa-write-failed", out_file=self.tmpdir / "failed.txt")
        with connect() as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM staff WHERE login IN ('qa-existing-file','qa-write-failed')"
            ).fetchone())

    def test_ensure_founder_azer_and_equal_director_rights(self):
        out_dir = self.tmpdir / "founder"
        out_dir.mkdir(mode=0o700)
        out_file = out_dir / "azer.txt"

        # Symlink target must be rejected.
        link_path = out_dir / "symlink.txt"
        link_path.symlink_to(out_dir / "target.txt")
        with self.assertRaises(ValueError):
            ensure_founder(out_file=link_path)

        # Run via CLI to verify password is NEVER printed to stdout or stderr.
        env = os.environ.copy()
        env["CRM_DATABASE_URL"] = self.dsn
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.ensure_founder_azer", "--out-file", str(out_file)],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out_file.exists())
        mode = stat.S_IMODE(out_file.stat().st_mode)
        self.assertEqual(mode, 0o600)

        creds = _read_creds(out_file)
        self.assertEqual(creds["login"], "azer")
        initial_pw = creds["password"]
        self.assertGreaterEqual(len(initial_pw), 12)
        self.assertNotIn(initial_pw, proc.stdout)
        self.assertNotIn(initial_pw, proc.stderr)
        self.assertIn("created: login=azer", proc.stdout)

        # Second run is strictly idempotent: does not reset password or overwrite out_file.
        mtime_before = out_file.stat().st_mtime_ns
        proc2 = subprocess.run(
            [sys.executable, "-m", "scripts.ensure_founder_azer", "--out-file", str(out_file)],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertIn("exists: login=azer", proc2.stdout)
        self.assertEqual(out_file.stat().st_mtime_ns, mtime_before)
        self.assertEqual(_read_creds(out_file)["password"], initial_pw)

        # First login requires password change.
        azer_hdrs, azer_user = self._login("azer", initial_pw)
        self.assertEqual(azer_user["display_name"], "Азер")
        self.assertEqual(azer_user["roles"], ["director"])
        self.assertTrue(azer_user["must_change_password"])
        self.assertEqual(self.http.get("/api/admin/staff", headers=azer_hdrs).status_code, 403)

        # Change password on first login.
        azer_perm_pw = "Azer-Founder-Permanent-2026!"
        ch = self.http.post(
            "/api/auth/change-password",
            headers=azer_hdrs,
            json={"current_password": initial_pw, "new_password": azer_perm_pw},
        )
        self.assertEqual(ch.status_code, 204)

        # Compare Azer's director permissions directly with Mahal's (director).
        azer_live, azer_profile = self._login("azer", azer_perm_pw)
        mahal_live, mahal_profile = self._login("director", self.director_pass)

        self.assertFalse(azer_profile["must_change_password"])
        self.assertEqual(azer_profile["roles"], mahal_profile["roles"])
        self.assertEqual(azer_profile["warehouses"], mahal_profile["warehouses"])
        self.assertEqual(azer_profile["cashbooks"], mahal_profile["cashbooks"])

        # Same unified board profile, access channels, admin staff list, cashbooks.
        azer_board = self.http.get("/api/company/board", headers=azer_live)
        mahal_board = self.http.get("/api/company/board", headers=mahal_live)
        self.assertEqual(azer_board.status_code, 200)
        self.assertEqual(azer_board.json()["profile"], "director")
        self.assertEqual(azer_board.json()["profile"], mahal_board.json()["profile"])

        azer_acc = self.http.get("/api/company/access", headers=azer_live)
        mahal_acc = self.http.get("/api/company/access", headers=mahal_live)
        self.assertEqual(azer_acc.status_code, 200)
        self.assertEqual(azer_acc.json(), mahal_acc.json())

        azer_staff = self.http.get("/api/admin/staff", headers=azer_live)
        mahal_staff = self.http.get("/api/admin/staff", headers=mahal_live)
        self.assertEqual(azer_staff.status_code, 200)
        self.assertEqual(len(azer_staff.json()), len(mahal_staff.json()))

        azer_cb = self.http.get("/api/cashbooks", headers=azer_live)
        mahal_cb = self.http.get("/api/cashbooks", headers=mahal_live)
        self.assertEqual(azer_cb.status_code, 200)
        self.assertEqual(azer_cb.json(), mahal_cb.json())


if __name__ == "__main__":
    unittest.main()
