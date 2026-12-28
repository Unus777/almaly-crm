"""Synthetic fixtures for the isolated company training cluster, never the main CRM."""

import hashlib
import os
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.conninfo import conninfo_to_dict

from api.access import Session, connect, event, insert
from api.cashbooks import EntryCreate, add_entry
from scripts.local import ROOT

profiles = [
    ("director", "Махал", "Генеральный директор", "Все отделы, поручения и отчётность"),
    (
        "operations",
        "Бизнес-ассистент",
        "Операционный руководитель",
        "Сроки, задачи и кассы",
    ),
    ("yunus", "Юнус", "Ozon", "Заказы маркетплейса и доставка"),
    ("sales", "Чингиз", "Менеджер продаж", "Клиенты, сделки и передача"),
    ("sales2", "Эмиль", "Менеджер продаж", "Свои сделки и контакты"),
    ("coordinator", "Камила", "Координатор", "Новые заявки и сопровождение дилеров"),
    ("office", "Марьям", "Координатор офиса", "Дилеры и касса офиса"),
    ("tel", "Тельман", "Балашиха · Авито", "Продажи Stars Керамик и касса"),
    ("warehouse", "Нурид", "Склад Балашиха", "Сборка, отгрузка и перемещения"),
    ("warehouse2", "Нусрат", "Склад Тверь", "Сборка, отгрузка и перемещения"),
    ("courier", "Рашад", "Курьер", "Маршрут по востоку Москвы"),
    ("courier2", "Михаил", "Курьер", "Маршрут по северу Москвы"),
    ("yauza", "Яуза", "Шоурум", "Продажи и касса Яузы"),
    ("lyublino", "Люблино", "Шоурум", "Продажи и касса Люблино"),
    ("tver", "Тверь", "Шоурум", "Продажи и касса Твери"),
]
ROLES = {
    "director": "director",
    "operations": "operations",
    "coordinator": "coordinator",
    "office": "coordinator",
    "yunus": "coordinator",
    "warehouse": "warehouse",
    "warehouse2": "warehouse",
    "courier": "courier",
    "courier2": "courier",
}
BOOKS = {
    "office": "office",
    "tel": "balashikha",
    "yauza": "yauza",
    "lyublino": "lyublino",
    "tver": "tver",
}
SITES = {"warehouse": "balashikha", "warehouse2": "tver"}
# Company, sales, coordinator, channel, address, latitude, longitude, job, payment.
ORDERS = [
    (
        "Атлас",
        "sales",
        "coordinator",
        "Дилер",
        "Москва, Измайловский бульвар",
        55.795,
        37.805,
        "shipped",
        "paid",
    ),
    (
        "Форма",
        "sales2",
        "office",
        "Дилер",
        "Москва, Ленинградский проспект",
        55.803,
        37.521,
        "shipped",
        "partial",
    ),
    (
        "Линия",
        "tel",
        "tel",
        "Авито",
        "Москва, Перово",
        55.750,
        37.785,
        "packed",
        "partial",
    ),
    (
        "Мозаика",
        "sales",
        "yunus",
        "Ozon",
        "Москва, Ховрино",
        55.879,
        37.489,
        "packed",
        "paid",
    ),
    (
        "Терра",
        "sales2",
        "yunus",
        "Ozon",
        "Москва, Новогиреево",
        55.750,
        37.820,
        "picking",
        "paid",
    ),
    (
        "Сфера",
        "yauza",
        "office",
        "Шоурум",
        "Москва, Войковская",
        55.820,
        37.500,
        "accepted",
        "partial",
    ),
    (
        "Арка",
        "tel",
        "tel",
        "Авито",
        "Реутов, Новая улица",
        55.762,
        37.861,
        "new",
        "unpaid",
    ),
    (
        "Призма",
        "tver",
        "office",
        "Шоурум",
        "Химки, Юбилейный проспект",
        55.890,
        37.450,
        "new",
        "paid",
    ),
    (
        "Контур",
        "sales",
        "coordinator",
        "Дилер",
        "Москва, Щёлковское шоссе",
        55.809,
        37.740,
        "new",
        "partial",
    ),
    (
        "Спектр",
        "sales2",
        "office",
        "Обычный",
        "Москва, Сокол",
        55.805,
        37.515,
        "new",
        "unpaid",
    ),
    (
        "Палитра",
        "sales",
        "coordinator",
        "Дилер",
        "Москва, Сокольники",
        55.787,
        37.680,
        "delivered",
        "paid",
    ),
    (
        "Галерея",
        "sales2",
        "office",
        "Дилер",
        "Москва, Аэропорт",
        55.799,
        37.534,
        "delivered",
        "paid",
    ),
    (
        "Стиль",
        "lyublino",
        "coordinator",
        "Шоурум",
        "Москва, Люблино",
        55.677,
        37.761,
        "delivered",
        "paid",
    ),
    (
        "Орбита",
        "tel",
        "tel",
        "Авито",
        "Москва, ВДНХ",
        55.821,
        37.640,
        "delivered",
        "paid",
    ),
]
PRODUCTS = ("Travertino Beige", "Calacatta Gold", "Onyx White", "Pietra Grey")


