"""Temporary PostgreSQL only. No live account or outside service."""

import hashlib
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.managers020 import router
from scripts.local import temporary_cluster


class ManagersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cls.enterClassContext(
            patch.dict(
                os.environ,
                CRM_DATABASE_URL=make_conninfo(
                    host=str(cluster.socket), user="crm_local", dbname="postgres"
                ),
            )
        )
        app = FastAPI()
        app.include_router(router)
        cls.http = cls.enterClassContext(TestClient(app))
        cls.staff = {}
        cls.clients = {}
        with connect() as db:
            for role in [
                "director",
                "operations",
                "sales",
                "sales2",
                "tel",
                "warehouse",
                "coordinator",
                "courier",
            ]:
                uid = db.execute(
                    "INSERT INTO staff(identity_subject,display_name) VALUES(%s,%s) RETURNING id",
                    (role, role),
                ).fetchone()["id"]
                cls.staff[role] = uid
                db.execute(
                    "INSERT INTO staff_roles VALUES(%s,%s)",
                    (uid, "sales" if role in {"sales2", "tel"} else role),
                )
                db.execute(
                    "INSERT INTO api_tokens(digest,staff_id,expires_at) VALUES (%s,%s,now()+interval '1 hour')",
                    (hashlib.sha256(role.encode()).hexdigest(), uid),
                )
            for role in ("sales", "sales2"):
                # Same text but distinct keys. No order may leak through name matching.
                cls.clients[role] = db.execute(
                    """INSERT INTO clients(name,kind,manager_id)
                   VALUES ('Партнёр','Дилер',%s) RETURNING id""",
                    (cls.staff[role],),
                ).fetchone()["id"]
            db.execute(
                "UPDATE clients SET phone='+7 (000) 555-22-55' WHERE id=%s",
                (cls.clients["sales"],),
            )
            db.execute(
                """INSERT INTO clients(name,kind,manager_id,archived)
                VALUES ('Архив','Дилер',%s,true)""",
                (cls.staff["sales"],),
            )
            db.execute(
                """INSERT INTO clients(name,kind,manager_id)
                VALUES ('Второй партнёр','Дилер',%s)""",
                (cls.staff["sales"],),
            )
            deal = db.execute(
                """INSERT INTO deals(client_id,manager_id,stage,amount_rub)
                VALUES (%s,%s,'negotiation',100) RETURNING id""",
                (cls.clients["sales"], cls.staff["sales2"]),
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO deals(client_id,manager_id,archived)
                VALUES (%s,%s,true)""",
                (cls.clients["sales2"], cls.staff["sales2"]),
            )
            cls.direct = db.execute(
                "INSERT INTO orders(channel,client_id) VALUES('Дилер',%s) RETURNING id",
                (cls.clients["sales"],),
            ).fetchone()["id"]
            cls.linked = db.execute(
                """INSERT INTO orders(channel,client_id,deal_id)
                VALUES('Дилер',%s,%s) RETURNING id""",
                (cls.clients["sales"], deal),
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO order_items(order_id,sku,name,quantity,unit_price,unit)
               VALUES (%s,'test','item',3,25.5,'уп')""",
                (cls.linked,),
            )
            db.execute("INSERT INTO orders(channel) VALUES('Ozon')")
            db.execute(
                """INSERT INTO activity(actor_id,event_type,client_id,details)
                VALUES (%s,'client.comment',%s,'{"comment":"Договор","private":"hidden"}')""",
                (cls.staff["sales2"], cls.clients["sales"]),
            )
            db.execute(
                """INSERT INTO activity(actor_id,event_type,deal_id)
                VALUES (%s,'deal.updated',%s)""",
                (cls.staff["sales2"], deal),
            )
            db.execute(
                """INSERT INTO activity(actor_id,event_type,order_id) VALUES (%s,'order.created',%s)""",
                (cls.staff["coordinator"], cls.linked),
            )

    def get(self, role="director", key="", **params):
        headers = {"Authorization": "Bearer " + role} if role else {}
        return self.http.get(
            "/api/company/managers" + ("/" + str(self.staff[key]) if key else ""),
            headers=headers,
            params=params,
        )

    def test_leads_only(self):
        for key in ("", "sales"):
            self.assertEqual(self.get(None, key).status_code, 401)
            for role in (
                "sales",
                "sales2",
                "tel",
                "warehouse",
                "courier",
                "coordinator",
            ):
                self.assertEqual(self.get(role, key).status_code, 403)
        self.assertEqual(self.get(key="tel").status_code, 404)
        for role in ("operations", "director"):
            result = self.get(role).json()
            self.assertEqual([x["code"] for x in result], ["sales2", "sales"])
            self.assertEqual([x["clients"] for x in result], [1, 2])
            self.assertEqual([x["orders"] for x in result], [1, 1])
            self.assertEqual([x["deals"] for x in result], [1, 0])
            self.assertEqual([x["activity"] for x in result], [2, 0])

    def test_assignment(self):
        for key, order, amount in [
            ("sales", self.direct, None),
            ("sales2", self.linked, 76.5),
        ]:
            data = self.get(key=key, tab="orders").json()
            self.assertEqual(data["total"], 1)
            self.assertEqual(data["items"][0]["id"], str(order))
            self.assertEqual(data["items"][0]["total_rub"], amount)
        self.assertEqual(self.get(key="sales", tab="deals").json()["total"], 0)
        self.assertEqual(
            self.get(key="sales2", tab="deals").json()["items"][0]["stage"],
            "Переговоры",
        )
        activity = self.get(key="sales2", tab="activity").json()
        self.assertEqual(activity["total"], 2)
        self.assertNotIn("hidden", str(activity))
        self.assertEqual(activity["items"][0]["client"], "Партнёр")
        self.assertEqual(self.get(key="sales", tab="activity").json()["items"], [])

    def test_search_and_paging(self):
        self.assertEqual(self.get(key="sales", q="пАРТнЁр").json()["total"], 2)
        self.assertEqual(self.get(key="sales", q="%").json()["total"], 0)
        self.assertEqual(self.get(key="sales", q="55522").json()["total"], 1)
        self.assertEqual(self.get(key="sales2", q="55522").json()["total"], 0)
        self.assertEqual(
            self.get(key="sales2", tab="activity", q="договор").json()["total"], 1
        )
        page = self.get(key="sales", limit=1).json()
        next_page = self.get(key="sales", limit=1, offset=1).json()
        self.assertEqual(page["total"], 2)
        self.assertNotEqual(page["items"][0]["id"], next_page["items"][0]["id"])
        empty_page = self.get(key="sales", limit=1, offset=2).json()
        self.assertEqual(empty_page["total"], 2)
        self.assertEqual(empty_page["items"], [])
        for params in (
            {"tab": "unknown"},
            {"limit": 101},
            {"offset": -1},
            {"q": "x" * 121},
        ):
            self.assertEqual(self.get(key="sales", **params).status_code, 422)
