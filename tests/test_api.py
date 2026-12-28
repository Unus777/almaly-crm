import hashlib
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from api.access import connect
from api.rest import app
from scripts.local import temporary_cluster


class APIFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster=cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        dsn=make_conninfo(host=str(cluster.socket),user="crm_local",dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ,CRM_DATABASE_URL=dsn))
        cls.http=cls.enterClassContext(TestClient(app))
        cls.ids={}
        with connect() as db:
            cls.warehouses=[r["id"] for r in db.execute("SELECT id FROM warehouses ORDER BY code")]
            for label in ("director","operations","sales","sales2","coordinator","warehouse","courier","courier2","warehouse2"):
                uid=db.execute("INSERT INTO staff(identity_subject,display_name) VALUES (%s,%s) RETURNING id",(label,label)).fetchone()["id"]
                cls.ids[label]=str(uid)
                db.execute("INSERT INTO staff_roles VALUES(%s,%s)",(uid,label.rstrip("2")))
                db.execute("INSERT INTO api_tokens VALUES(%s,%s,now()+interval '1 hour')",(hashlib.sha256(label.encode()).hexdigest(),uid))
                if label.startswith("warehouse"):
                    db.execute("INSERT INTO warehouse_staff VALUES(%s,%s)",(cls.warehouses[int(label.endswith("2"))],uid))

    def call(self,role,verb,path,status=200,**body):
        response=self.http.request(verb,"/api/"+path,headers={"Authorization":"Bearer "+role},json=body or None)
        self.assertEqual(response.status_code,status,(verb,path,response.text))
        return response.json() if response.content else None

class BusinessAPI(APIFixture):
    def test_roles_and_sales(self):
        self.assertEqual(self.http.get("/api/auth/me").status_code,401)
        for role in self.ids:
            self.assertEqual(self.call(role,"GET","auth/me")["roles"],[role.rstrip("2")])
        client=self.call("sales","POST","clients",201,name="Дилер",kind="dealer",phone="+7 (999) 111-22-33",inn="1234567890")
        cid=client["id"]
        for fields in [dict(phone="89991112233"),dict(inn="1234567890")]:
            self.call("sales2","POST","clients",409,name="Дубль",kind="dealer",**fields)
        self.assertEqual(self.call("sales2","GET","clients"),[])
        for role in ["sales2","warehouse","courier"]:
            self.call(role,"GET","clients/"+cid,404)
        self.call("sales2","PATCH","clients/"+cid,404,name="Чужой")
        did=self.call("sales","POST","deals",201,client_id=cid)["id"]
        self.call("sales","PATCH","deals/"+did,stage="interested")
        self.call("sales","POST",f"deals/{did}/handoff",201,coordinator_id=self.ids["coordinator"])
        self.call("coordinator","POST",f"deals/{did}/accept")
        self.call("operations","GET","deals/"+did)
        self.call("sales","DELETE","deals/"+did,204)
        self.call("sales","DELETE","clients/"+cid,204)
        self.call("sales","GET","clients/"+cid,404)

    def test_order_workflow(self):
        order=self.call("coordinator","POST","orders",201,channel="dealer",coordinator_id=self.ids["coordinator"],
                        items=[dict(sku="T",name="Плитка",unit="уп",quantity=10,unit_price=50)])
        oid=order["id"]
        item=order["items"][0]["id"]
        root=f"orders/{oid}/"
        payload=dict(document_key="packing",kind="packing",sha256="f"*64,storage_key="docs/v1",packs_text="10 уп",weight_kg=240)
        doc=self.call("coordinator","POST",root+"documents",201,**payload)
        self.call("coordinator","POST",root+"documents",409,**payload)
        self.assertEqual(self.call("director","POST",root+"documents",201,**(payload|{"sha256":"e"*64}))["version"],2)
        with self.assertRaises(Exception) as err,connect() as db:
            db.execute("UPDATE document_versions SET packs_text='x' WHERE id=%s",(doc["id"],))
        self.assertEqual(err.exception.sqlstate,"23514")
        plan=[dict(item_id=item,planned=10)]
        job=self.call("coordinator","POST",root+"warehouse-jobs",201,warehouse_id=str(self.warehouses[0]),
                      ship_on="2026-12-17",document_version_id=doc["id"],items=plan)
        self.call("warehouse2","GET","warehouse-jobs/"+job["id"],404)
        self.call("warehouse","PATCH","warehouse-jobs/"+job["id"],state="accepted")
        for state in ("picking","packed","shipped"):
            self.call("warehouse","PATCH","warehouse-jobs/"+job["id"],state=state)
        for amount,expected in [(100,"partial"),(400,"paid")]:
            self.call("coordinator","POST",root+"payments",201,amount=amount,method="bank",paid_on="2026-12-17")
            self.assertEqual(self.call("coordinator","GET","orders/"+oid)["payment_state"],expected)
        shipment=self.call("coordinator","POST",root+"shipments",201,items=plan,method="courier",
                           courier_id=self.ids["courier"],base_rub=500,rate_per_km=10,distance_km=15)
        self.assertEqual(float(shipment["payout_rub"]),650)
        key="shipments/"+shipment["id"]
        self.call("courier2","GET",key,404)
        self.call("operations","PUT",key+"/courier",409,mode="automatic",courier_id=self.ids["courier2"])
        req=self.call("courier","POST",key+"/transfer-requests",201,target_id=self.ids["courier2"],reason="Маршрут")
        self.call("courier","POST","transfer-requests/"+req["id"]+"/decision",403,state="approved")
        self.call("operations","POST","transfer-requests/"+req["id"]+"/decision",state="approved")
        self.call("courier","GET",key,404)
        self.assertEqual(self.call("courier2","POST",key+"/receipt",delivered={item:6})["state"],"partial")
        self.call("coordinator","POST",root+"shipments",409,items=[dict(item_id=item,planned=5)],method="pickup")
        self.call("coordinator","POST",root+"shipments",201,items=[dict(item_id=item,planned=4)],method="pickup")
        self.assertGreater(len(self.call("coordinator","GET","activity?order_id="+oid)),3)

    def test_tasks(self):
        task=self.call("director","POST","tasks",201,title="Сверить",owner_id=self.ids["sales"],due_at="2020-01-02T15:00:00Z")
        self.call("operations","POST","tasks",201,title="Подзадача",parent_id=task["id"],owner_id=self.ids["sales2"])
        self.call("sales2","GET","tasks/"+task["id"],404)
        self.assertEqual(len(self.call("sales","GET","tasks?overdue=true")),1)
        self.call("sales","PATCH","tasks/"+task["id"],state="done")
        self.assertEqual(self.call("sales","GET","tasks?overdue=true"),[])
