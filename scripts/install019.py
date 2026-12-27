"""Atomic import from the connected, read-only Sheets reader. No network here."""

import fcntl
import json
import sys
from datetime import UTC, datetime

from scripts import live_sources as source
from scripts.access019 import BOOKS
from scripts.company_read import compile_view
from scripts.company_sheets import deliveries, requests_data, rows

CASH = "Дата|№ заказа|Тип операции|Категория|Источник|м²|Способ оплаты|Получатель перевода|Приход, ₽|Расход, ₽|Электронные деньги, ₽|Движение сейфа, ₽|Остаток в сейфе, ₽"
OFFICE = "Дата|Приход или Расход|Категория|Способ оплаты|Сумма, ₽|Приход, ₽|Расход, ₽|Безналично, ±|Остаток, ₽"
TASKS = "Дата|Задача |СРОК|Ответственный |Статус выполнения"
SHIP = "Дата|Номер заказа|Дата оплаты|Дата сборки|Дата отгрузки"
CLIENTS = "Организация |Контактное лицо|Номер телефона|Адреса:|Ответсвенный менеджер:"
STOCK = (
    "АРТИКУЛ |НАЗВАНИЯ|ФОРМАТ|ПОКРЫТИЕ|СКЛАД Москва|СКЛАД Тверь|РЕЗЕРВ Москва|РЕЗЕРВ Тверь",
    "АРТИКУЛЫ|НАЗВАНИЯ|ФОРМАТ|ПОКРЫТИЕ|СКЛАД Москва|СКЛАД Тверь|РЕЗЕРВ Москва|РЕЗЕРВ Тверь",
)
SOURCES = {"delivery", "portal", "tasks", "warehouse", "clients", "stock", *BOOKS}
CURRENT = SOURCES - {"yauza", "lyublino"}


def prepare(raw, old, ozon):
    versions = raw["versions"]
    if set(versions) not in (SOURCES, CURRENT) or not all(versions.values()):
        raise ValueError("versions")
    for key, stamp in versions.items():
        prev = old.get("versions", {}).get(key, "")
        if (stamp != prev and key not in raw) or stamp < prev:
            raise ValueError("incomplete")
    out = {
        **old,
        "versions": versions,
        "month": raw["month"],
        "asof": datetime.now(UTC).isoformat(),
    }
    # Allow unchanged ranges to stay on the Mac.
    if "delivery" in raw:
        out["delivery"] = deliveries(raw)
        out["docs"] = list(rows(raw["docs"], "posting|name|mime|at"))
    if "portal" in raw:
        out["portal"] = requests_data(raw)
    if any(len(out[k]) < len(old[k]) for k in ("delivery", "portal")):
        raise ValueError("truncated")
    if "warehouse" in raw:
        out["warehouse"] = [
            [r[0], r[1], r[3], r[4]] for r in rows(raw["warehouse"], SHIP) if r[1]
        ]
    if "tasks" in raw:
        out["tasks"] = [r for r in rows(raw["tasks"], TASKS) if r[1]]
    if "clients" in raw:
        out["clients"] = [r for r in rows(raw["clients"], CLIENTS) if r[0].strip()]
    if "stock" in raw:
        out["stock"] = [
            r
            for table, header in zip(raw["stock"], STOCK, strict=True)
            for r in rows(table, header)
            if r[0].strip() and r[1].strip()
        ]
    for key in ("clients", "stock", "tasks", "warehouse"):
        if old.get(key) and not out[key]:
            raise ValueError("empty source")
    out["books"] = {k: v for k, v in old.get("books", {}).items() if k in versions}
    for k in BOOKS:
        if k in raw and k in versions:
            clean = []
            for r in rows(raw[k], OFFICE if k == "office" else CASH):
                if not r[0]:
                    continue
                if k == "office":
                    day, kind, category, method, _, income, expense, _, balance = r
                    number = area = channel = ""
                else:
                    (
                        day,
                        number,
                        kind,
                        category,
                        channel,
                        area,
                        method,
                        _,
                        income,
                        expense,
                        _,
                        _,
                        balance,
                    ) = r
                clean.append(
                    [
                        day,
                        number,
                        kind,
                        category,
                        channel,
                        area,
                        method,
                        income,
                        expense,
                        balance,
                    ]
                )
            if old.get("month") == raw["month"] and len(clean) < len(
                old.get("books", {}).get(k, [])
            ):
                raise ValueError("missing rows")
            out["books"][k] = clean
    compile_view(out, ozon)
    return out


def install(raw):
    path = source.PRIVATE / "sheets.json"
    with (source.PRIVATE / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = prepare(
            raw,
            json.loads(path.read_text()),
            json.loads((source.PRIVATE / "ozon.json").read_text()),
        )
        source.save_private(path, out)
    return [
        len(out[k])
        for k in ("delivery", "portal", "tasks", "warehouse", "clients", "stock")
    ] + [len(out["books"][k]) for k in BOOKS if k in out["versions"]]


if __name__ == "__main__":
    try:
        print("OK", *install(json.load(sys.stdin)))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise SystemExit("Snapshot not updated") from None
