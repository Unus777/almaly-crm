"""Server-side projections for local 019. No training credentials are accepted."""

import re

NAMES = {
    "director": "Махал · Директор",
    "operations": "Операционный руководитель",
    "yunus": "Юнус · Ozon",
    "sales": "Чингиз · Продажи",
    "sales2": "Эмиль · Продажи",
    "coordinator": "Камила · Дилеры",
    "office": "Марьям · Офис",
    "tel": "Тельман · Авито",
    "warehouse": "Нурид · Склад Балашиха",
    "warehouse2": "Нусрат · Склад Тверь",
    "courier": "Рашад · Курьер",
    "courier2": "Михаил · Курьер",
    "yauza": "Яуза",
    "lyublino": "Люблино",
    "tver": "Тверь",
}
BOOKS = {
    "office": "Офис",
    "balashikha": "Балашиха",
    "lyublino": "Люблино",
    "yauza": "Яуза",
    "tver": "Тверь",
}
OWN = {
    "office": "office",
    "tel": "balashikha",
    "yauza": "yauza",
    "lyublino": "lyublino",
    "tver": "tver",
}
DRIVER = {"courier": "Рашад", "courier2": "Михаил"}
MANAGEMENT = {"director", "operations"}
STAFF = {k: v.split(" · ")[0] for k, v in NAMES.items() if " · " in v}
NOTES = {
    "sales": "В источниках нет подтверждённой привязки заказов к Чингизу. Клиенты отобраны по ответственному менеджеру.",
    "sales2": "В источниках нет подтверждённой привязки заказов к Эмилю. Клиенты отобраны по ответственному менеджеру.",
    "warehouse2": "Для склада Твери нет отдельного журнала отгрузок. Заявки без точного склада скрыты.",
    "warehouse": "Сборка и отгрузка по журналу склада Балашихи. Оплата скрыта.",
    "tel": "Доступен журнал Балашихи. В доставке нет отдельного признака Авито.",
}


def permits(role, r):
    if role in MANAGEMENT:
        return True
    if role in DRIVER:
        return r.get("delivery") and r.get("driver") == DRIVER[role]
    if role in {"coordinator", "office"}:
        return r["channel"] in {"Дилеры", "Заявки"}
    if role == "yunus":
        return r["channel"] == "Ozon"
    return False


def project(data, role):
    if role not in NAMES:
        raise ValueError("profile")
    out = {
        "profile": role,
        "sheetsAt": data["sheetsAt"],
        "ozonAt": data["ozonAt"],
        "rows": [],
        "month": data.get("month"),
        "books": {},
        "clients": [],
        "stock": [],
        "tasks": [],
        "warehouse": [],
        "note": NOTES.get(role, ""),
        "ozonError": data.get("ozonError", False),
    }
    for r in data["rows"]:
        if permits(role, r):
            row = dict(r)
            if role in DRIVER:
                for k in ("market", "payment", "different"):
                    row.pop(k, None)
            out["rows"].append(row)
    for k, rows in data.get("books", {}).items():
        if role in MANAGEMENT or OWN.get(role) == k:
            out["books"][BOOKS[k]] = rows
    if role in MANAGEMENT or role == "warehouse":
        out["warehouse"] = data.get("warehouse", [])
    for row in data.get("clients", []):
        if role in MANAGEMENT or (
            role in {"sales", "sales2"}
            and row[-1].strip().casefold() == STAFF[role].casefold()
        ):
            out["clients"].append(row)
    if role in MANAGEMENT:
        out["stock"] = data.get("stock", [])
    elif role in {"tver", "warehouse2"}:
        out["stock"] = [
            [*r[:4], r[5], r[7]] for r in data.get("stock", []) if r[5] or r[7]
        ]
    for task in data.get("tasks", []):
        people = {p.strip().casefold() for p in re.split("[/,;]", task[3])}
        if role in MANAGEMENT or (role in STAFF and STAFF[role].casefold() in people):
            out["tasks"].append(task)
    return out
