"""018. Accept read-only Sheets values from the connected workspace, or Sheets v4 GET."""

import json
import re
import sys
from datetime import UTC, datetime

import httpx

from scripts import live_sources as source
from scripts.company_read import compile_view

DELIVERY = "Отправлено курьеру|ЦБ|Номер отправления|Статус|Курьер|Дата доставки|Адрес|Телефон|Доб.|Упаковки|Разгрузка|Доставка, ₽|Подъём, ₽|Итого курьеру, ₽|Комментарий|Комментарий курьера|Доставлено|Широта|Долгота|ID курьера|Версия|Источник"
PORTAL = "Номер|Получена|Статус|Дата заявки|Заказчик|ИНН|Контактное лицо|Телефон|Почта|Город|Доставка|ТК / адрес|Оплата|Отгрузка|Комментарий|Упаковок|м²|Позиции (JSON)"


def rows(table, columns):
    head = columns.split("|")
    if not table or table[0] != head:
        raise ValueError("columns")
    for row in table[1:]:
        if any(row):
            if len(row) > len(head):
                raise ValueError("columns")
            yield [str(v) if v is not None else "" for v in row] + [""] * (
                len(head) - len(row)
            )


def info(value):
    lines = []
    for line in value.splitlines():
        if line.startswith("Время доставки: "):
            lines.append(line)
        if line.startswith("Ozon: "):
            raw = json.loads(line[6:])
            lines.append(
                "Ozon: "
                + json.dumps(
                    {
                        k: raw[k]
                        for k in ("customer", "products", "src", "window")
                        if k in raw
                    },
                    ensure_ascii=False,
                )
            )
    return "\n".join(lines)


def deliveries(data):
    return [
        [*r[:8], r[9], info(r[14]), r[17], r[18], r[21]]
        for r in rows(data["delivery"], DELIVERY)
    ]


def requests_data(data):
    portal = []
    for r in rows(data["portal"], PORTAL):
        items = [
            {k: p.get(k) for k in ("art", "name", "format", "sqm", "kg", "packs", "wh")}
            for p in json.loads(r[17] or "[]")
        ]
        portal.append([*r[:5], r[6], r[7], *r[9:14], r[15], r[16], items])
    return portal


def reduce_values(data):
    delivery = deliveries(data)
    portal = requests_data(data)
    docs = [list(r) for r in rows(data["docs"], "posting|name|mime|at")]
    if not delivery or not portal:
        raise ValueError("empty")
    return {"asof": data["asof"], "delivery": delivery, "docs": docs, "portal": portal}


def read_google():
    config = json.loads((source.PRIVATE / "sheets-ids.json").read_text())
    token = (source.PRIVATE / "sheets-read.token").read_text().strip()
    if not token:
        raise ValueError("token")

    def fetch(key, ranges):
        sheet = config[key]
        if not re.fullmatch(r"[\w-]{30,100}", sheet):
            raise ValueError("sheet")
        response = httpx.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sheet}/values:batchGet",
            params={"ranges": ranges, "valueRenderOption": "FORMATTED_VALUE"},
            headers={"Authorization": "Bearer " + token},
            timeout=35,
            follow_redirects=False,
            trust_env=False,
        )
        response.raise_for_status()
        return [r["values"] for r in response.json()["valueRanges"]]

    delivery, numbers, docs = fetch(
        "delivery", ["Доставки!A:V", "_docs!A:A", "_docs!C:E"]
    )
    (portal,) = fetch("portal", ["Заявки!A:R"])
    return {
        "delivery": delivery,
        "docs": [a + b for a, b in zip(numbers, docs, strict=True)],
        "portal": portal,
        "asof": datetime.now(UTC).isoformat(),
    }


def install(values):
    reduced = reduce_values(values)
    stamp = datetime.fromisoformat(reduced["asof"])
    if stamp.tzinfo is None or stamp > datetime.now(UTC):
        raise ValueError("time")
    path = source.PRIVATE / "sheets.json"
    if path.exists():
        previous = json.loads(path.read_text())
        if previous.get("versions"):
            raise ValueError("use install019")
        old = datetime.fromisoformat(previous["asof"].replace(" UTC", "+00:00"))
        if stamp < old or any(
            len(reduced[k]) < len(previous[k]) for k in ("delivery", "portal")
        ):
            raise ValueError("older or incomplete")
    result = compile_view(
        reduced, json.loads((source.PRIVATE / "ozon.json").read_text())
    )
    source.save_private(path, reduced)
    return len(result["rows"])


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--stdin"]:
            values = json.load(sys.stdin)
        elif sys.argv[1:] == ["--google"]:
            values = read_google()
        else:
            raise SystemExit("Use --stdin or --google")
        print("Rows including requests:", install(values))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, httpx.HTTPError):
        raise SystemExit(
            "Snapshot not updated. Check access, table columns and completeness."
        ) from None
