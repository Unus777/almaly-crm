"""Single-flight exchanges between CRM, courier delivery and the dealer portal."""

import json
import os
import time
from pathlib import Path

from api.access import connect
from scripts import delivery021, portal021

DELIVERY = Path("/pdf-credentials/delivery.json")
PORTAL = Path("/portal-credentials/portal.json")


def _packing(job, delivery, posting, *, created=False):
    doc = job["packing"]
    try:
        result = delivery021.attach_packing(
            delivery,
            number=posting,
            cb=doc["cb"],
            packs=doc["packs"],
            content=doc["content"],
            created=created,
            cid="" if created else job["payload"]["cid"],
            ver="1" if created else job["payload"]["ver"],
        )
        if result["posting"] != posting:
            raise delivery021.Uncertain
        return (
            "verifying",
            "Проверяем PDF, номер, состав и вес по данным доставки.",
            posting,
        )
    except delivery021.Rejected as exc:
        if not created:
            message = (
                "В доставке уже есть другой файл. Замена остановлена."
                if exc.args == ("delivery_document_exists",)
                else "Проверьте накладную. Изменения не отправлены."
            )
            return "conflict", message, None
    except Exception:  # noqa: BLE001 - response might be lost after a successful operation
        return (
            "review",
            "Ответ не подтверждён. Сверьте PDF и состав в доставке. Повтор отключён.",
            posting,
        )
    return (
        "review",
        "Сверьте PDF и состав в доставке. Не создавайте второй рейс.",
        posting,
    )


def _submit(job, delivery, portal):
    """Run one user-confirmed operation, without retrying any external write."""
    action, row = job["action"], job["row"]
    if action in ("take", "ship"):
        target = "work" if action == "take" else "done"
        # set_status reads the order, updates it and independently checks track.
        if portal021.set_status(portal, row=row, target=target) != target:
            raise portal021.Uncertain
        detail = (
            "Портал подтвердил принятие заявки в работу."
            if action == "take"
            else "Портал подтвердил завершение заявки."
        )
        return "confirmed", detail, None

    if action == "dispatch" or action in ("auto", "unassign", "tariff", "reschedule"):
        from api.routes025 import enabled

        if not enabled():
            return "conflict", "Управление рейсами временно выключено.", None
        if action == "dispatch":
            assigned = delivery021.create_market(delivery, job)
            detail = "Рейс создан. Проверяем курьера, PDF и состав в доставке."
        else:
            assigned = delivery021.adjust(delivery, action, job["payload"])[
                "courier_id"
            ]
            detail = "Сверяем изменения с доставкой."
        return "verifying", detail, job["payload"]["number"], assigned
    if action == "packing":
        return _packing(job, delivery, job["payload"]["number"])

    if action == "assign":
        result = delivery021.assign(delivery, **job["payload"])
        if result["posting"] != job["payload"]["number"]:
            raise delivery021.Uncertain
        return (
            "verifying",
            "Ждём сверки назначения курьера с доставкой.",
            result["posting"],
        )

    if action == "draft":
        if row["channel"] == "Заявки":
            if portal021.inspect_order(portal, row=row) != "work":
                return (
                    "conflict",
                    "Заявка на портале уже не в работе. Черновик не создан.",
                    None,
                )
        elif row["channel"] != "Дилер":
            return (
                "conflict",
                "Для этого источника нельзя создать черновик доставки.",
                None,
            )
        result = delivery021.draft(delivery, **job["payload"])
        posting = result["posting"]
        if result["sheet_written"] is False:
            return (
                "review",
                "Черновик создан в доставке. Проверьте запись в таблице дилеров. Не создавайте второй черновик.",
                posting,
            )
        if result["sheet_written"] is not True:
            raise delivery021.Uncertain
        if job.get("packing"):
            return _packing(job, delivery, posting, created=True)
        return "verifying", "Ждём сверки черновика с доставкой.", posting

    return "conflict", "Неизвестная операция. Изменения не отправлены.", None


def _outcome(job, delivery, portal):
    try:
        return _submit(job, delivery, portal)
    except portal021.Conflict:
        return "conflict", "Данные заявки изменились. Сверьте её с порталом.", None
    except delivery021.Rejected as error:
        if error.args == ("delivery_conflict",):
            return (
                "conflict",
                "Заказ уже изменён. Проверьте назначение курьера в доставке.",
                None,
            )
        return "conflict", "Запрос отклонён до записи. Проверьте данные доставки.", None
    except Exception:  # noqa: BLE001 - any unexpected failure may follow a committed write
        if job["action"] == "dispatch":
            return (
                "review",
                "Возможна частичная запись. Сверьте номер рейса и PDF в Доставке. Не создавайте повторно.",
                job["payload"]["number"],
            )
        return (
            "review",
            "Результат не подтверждён. Сверьте заказ в исходной программе перед повторной отправкой.",
            None,
        )


def cycle(next_registry=0):
    if os.getenv("CRM_EXCHANGE_021") != "1":
        return next_registry
    from api import exchange021 as api

    with connect() as db:
        # A session lock spans commits and is released on connection close.
        with db.transaction():
            lock = db.execute(
                "SELECT pg_try_advisory_lock(27012101) AS acquired"
            ).fetchone()
        if not lock["acquired"]:
            return next_registry
        delivery = json.loads(DELIVERY.read_bytes())
        portal = json.loads(PORTAL.read_bytes())
        if time.monotonic() >= next_registry:
            try:
                couriers = delivery021.couriers(delivery)
            except (delivery021.Uncertain, delivery021.Rejected):
                # Keep the last confirmed registry. Other jobs can still proceed.
                couriers = None
            if couriers is not None:
                with db.transaction():
                    api.registry(db, couriers)
            next_registry = time.monotonic() + 180
        with db.transaction():
            api.reconcile(db)
            job = api.claim(db)
        if job is not None:
            # The sending marker is durable before making any external changes.
            outcome = _outcome(job, delivery, portal)
            with db.transaction():
                api.finish(db, job["id"], *outcome)
        return next_registry


def main():
    if os.getenv("CRM_EXCHANGE_021") != "1":
        raise SystemExit("Exchange 021 disabled")
    if (
        not os.getenv("CRM_DATABASE_URL")
        or not DELIVERY.is_file()
        or not PORTAL.is_file()
    ):
        raise SystemExit("Exchange 021 configuration missing")
    os.umask(0o077)
    next_registry = 0
    while True:
        try:
            next_registry = cycle(next_registry)
        except Exception:  # noqa: BLE001 - no payload, identifiers or credentials in logs
            # A failed finish leaves 'sending' for the API's recovery logic.
            print("Exchange 021 cycle interrupted", flush=True)
        time.sleep(3)


if __name__ == "__main__":
    main()
