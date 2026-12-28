import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts.company import create_app


@patch.dict(
    os.environ,
    CRM_DOMAIN="192.0.2.1",
    CRM_PUBLIC_DOMAIN="crm.example.org",
    CRM_DATABASE_URL="host=/nonexistent dbname=test",
)
class DomainTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("api.access.connect"))

    def test_domain_and_ip_preserve_origin_checks(self):
        app = create_app(unified=True)
        for host in ("crm.example.org", "192.0.2.1"):
            origin = "https://" + host
            client = TestClient(app, base_url=origin)
            self.assertEqual(client.get("/api.js").status_code, 200)
            self.assertEqual(
                client.get(
                    "/api.js", headers={"Host": "other.example.org"}
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/api/bridge/status", headers={"Origin": origin}
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/api/auth/login", headers={"Origin": "https://other.example.org"}
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    "/api/auth/login", headers={"Origin": origin}, json={}
                ).status_code,
                422,
            )

    def test_alias_is_optional_and_cannot_disable_host_checks(self):
        os.environ["CRM_PUBLIC_DOMAIN"] = ""
        client = TestClient(
            create_app(unified=True), base_url="https://crm.example.org"
        )
        self.assertEqual(client.get("/api.js").status_code, 400)
        os.environ["CRM_PUBLIC_DOMAIN"] = "*"
        with self.assertRaises(ValueError):
            create_app(unified=True)