def _packing_pdf(number, sku, item, count):
    """Single-page, price-free packing slip. Data comes only from fixed fixtures."""
    rows = (
        "ALMALI CERAMIC   /   DEMO",
        f"PACKING LIST    {number}",
        f"{sku}     {item}     60 x 120 cm",
        f"{count} packs     {count * 1.44:.2f} m2     {count * 30} kg",
    )
    text = (
        "BT /F1 17 Tf 48 744 Td 36 TL " + " T* ".join(f"({r}) Tj" for r in rows) + " ET"
    )
    objects = (
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
    )
    pdf = "%PDF-1.4\n"
    xref = "xref\n0 6\n0000000000 65535 f \n"
    for idx, obj in enumerate(objects, 1):
        xref += f"{len(pdf):010d} 00000 n \n"
        pdf += f"{idx} 0 obj\n{obj}\nendobj\n"
    return (
        pdf
        + xref
        + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{len(pdf)}\n%%EOF\n"
    ).encode("ascii")


def _populate(db):
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    today = now.date()
    q = db.execute
    wh = {row["code"]: row["id"] for row in q("SELECT id,code FROM warehouses")}
    staff = {}

    def add(table, **fields):
        return insert(staff["director"], table, fields)["id"]

    for key, name, label, _ in profiles:
        uid = q(
            """INSERT INTO staff(identity_subject,display_name,must_change_password)
                 VALUES(%s,%s,false) RETURNING id""",
            (key, name),
        ).fetchone()["id"]
        role = ROLES.get(key, "sales")
        q("INSERT INTO staff_roles VALUES(%s,%s)", (uid, role))
        sites = []
        if key in SITES:
            sites.append(wh[SITES[key]])
            q("INSERT INTO warehouse_staff VALUES(%s,%s)", (sites[0], uid))
        staff[key] = Session(db, uid, {role}, sites)
        if key == "tel":
            q("INSERT INTO staff_roles VALUES(%s,'coordinator')", (uid,))
            staff[key].roles.add("coordinator")
        if key in BOOKS:
            q(
                "INSERT INTO cashbook_staff SELECT id,%s FROM cashbooks WHERE code=%s",
                (uid, BOOKS[key]),
            )
        title, department = {
            "warehouse": ("Сверить маркировку упаковок перед выдачей", "Склад"),
            "courier": ("Подтвердить время разгрузки с получателем", "Логистика"),
            "coordinator": ("Согласовать окна доставки на завтра", "Логистика"),
            "sales": ("Подготовить предложение по новой коллекции", "Продажи"),
        }.get(role, ("Сверить продажи по точкам", "Руководство"))
        task = add(
            "tasks",
            owner_id=uid,
            author_id=staff["director"].id,
            title=title,
            department=department,
            due_at=now + timedelta(hours=-2 if key == "sales2" else 4),
            state="working" if key == "sales2" else "new",
            requires_review=key == "sales",
            expected_result="Добавить результат в комментарии к поручению",
        )
        event(staff["director"], "task_id", task, "task.created")
        add(
            "notifications",
            staff_id=uid,
            message=title,
            kind="task.created",
            link_tab="tasks",
            entity_id=task,
        )
        if key == "sales":
            for pos, step in enumerate(
                ("Подобрать образцы", "Согласовать предложение с клиентом")
            ):
                add("task_steps", task_id=task, position=pos, title=step)

    def opportunity(i, name, manager, channel, addr, stage, co=None, pending=False):
        owner = staff[manager]
        person = ("Анна", "Артём", "Дина", "Андрей")[i % 4]
        phone = f"+7 (000) 100-00-{i:02d}"
        item = PRODUCTS[i % 4]
        qty = 8 + i % 7 * 2
        price = (3100, 3800, 3650, 4200)[i % 4]
        client = add(
            "clients",
            name=name,
            manager_id=owner.id,
            contact_person=person,
            phone=phone,
            first_contact=today - timedelta(days=6 + i),
            region="Москва и область",
            city=addr.split(",")[0],
            address=addr,
            email=f"contact{i}@example.invalid",
            kind={"Дилер": "Дилер", "Ozon": "Маркетплейс"}.get(channel, "Розница"),
            status="active" if co else "lead",
            next_contact_at=None if co else now + timedelta(days=1),
            comment="Перед отгрузкой согласовать время разгрузки",
        )
        add("contacts", client_id=client, name=person, phone=phone)
        event(owner, "client_id", client, "client.created")
        deal = add(
            "deals",
            client_id=client,
            manager_id=owner.id,
            source=channel,
            stage="lead",
            requirement=f"{item} 60×120 · {qty} уп.",
            amount_rub=qty * price,
            next_step="Согласовать доставку" if co else "Отправить образцы",
            next_contact_at=None if stage == "won" else now + timedelta(days=1),
            refusal_reason="Отложили ремонт" if stage == "lost" else None,
        )
        event(owner, "deal_id", deal, "deal.created")
        stages = [
            "lead",
            "contact",
            "negotiation",
            "interested",
            "confirmed",
            "handoff",
            "won",
        ]
        path = (
            stages[1 : stages.index(stage) + 1]
            if stage != "lost"
            else ["contact", "lost"]
        )
        for code in path:
            q("UPDATE deals SET stage=%s WHERE id=%s", (code, deal))
        if co:
            add(
                "handoffs",
                deal_id=deal,
                sender_id=owner.id,
                coordinator_id=staff[co].id,
                sent_at=now - timedelta(minutes=40),
                accepted_at=None if pending else now - timedelta(minutes=30),
            )
            event(owner, "deal_id", deal, "handoff.sent")
            if pending:
                add(
                    "notifications",
                    staff_id=staff[co].id,
                    message=f"Новая передача · {name}",
                    kind="handoff.sent",
                    link_tab="dash",
                    entity_id=deal,
                )
            else:
                event(staff[co], "deal_id", deal, "handoff.accepted")
        return client, deal, item, qty, price, person, phone

    for i, (name, manager, co, channel, addr, lat, lng, status, payment) in enumerate(
        ORDERS
    ):
        closed = status == "delivered"
        client, deal, item, qty, price, person, phone = opportunity(
            i, name, manager, channel, addr, "won" if closed else "handoff", co
        )
        coord = staff[co]
        order = add(
            "orders",
            client_id=client,
            deal_id=deal,
            coordinator_id=coord.id,
            channel=channel,
            payment_state="unpaid",
            state="closed" if closed else "open",
        )
        sku = f"AK-{100 + i % 4}"
        line = add(
            "order_items",
            order_id=order,
            sku=sku,
            name=item + " 60×120",
            quantity=qty,
            unit="уп.",
            unit_price=price,
        )
        event(coord, "order_id", order, "order.created")
        number = ("УУЦБ" if i % 4 == 0 else "ЦБ") + f"-{1701 + i}"
        area = Decimal("1.44") * qty
        if payment != "unpaid":
            cashier = (
                manager
                if manager in BOOKS
                else "office"
                if co == "office"
                else "director"
            )
            book = BOOKS.get(cashier, "office")
            add_entry(
                book,
                EntryCreate(
                    entry_date=today,
                    op_type="income",
                    category="Продажа",
                    order_id=order,
                    order_number=number,
                    source=channel,
                    counterparty=name,
                    phone=phone,
                    m2=area,
                    comment=item,
                    pay_method="нал" if i % 3 == 0 else "эквайринг",
                    income_rub=qty * price // (2 if payment == "partial" else 1),
                    record_order_payment=True,
                    idempotency_key=uuid4(),
                ),
                staff[cashier],
            )
        content = _packing_pdf(
            number.replace("УУЦБ", "UUTSB").replace("ЦБ", "TSB"), sku, item, qty
        )
        packs = f"{item} · {qty} уп. · {area} м² · Вес 1С {qty * 30} кг"
        document = add(
            "document_versions",
            order_id=order,
            document_key="лист",
            version=1,
            kind="packing",
            storage_key=f"demo/{i}.pdf",
            sha256=hashlib.sha256(content).hexdigest(),
            number_1c=number,
            packs_text=packs,
            weight_kg=qty * 30,
        )
        add(
            "work_files",
            document_id=document,
            author_id=coord.id,
            mime="application/pdf",
            content=content,
        )
        event(coord, "order_id", order, "document.added")
        site = wh["tver" if i % 2 else "balashikha"]
        worker = staff["warehouse2" if i % 2 else "warehouse"]
        job_state = "shipped" if closed else status
        job = add(
            "warehouse_jobs",
            order_id=order,
            warehouse_id=site,
            document_version_id=document,
            ship_on=today,
            state=job_state,
            assignee_id=worker.id,
            instructions="Сверить артикул и оттенок",
        )
        q(
            "INSERT INTO warehouse_job_items(job_id,order_id,item_id,planned,picked) VALUES(%s,%s,%s,%s,%s)",
            (job, order, line, qty, qty if job_state in ("shipped", "packed") else 0),
        )
        for index, step in enumerate(
            ("new", "accepted", "picking", "packed", "shipped")
        ):
            actor = worker if index else coord
            add(
                "work_log",
                job_id=job,
                actor_id=actor.id,
                action=step,
                created_at=now - timedelta(minutes=50 - 10 * index),
            )
            event(
                actor,
                "order_id",
                order,
                "warehouse." + ("created" if not index else step),
            )
            if step == job_state:
                break
        courier = staff["courier2" if i % 2 else "courier"]
        hour = 9 + i // 2 * 2 if not closed else 8
        shipment = add(
            "shipments",
            order_id=order,
            method="courier",
            courier_id=courier.id,
            warehouse_id=site,
            scheduled_on=today,
            address=addr,
            recipient=person,
            phone=phone,
            lat=lat,
            lng=lng,
            number_1c=number,
            weight_kg=qty * 30,
            packs_text=packs,
            m2=area,
            delivery_window=f"{hour:02}:00–{hour + 2:02}:00",
            comment="Позвонить за 30 минут",
            base_rub=1500 + 100 * i,
            cost_rub=2200 + 100 * i,
        )
        q(
            "INSERT INTO shipment_items(shipment_id,order_id,item_id,planned,delivered) VALUES(%s,%s,%s,%s,%s)",
            (shipment, order, line, qty, qty if closed else 0),
        )
        event(coord, "order_id", order, "shipment.created")
        if closed or not i:
            q("UPDATE shipments SET state='in_transit' WHERE id=%s", (shipment,))
            event(courier, "order_id", order, "shipment.in_transit")
        if closed:
            q("UPDATE shipments SET state='delivered' WHERE id=%s", (shipment,))
            event(courier, "order_id", order, "shipment.delivered")

    for i, (name, stage, co) in enumerate(
        (
            ("Панорама", "handoff", "coordinator"),
            ("Декор", "handoff", "office"),
            ("Профиль", "contact", None),
            ("Акцент", "negotiation", None),
            ("Меридиан", "interested", None),
            ("Каскад", "lead", None),
            ("Периметр", "confirmed", None),
            ("Квартал", "lost", None),
        ),
        start=20,
    ):
        opportunity(
            i,
            name,
            "sales2" if i % 2 else "sales",
            "Дилер",
            "Москва",
            stage,
            co,
            pending=True,
        )
    add(
        "clients",
        name="Ателье «Лён»",
        manager_id=staff["sales"].id,
        kind="Дизайнер",
        status="paused",
        first_contact=today - timedelta(days=100),
    )
    move = add(
        "transfers",
        origin_id=wh["balashikha"],
        destination_id=wh["tver"],
        scheduled_on=today,
        origin_owner=staff["warehouse"].id,
        destination_owner=staff["warehouse2"].id,
        created_by=staff["coordinator"].id,
        document_ref="ПМ-021",
    )
    add(
        "transfer_items",
        transfer_id=move,
        sku="AK-100",
        unit="уп.",
        quantity=24,
        name="Travertino Beige 60×120",
    )
    event(staff["coordinator"], "transfer_id", move, "transfer.created")
    for cashier, book in BOOKS.items():
        add_entry(
            book,
            EntryCreate(
                entry_date=today,
                op_type="expense",
                category="Хозрасходы" if book == "office" else "Хозрасходы и материалы",
                comment="Упаковка и маркировка",
                expense_rub=750,
                pay_method="нал" if book in ("office", "lyublino") else "эквайринг",
            ),
            staff[cashier],
        )


def seed():
    """Only allow an explicitly selected, fresh local cluster. Roll back as a unit."""
    dsn = os.environ.get("CRM_DATABASE_URL", "")
    props = conninfo_to_dict(dsn)
    host = props.get("host", "")
    if (
        not host.startswith("/")
        or props.get("hostaddr")
        or props.get("user") != "crm_local"
        or Path(host).resolve() == (ROOT / ".local/socket").resolve()
    ):
        raise RuntimeError("Training seed requires a dedicated local PostgreSQL socket")
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(27010417)")
        if db.execute("SELECT 1 FROM staff LIMIT 1").fetchone():
            raise RuntimeError("Training database is not empty")
        db.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        _populate(db)
