"""Run from repo root with PYTHONPATH=. .venv/bin/python tests/acceptance_012.py."""

import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

import uvicorn
from psycopg.conninfo import make_conninfo

from api.access import connect
from api.auth import password_hash
from scripts.local import temporary_cluster


def seed(password):
    users = {}
    with connect() as db:
        secret = password_hash(password)
        for label in (
            "director",
            "operations",
            "sales",
            "sales2",
            "coordinator",
            "warehouse",
            "warehouse2",
            "courier",
            "courier2",
            "cashier",
            "new",
        ):
            role = "sales" if label in ("cashier", "new") else label.rstrip("2")
            uid = db.execute(
                """INSERT INTO staff(identity_subject,display_name,login,password_hash,must_change_password)
                VALUES(%s,%s,%s,%s,%s) RETURNING id""",
                (label, label, label, secret, label == "new"),
            ).fetchone()["id"]
            users[label] = uid
            db.execute("INSERT INTO staff_roles VALUES(%s,%s)", (uid, role))
            if role == "warehouse":
                db.execute(
                    "INSERT INTO warehouse_staff SELECT id,%s FROM warehouses WHERE code=%s",
                    (uid, "tver" if label.endswith("2") else "balashikha"),
                )
            if label == "cashier":
                db.execute(
                    "INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code='yauza'",
                    (uid,),
                )
        for i, owner in enumerate(("sales", "sales2", "cashier")):
            cid = db.execute(
                "INSERT INTO clients(name,kind,manager_id) VALUES(%s,'dealer',%s) RETURNING id",
                (owner, users[owner]),
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO orders(client_id,coordinator_id,channel)
                SELECT %s,%s,'dealer' FROM generate_series(1,%s)""",
                (cid, users["coordinator"], 250 if not i else 1),
            )
        db.execute("""INSERT INTO order_items(order_id,sku,name,quantity,unit,unit_price)
            SELECT id,'T','Плитка',10,'уп.',100 FROM orders;
            INSERT INTO payments(order_id,amount,paid_on,method) SELECT id,10,current_date,'нал' FROM orders;
            UPDATE orders SET payment_state='partial';
            INSERT INTO document_versions(order_id,document_key,version,kind,storage_key,sha256)
            SELECT id,'лист',1,'packing','test',repeat('a',64) FROM orders;
            INSERT INTO warehouse_jobs(order_id,warehouse_id,document_version_id,ship_on)
            SELECT d.order_id,w.id,d.id,current_date FROM document_versions d JOIN orders o ON o.id=d.order_id
              JOIN warehouses w ON w.code=CASE WHEN o.number<=251 THEN 'balashikha' ELSE 'tver' END;
            INSERT INTO warehouse_job_items(job_id,order_id,item_id,planned)
            SELECT j.id,j.order_id,i.id,10 FROM warehouse_jobs j JOIN order_items i USING(order_id);
            INSERT INTO shipments(order_id,method,courier_id,warehouse_id,scheduled_on,address)
            SELECT o.id,'courier',s.id,j.warehouse_id,current_date,'Объект '||o.number
            FROM orders o JOIN warehouse_jobs j ON j.order_id=o.id
            JOIN staff s ON s.login=CASE WHEN o.number<=251 THEN 'courier' ELSE 'courier2' END;
            INSERT INTO shipment_items(shipment_id,order_id,item_id,planned)
            SELECT t.id,t.order_id,i.id,10 FROM shipments t JOIN order_items i USING(order_id);
            INSERT INTO activity(order_id,event_type) SELECT id,'order.created' FROM orders;""")


def main():
    for key in list(os.environ):
        if "VAPID" in key:
            os.environ.pop(key)
    with temporary_cluster() as cluster, socket.socket() as sock:
        cluster.migrate()
        os.environ["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        password = secrets.token_urlsafe(20)
        seed(password)
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config("api.rest:app", log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(0.1)
            assert server.started
            subprocess.run(
                ["node", Path(__file__).with_suffix(".cjs"), url],
                check=True,
                env={**os.environ, "QA_PASS": password},
                timeout=180,
            )
            with connect() as db:
                row = db.execute("""SELECT count(*) n,sum(amount) amount FROM payments
                    WHERE cashbook_entry_id IS NOT NULL""").fetchone()
                assert row["n"] == 2 and row["amount"] == 120, row
                assert (
                    db.execute(
                        "SELECT count(*) n FROM payments WHERE amount=33 AND cashbook_entry_id IS NULL"
                    ).fetchone()["n"]
                    == 1
                )
                print("Verified 120 RUB linked and 33 RUB direct, no duplicates")
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
