"""Run with python -m tests.company020_ui. No production cluster or source calls."""

import json
import os
import socket
import subprocess
import threading
import time

import uvicorn
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from api.access import connect
from api.sources020 import initialize
from scripts import company
from scripts.bootstrap020 import bootstrap
from scripts.local import ROOT, temporary_cluster


def snapshot():
    def order(number, channel, driver="", **extras):
        return {
            "id": number,
            "number": number,
            "name": f"Получатель {number}",
            "driver": driver,
            "channel": channel,
            "delivery": bool(driver),
            "day": "2026-03-16",
            "active": True,
            "address": f"Тестовый адрес {number}",
            "status": "delivering",
            "items": [{"name": "Плитка", "qty": 2, "offer": "ABC-002", "packs": 2,
                       "sqm": "2.88", "kg": "57.6", "wh": "Балашиха"}],
            **extras,
        }

    stamp = "2026-03-16 13:15:00 UTC"
    return {
        "sheetsAt": stamp,
        "marketAt": stamp,
        "ozonAt": stamp,
        "month": "Март",
        "clients": [
            ["Клиент А", "Контакт 1", "79990000001", "Адрес 1", "Чингиз"],
            ["Клиент Б", "Контакт 2", "79990000002", "Адрес 2", "Эмиль"],
            ["Клиент В", "Контакт 3", "79990000003", "Адрес 3", "Эмиль"],
            ["Клиент Г", "Контакт 4", "", "", ""],
        ],
        "rows": [
            order(
                "YM-01",
                "Яндекс Маркет",
                "Рашад",
                cb="ЦБ-111",
                pt=[37.63, 55.73],
                different=True,
                market="awaiting_deliver",
                doc={"name": "YM-01.pdf"},
            ),
            order("YM-02", "Яндекс Маркет", "Михаил", status="delivered", active=False),
            order("YM-03", "Яндекс Маркет"),
            order("OZ-01", "Ozon", "Рашад"),
            order("DL-01", "Дилеры", "Михаил", phone="+79990000002"),
            order("DL-02", "Заявки"),
        ],
        "books": {
            name: [["16.03", name, "Приход", "Продажа", "Тест", 2, "Карта", 100, 0, 0]]
            for name in ("balashikha", "office", "tver", "yauza", "lyublino")
        },
        "warehouse": [["16.03", "ВН-1", "Да", "Нет"]],
        "stock": [["SKU-A", "Плитка А", "60x60", "Мат", 5, 6, 1, 2]],
        "tasks": [["16.03", "Связаться с клиентом", "17.03", "Эмиль", "new"]],
    }


def setup(home):
    from datetime import UTC, datetime

    from api import courier026, exchange021
    from scripts import logistics024
    from scripts.company_read import identifier

    os.environ["CRM_COURIER_026"] = "1"
    data = snapshot()
    data["sheetsAt"] = datetime.now(UTC).isoformat()
    dl = next(row for row in data["rows"] if row["number"] == "DL-01")
    dl.update(id=identifier("Дилеры", "DL-01"), status="Новый", pt=[37.63, 55.7])
    data["exchange_versions"] = {"DL-01": {"cid": "c2", "ver": "7", "blocked": False}}
    with connect() as db:
        initialize(db)
        result = bootstrap(db, data, home)
        logistics024.reconcile(db, data)
        exchange021.registry(db, [{"id": "c2", "name": "Михаил"}])
        courier026.refresh(db, data, initial=True)
        if result["staff_created"] != 15 or result["created"] != 3:
            raise RuntimeError("Unexpected synthetic account setup")
        db.execute("INSERT INTO company_sources020(data) VALUES(%s)", (Jsonb(data),))
        db.execute("""INSERT INTO deals(manager_id,client_id,stage,requirement,amount_rub)
                   SELECT manager_id,id,'negotiation','Тестовая сделка',1500
                   FROM clients WHERE name='Клиент Б'""")
        db.execute("""INSERT INTO orders(channel,client_id,deal_id)
                   SELECT 'Дилер',client_id,id FROM deals""")
        db.execute("""INSERT INTO activity(actor_id,event_type,deal_id)
                   SELECT manager_id,'deal.created',id FROM deals""")
    return {f.stem: f.read_text().strip() for f in (home / "access").glob("*.txt")}


def main():
    for key in list(os.environ):
        if key.startswith(("PG", "CRM_", "VAPID")):
            del os.environ[key]
    with temporary_cluster() as cluster, socket.socket() as sock:
        os.environ["CRM_DATABASE_URL"] = make_conninfo(
            host=str(cluster.socket), user="crm_local", dbname="postgres"
        )
        cluster.migrate()
        access = setup(cluster.home)
        ux_check = os.getenv("TEST_UX039") == "1"
        if os.getenv("TEST_CABINETS_ONLY") or ux_check:
            # Exercise a 5 -> 3 branch upgrade with the original 15 staff identities.
            from scripts.bootstrap020 import archive_closed_points

            os.environ["CRM_REPORTS_021"] = "1"
            with connect() as db:
                archive_closed_points(db)
        if os.getenv("TEST_YUNUS_DIRECTOR"):
            with connect() as db:
                db.execute("""INSERT INTO staff_roles(staff_id, role)
                              SELECT id,'director' FROM staff WHERE identity_subject='yunus'""")
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(
            uvicorn.Config(
                company.create_app(unified=True, auto_sync=False), log_level="warning"
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("Temporary web server failed to start")
            subprocess.run(
                ["node", ROOT / "tests" / ("ux039.cjs" if ux_check else "company020.cjs"), url],
                check=True,
                input=json.dumps(access),
                text=True,
                timeout=180,
            )
            with connect() as db:
                if (
                    not ux_check
                    and not os.getenv("TEST_ONLY_026")
                    and not os.getenv("TEST_CABINETS_ONLY")
                    and db.execute(
                        "SELECT 1 FROM staff WHERE must_change_password"
                    ).fetchone()
                ):
                    raise RuntimeError("Incomplete first login")
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
