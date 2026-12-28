import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.rest import app
from scripts.local import ROOT, temporary_cluster


class CashbooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cluster = cls.enterClassContext(temporary_cluster())
        cluster.migrate()
        cluster.migrate()
        dsn = make_conninfo(host=str(cluster.socket), user="crm_local", dbname="postgres")
        cls.enterClassContext(patch.dict(os.environ, CRM_DATABASE_URL=dsn))
        cls.http = cls.enterClassContext(TestClient(app))
        with connect() as db:
            for name in ("director", "operations", "sales", "other", "outsider"):
                uid = db.execute("""INSERT INTO staff(identity_subject,display_name)
                                    VALUES(%s,%s) RETURNING id""", (name,name)).fetchone()["id"]
                role = name if name in ("operations","director") else "sales"
                db.execute("INSERT INTO staff_roles VALUES(%s,%s)",(uid,role))
                if name in ("sales","other"):
                    db.execute("INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code='yauza'",(uid,))
                db.execute("INSERT INTO api_tokens VALUES(%s,%s,now()+interval '1 hour')",
                           (hashlib.sha256(name.encode()).hexdigest(),uid))

    def setUp(self):
        with connect() as db:
            db.execute("TRUNCATE payments,cashbook_receipts,cashbook_entries,cashbook_months,cashbook_journal")
            db.execute("UPDATE cashbooks SET opening_safe_rub=0,opening_elec_rub=0")

    def call(self, verb, path, role="sales", expected=200, **body):
        response = self.http.request(verb, "/api/"+path, headers={"Authorization":"Bearer "+role}, json=body or None)
        self.assertEqual(response.status_code,expected,(verb,path,response.text))
        return response.json()

    def add(self, amount, day="2026-12-15", code="yauza", role="sales", **data):
        body = dict(entry_date=day,op_type="income" if amount>0 else "expense",
                    category="Продажа" if amount>0 else "Прочий расход",
                    income_rub=max(amount,0),expense_rub=max(-amount,0),order_number="ЦБ-1")
        return self.call("POST",f"cashbooks/{code}/entries",role,201,**(body|data))

    def statement(self, year=2026, month=12, code="yauza", role="sales"):
        return self.call("GET",f"cashbooks/{code}/entries?year={year}&month={month}",role)

    def check_numbers(self, result, **expected):
        for key,value in expected.items():
            self.assertEqual(Decimal(result[key]),Decimal(str(value)),key)

    def test_rbac_migration_and_web(self):
        self.assertEqual(self.http.get("/health/ready").status_code,200)
        self.assertEqual(self.http.get("/api/cashbooks").status_code,401)
        for role in ("director","operations"):
            self.assertEqual({b["code"] for b in self.call("GET","cashbooks",role)},
                             {"balashikha","yauza","lyublino","tver","office"})
        self.assertEqual(self.call("GET","cashbooks","outsider"),[])
        self.assertEqual([b["code"] for b in self.call("GET","cashbooks")],["yauza"])
        self.call("GET","cashbooks/office/entries?year=2026&month=12",expected=404)
        self.call("POST","cashbooks/tver/entries",expected=404,op_type="income",
                  entry_date="2026-12-01",income_rub=1,category="Продажа")
        self.call("GET","cashbooks/summary?year=2026&month=13",expected=422)
        self.call("POST","cashbooks/yauza/entries",expected=422,op_type="income",
                  entry_date="2026-12-01",income_rub=1,expense_rub=1,category="Продажа")
        for origin,expected in [("http://localhost:5173",200),("http://127.0.0.1:3000",200),
                                ("http://localhost.invalid:3000",400)]:
            r=self.http.options("/api/cashbooks",headers={"Origin":origin,
                "Access-Control-Request-Method":"GET","Access-Control-Request-Headers":"authorization"})
            self.assertEqual(r.status_code,expected)
        if (ROOT/"web/index.html").exists():
            self.assertEqual(self.http.get("/").content,(ROOT/"web/index.html").read_bytes())
            self.assertEqual(self.http.get("/api.js").status_code,200)
        self.assertEqual(self.http.get("/db/migrations/001_core.sql").status_code,404)

    def test_months_and_totals(self):
        with connect() as db:
            db.execute("UPDATE cashbooks SET opening_safe_rub=10.50,opening_elec_rub=4 WHERE code='yauza'")
        self.add(100,day="2026-10-01",pay_method="нал")
        self.add(1000, m2="5.125", pay_method="перевод")
        self.add(-100, category="Инкассация (Марьям)",m2="0.125")
        self.add(50,category="Электронные → сейф",pay_method="эквайринг")
        self.add(-30,category="Сейф → электронные")
        for method in ("эквайринг","По счету","на счёт","оплата с счета"):
            self.add(20,category="Доставка",pay_method=method)
        self.add(-10,pay_method="По счету")
        dec=self.statement()
        self.check_numbers(dec["summary"],opening_safe=110.50,opening_elec=4,closing_safe=1030.50,
                           closing_elec=54,revenue=1000,m2_net=5,avg_price_m2=200,inkass_maryam=100,expenses_total=110)
        self.check_numbers(dec["entries"][2],safe_delta=50,elec_delta=-50,balance_after=1060.50)
        self.check_numbers(self.statement(2027,1)["summary"],opening_safe=1030.50,opening_elec=54)
        path="cashbooks/yauza/months/2026/12"
        self.call("PATCH",path,expected=403,transfers_electronic=True)
        self.call("PATCH",path,"operations",transfers_electronic=True)
        self.add(25,day="2027-01-01",pay_method="перевод",order_number=None)
        jan=self.statement(2027,1)
        self.check_numbers(jan["summary"],opening_safe=30.50,opening_elec=1054,closing_safe=55.50,row_errors=1)
        self.assertEqual(jan["entries"][0]["row_error"],"нет № заказа")
        self.check_numbers(self.statement(2028,2)["summary"],opening_safe=55.50,opening_elec=1054)
        self.add(-200,day="2027-01-01",code="office",role="director",pay_method="эквайринг")
        self.add(300,day="2027-01-01",code="tver",role="director",m2=3)
        all_books=self.call("GET","cashbooks/summary?year=2027&month=1","operations")
        self.assertTrue(all_books["totals"]["negative_safe"])
        self.check_numbers(all_books["totals"],closing_safe=155.50,closing_elec=1054,revenue=325,avg_price_m2=108)
        self.check_numbers(self.call("GET","cashbooks/summary?year=2027&month=1")["totals"],closing_safe=55.50)
        self.assertEqual(len(all_books["cashbooks"]),5)

    def test_corrections_and_journal(self):
        row=self.add(100)
        path="cashbook-entries/"+row["id"]
        self.call("PATCH",path,expected=403,income_rub=120)
        self.call("POST",path+"/correction-request","outsider",404,reason="test")
        self.call("POST",path+"/correction-request",reason="Ошибочная сумма")
        self.call("POST",path+"/correction-decision","operations",403,approved=True)
        self.call("POST",path+"/correction-decision","director",approved=False)
        self.call("PATCH",path,expected=403,income_rub=120)
        self.call("POST",path+"/correction-request",reason="Сверка")
        self.call("POST",path+"/correction-decision","director",approved=True)
        self.call("PATCH",path,"other",403,income_rub=120)
        self.call("PATCH",path,expected=422,income_rub=0)
        def edit(amount):
            return self.http.patch("/api/"+path,headers={"Authorization":"Bearer sales"},
                                   json={"income_rub":amount}).status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(edit,[120,130])),[200,403])
        self.call("PATCH",path,"director",income_rub=150)
        self.check_numbers(self.statement(2027,1)["summary"],opening_safe=150)
        with connect() as db:
            records=db.execute("""SELECT * FROM cashbook_journal WHERE entity='cashbook_entries' ORDER BY id""").fetchall()
            self.assertEqual(len(records),7)
            self.assertTrue(all(x["actor_id"] for x in records))
            self.assertEqual(records[-1]["current_data"]["income_rub"],150)
            db.execute("UPDATE cashbook_months SET closed=true WHERE year=2026")
        self.call("PATCH",path,"director",409,income_rub=200)
        for stmt in ("DELETE FROM cashbook_entries","UPDATE cashbook_entries SET fix_approved=true",
                     "UPDATE cashbook_entries SET income_rub=5"):
            with self.assertRaises(psycopg.errors.CheckViolation),connect() as db:
                db.execute(stmt)

    def test_posting_guard_and_month_boundaries(self):
        self.add(75, day="2028-02-29", code="lyublino", role="operations", pay_method="перевод")
        statement = self.statement(2028, 3, "lyublino", "director")
        self.check_numbers(statement["summary"], opening_safe=0, opening_elec=75)
        row = self.add(20)
        with self.assertRaises(psycopg.errors.CheckViolation), connect() as db:
            db.execute("SELECT set_config('crm.cashbook_token',%s,true)", (hashlib.sha256(b"sales").hexdigest(),))
            db.execute("DELETE FROM cashbook_entries WHERE id=%s", (row["id"],))
        with self.assertRaises(psycopg.errors.CheckViolation), connect() as db:
            db.execute("DELETE FROM cashbook_journal")
        self.call("PATCH", "cashbook-entries/"+row["id"], "director", entry_date="2027-01-01")
        self.check_numbers(self.statement()["summary"], closing_safe=0)
        self.check_numbers(self.statement(2027,1)["summary"], opening_safe=0,closing_safe=20)

    def test_existing_form(self):
        row=self.call("POST","cashbooks/yauza/entries",expected=201,id="cb-123",branch="yauza",
                      year=2026,month=12,date="2026-12-01",op="приход",cat="Продажа",
                      payMethod="нал",income=50,expense=0,fixRequested=False,fixApproved=False,author="Директор")
        self.assertNotEqual(row["id"],"cb-123")
        self.assertEqual(row["author_id"],self.call("GET","auth/me")["id"])
