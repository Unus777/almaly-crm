"""Validate one annual cashbook offline or atomically import it into the local CRM."""

import argparse
import csv
import hashlib
import json
import secrets
import sys
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.types.json import Jsonb

from api.access import Session, connect, insert

MONTHS = "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()
CODES = ("balashikha", "yauza", "lyublino", "tver", "office")
ELECTRONIC = {
    "эквайринг",
    "По счету",
    "По счёту",
    "на счёт",
    "на счет",
    "оплата с счета",
    "оплата с счёта",
}
SHOWROOM = "entry_date order_number op_type category source counterparty phone comment m2 pay_method recipient income_rub expense_rub".split()
OFFICE = "entry_date op_type category pay_method comment amount".split()
CENT = Decimal("0.01")


def text(value):
    return "" if value is None else str(value).strip()


def number(raw, scale=CENT):
    value = "".join(text(raw).replace("₽", "").split()).replace(",", ".").replace("−", "-")
    try:
        parsed = Decimal(value)
        if not parsed.is_finite():
            raise ValueError("ожидается конечное число")
        rounded = parsed.quantize(scale, rounding=ROUND_HALF_UP)
        if abs(parsed - rounded) > Decimal("0.0000001"):
            raise ValueError("лишние знаки после запятой")
        return rounded
    except InvalidOperation:
        raise ValueError("неверное число или отсутствует значение формулы") from None


def switch(value):
    flag = text(value).casefold()
    if flag in ("да", "true", "1", "yes"):
        return True
    if flag in ("нет", "false", "0", "no"):
        return False
    raise ValueError("нужна настройка переводов ДА/НЕТ")


def parse_date(value):
    if isinstance(value, (float, int)):
        value = from_excel(value)
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text(value).replace(",", "."), fmt).date()
        except ValueError:
            continue
    raise ValueError("некорректная дата")


def normalize(row, office, month, year):
    day = parse_date(row["entry_date"])
    if (day.year, day.month) != (year, month):
        raise ValueError("дата за пределами месяца")
    op = {"приход": "income", "расход": "expense", "income": "income", "expense": "expense"}.get(
        text(row["op_type"]).casefold()
    )
    if not op:
        raise ValueError("неизвестный тип операции")
    category = text(row["category"])
    if not category:
        raise ValueError("нет категории")
    if office and text(row.get("amount")):
        row = {**row, op + "_rub": row["amount"]}
    income = number(row.get("income_rub") or 0)
    expense = number(row.get("expense_rub") or 0)
    area = number(row.get("m2") or 0, Decimal(".001"))
    if (
        min(income, expense, area) < 0
        or (income > 0) != (op == "income")
        or (expense > 0) != (op == "expense")
    ):
        raise ValueError("проверьте приход, расход и площадь")
    if (
        category == "Электронные → сейф"
        and not income
        or category == "Сейф → электронные"
        and not expense
    ):
        raise ValueError("направление перевода расходится с типом")
    optional = ("order_number", "source", "counterparty", "phone", "comment", "pay_method", "recipient")
    return dict(
        entry_date=day,
        op_type=op,
        category=category,
        m2=area,
        income_rub=income,
        expense_rub=expense,
        **{field: text(row.get(field)) or None for field in optional},
    )


def load_csv(path, office):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = stream.readline()
        stream.seek(0)
        delimiter = max((",", ";", "\t"), key=header.count)
        months = {}
        data = {"months": []}
        for n, row in enumerate(csv.DictReader(stream, delimiter=delimiter), 2):
            if None in row:
                raise ValueError(f"CSV строка {n}: проверьте разделители")
            month = int(row["month"])
            period = months.setdefault(month, {"month": month, "rows": []})
            for key in (
                "opening_safe_rub",
                "opening_elec_rub",
                "expected_closing_safe",
                "transfers_electronic",
            ):
                if not text(row.get(key)):
                    continue
                target = data if key.startswith("opening_") else period
                if key in target and target[key] != row[key]:
                    raise ValueError(f"CSV строка {n}: разные значения {key}")
                target[key] = row[key]
                if key == "expected_closing_safe":
                    period["control"] = f"CSV строка {n}"
            if any(text(row.get(k)) for k in SHOWROOM + ["amount"]):
                period["rows"].append({**row, "row": row.get("row") or n})
        data["months"] = list(months.values())
        return data


def parse_sheet(title, month, grid, raw_grid, result, office):
    top = []
    for values in grid:
        if text(values[0]).casefold() == "дата":
            break
        top.append(values)
        if len(top) >= 12:
            raise ValueError(f"{title}: нет заголовка Дата")
    else:
        raise ValueError(f"{title}: пустой лист")
    fields = OFFICE if office else SHOWROOM
    if not office and text(values[10]).startswith("Приход") and text(values[6]).startswith("Коммент"):
        fields = [field for field in SHOWROOM if field != "phone"]
    if not office and not (
        text(values[len(fields) - 2]).startswith("Приход")
        and text(values[len(fields) - 1]).startswith("Расход")
    ):
        raise ValueError(f"{title}: неизвестные колонки сумм")
    balance_col = 9 if office else len(fields) + 2
    if not text(values[1 if office else 2]).casefold().startswith(("тип", "приход", "операц")):
        raise ValueError(f"{title}: проверьте формат точки")
    # Current Google exports use V1:V5 / P1:P2. Older templates use AB1:AB5.
    control_col = 15 if office else 21
    for i, label in enumerate(top[0][:-1] if top else []):
        if "сейф" in text(label).casefold() and "начал" in text(label).casefold():
            control_col = i + 1
    column = get_column_letter(control_col + 1)
    if len(top) < 2 or (not office and len(top) < 5):
        raise ValueError(f"{title}: отсутствует блок контроля")
    period = dict(
        month=month,
        rows=[],
        control=column + "2",
        opening_safe_rub=top[0][control_col],
        expected_closing_safe=top[1][control_col],
    )
    if month == 1:
        result["opening_safe_rub"] = period["opening_safe_rub"]
        for line in top:
            for i, label in enumerate(line[:-1]):
                if "электрон" in text(label).casefold() and "начал" in text(label).casefold():
                    result["opening_elec_rub"] = line[i + 1]
    if not office:
        label = text(top[4][control_col - 1]).casefold()
        try:
            flag = switch(top[4][control_col])
        except ValueError as error:
            raise ValueError(f"{title} {column}5: {error}") from error
        period["transfers_electronic"] = (
            flag if "электрон" in label and "сейф" not in label else not flag
        )
    for _ in range(len(top) + 1):
        next(raw_grid)

    for n, (values, raw_values) in enumerate(zip(grid, raw_grid), len(top) + 2):
        cells = values[: len(fields)]
        raw_values = raw_values[: len(fields)]
        if text(cells[0]).upper().startswith("ИТОГО"):
            continue
        if not text(cells[0]) and all(
            not text(x) or text(x).upper().startswith(("=SUM(", "=SUBTOTAL(")) for x in raw_values
        ):
            continue
        if any(text(v).startswith("=") and result is None for v, result in zip(raw_values, cells)):
            raise ValueError(f"{title}, строка {n}: формула без сохранённого значения")
        if not any(text(x) for x in cells):
            continue
        row = dict(zip(fields, cells))
        row.update(row=n, balance_after=values[balance_col])
        period["rows"].append(row)
    result["months"].append(period)


def month_number(title, year):
    name = title.strip().casefold().removesuffix(f" {year}").strip()
    return MONTHS.index(name) + 1 if name in MONTHS else None


def csv_sheets(path, office, year):
    result = {"months": []}
    for file in sorted(path.glob("*.csv")):
        title = file.stem.split(" - ")[-1]
        month = month_number(title, year)
        if not month:
            continue
        with file.open(encoding="utf-8-sig", newline="") as stream:
            first = stream.readline()
            stream.seek(0)
            delimiter = max((",", ";", "\t"), key=first.count)
            cells = [(row + [""] * 32)[:32] for row in csv.reader(stream, delimiter=delimiter)]
        parse_sheet(title, month, iter(cells), iter(cells), result, office)
    return result


def load_xlsx(path, office, year):
    workbook = load_workbook(path, read_only=True, data_only=True)
    formulas = load_workbook(path, read_only=True, data_only=False)
    result = {"months": []}
    try:
        for sheet in workbook:
            month = month_number(sheet.title, year)
            if month:
                grid = sheet.iter_rows(max_col=32, values_only=True)
                raw_grid = formulas[sheet.title].iter_rows(max_col=32, values_only=True)
                parse_sheet(sheet.title, month, grid, raw_grid, result, office)
    finally:
        workbook.close()
        formulas.close()
    return result


def read_file(path, code, year):
    office = code == "office"
    match "folder" if path.is_dir() else path.suffix.lower():
        case "folder":
            data = csv_sheets(path, office, year)
        case ".json":
            data = json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
        case ".csv":
            data = load_csv(path, office)
        case ".xlsx":
            data = load_xlsx(path, office, year)
        case _:
            raise ValueError("нужен JSON, CSV или XLSX")
    if data.get("code", code) != code or int(data.get("year", year)) != year:
        raise ValueError("точка или год не совпадают")
    periods = {int(p["month"]): p for p in data["months"]}
    if set(periods) != set(range(1, 13)) or len(data["months"]) != 12:
        missing = sorted(set(range(1, 13)) - set(periods))
        raise ValueError(f"нужны 12 разных месяцев, пропущены {missing}")
    return data, periods


def safe_delta(entry, office, electronic):
    net = entry["income_rub"] - entry["expense_rub"]
    if office or entry["category"] in ("Электронные → сейф", "Сейф → электронные"):
        return net
    method = entry["pay_method"]
    if method in ELECTRONIC or (method == "перевод" and electronic):
        return Decimal(0)
    return net


def prepare(path, code, year, opening_elec=None):
    data, periods = read_file(path, code, year)
    office = code == "office"
    opening = balance = number(data["opening_safe_rub"])
    elec = number(data.get("opening_elec_rub", 0) if opening_elec is None else opening_elec)
    rows = {}
    checks = []
    invalid = []
    for month, period in sorted(periods.items()):
        location = f"{year}-{month:02d}"
        first_error = None
        if "opening_safe_rub" in period and number(period["opening_safe_rub"]) != balance:
            first_error = "строка 1, начальный остаток"
        try:
            electronic = False if office else switch(period["transfers_electronic"])
            expected = number(period["expected_closing_safe"])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{location}, контроль {period.get('control', 'месяца')}: {exc}") from exc
        for idx, raw in enumerate(period["rows"], 1):
            line = raw.get("row") or idx
            key = f"{location}:{line}"
            if key in rows:
                raise ValueError(f"{location}, повтор номера строки {line}")
            try:
                entry = normalize(raw, office, month, year)
                rows[key] = entry
                balance += safe_delta(entry, office, electronic)
                if (
                    text(raw.get("balance_after"))
                    and number(raw["balance_after"]) != balance
                    and not first_error
                ):
                    first_error = f"строка {line}"
            except (KeyError, ValueError) as exc:
                invalid.append(f"{location}, строка {line}: {exc}")
        if balance != expected and not first_error:
            first_error = f"контроль {period.get('control', 'expected_closing_safe')}, построчный источник не установлен"
        checks.append(
            dict(
                month=month,
                transfers_electronic=electronic,
                expected=str(expected),
                actual=str(balance),
                diff_rub=str(balance - expected),
                error=first_error,
            )
        )
    if invalid:
        raise ValueError("\n".join(invalid))
    return opening, elec, rows, checks


def apply_import(path, code, year, actor, prepared):
    opening, elec, rows, checks = prepared
    if any(c["error"] for c in checks):
        raise ValueError("сверка не пройдена")
    with connect() as db:
        roles = db.execute(
            """SELECT role FROM staff JOIN staff_roles ON staff_id=id
                WHERE id=%s AND active AND role IN ('director','operations')""",
            (actor,),
        ).fetchall()
        if not roles:
            raise ValueError("нужен активный директор или операционный руководитель")
        session = Session(db, actor, {r["role"] for r in roles}, [])
        book = db.execute("SELECT * FROM cashbooks WHERE code=%s FOR UPDATE", (code,)).fetchone()
        uid = book["id"]
        # A transient actor reference makes all journal records attributable.
        digest = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
        db.execute("INSERT INTO api_tokens VALUES(%s,%s,now()+interval '1 hour')", (digest, actor))
        db.execute("SELECT set_config('crm.cashbook_token',%s,true)", (digest,))
        existing = {
            r["external_row_key"]: r
            for r in db.execute("SELECT * FROM cashbook_entries WHERE cashbook_id=%s", (uid,))
        }
        if set(existing) - rows.keys():
            raise ValueError("в кассе есть другие записи, требуется сверка перед первичной загрузкой")
        if existing and (book["opening_safe_rub"], book["opening_elec_rub"]) != (opening, elec):
            raise ValueError("начальные остатки расходятся с предыдущей загрузкой")
        if (book["opening_safe_rub"], book["opening_elec_rub"]) != (opening, elec):
            db.execute(
                "UPDATE cashbooks SET opening_safe_rub=%s,opening_elec_rub=%s WHERE id=%s",
                (opening, elec, uid),
            )
        for check in checks:
            period = (uid, year, check["month"])
            old = db.execute(
                """SELECT * FROM cashbook_months WHERE cashbook_id=%s AND year=%s AND month=%s
                              FOR UPDATE""",
                period,
            ).fetchone()
            flag = check["transfers_electronic"]
            if old and old["transfers_electronic"] != flag and (old["closed"] or existing):
                raise ValueError(f"месяц {check['month']}: переключатель уже зафиксирован")
            db.execute(
                """INSERT INTO cashbook_months(cashbook_id,year,month,transfers_electronic)
                VALUES(%s,%s,%s,%s) ON CONFLICT(cashbook_id,year,month)
                DO UPDATE SET transfers_electronic=excluded.transfers_electronic
                WHERE cashbook_months.transfers_electronic<>excluded.transfers_electronic""",
                (*period, flag),
            )
        added = 0
        for key, entry in rows.items():
            if key in existing:
                if any(existing[key][k] != v for k, v in entry.items()):
                    raise ValueError(f"{key}: данные строки изменены, автоматическая замена отменена")
                continue
            insert(
                session,
                "cashbook_entries",
                dict(entry, cashbook_id=uid, external_row_key=key, author_id=actor),
            )
            added += 1
        actual = opening
        deltas = {
            r["month"]: r["delta"]
            for r in db.execute(
                """SELECT extract(month FROM entry_date)::int AS month,
            sum(safe_delta) delta FROM cashbook_movements WHERE cashbook_id=%s AND extract(year FROM entry_date)=%s
            GROUP BY 1""",
                (uid, year),
            )
        }
        for check in checks:
            actual += deltas.get(check["month"], 0)
            if actual != Decimal(check["expected"]):
                raise ValueError(
                    f"месяц {check['month']}, контроль БД: {actual - Decimal(check['expected']):.2f} ₽"
                )
        insert(
            session,
            "cashbook_import_runs",
            dict(
                cashbook_id=uid,
                year=year,
                actor_id=actor,
                source_file=path.name,
                imported_rows=added,
                expected_closing_safe=Decimal(checks[-1]["expected"]),
                actual_closing_safe=actual,
                monthly_checks=Jsonb(checks),
            ),
        )
        db.execute("DELETE FROM api_tokens WHERE digest=%s", (digest,))
        return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--code", required=True, choices=CODES)
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--actor-id", type=UUID)
    parser.add_argument("--opening-elec")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and not args.actor_id:
        parser.error("--apply requires --actor-id")
    prepared = prepare(args.file, args.code, args.year, args.opening_elec)
    print(f"{args.code} · {len(prepared[2])} строк · начальный электронный остаток {prepared[1]:.2f} ₽")
    for check in prepared[3]:
        print(
            f"{args.year}-{check['month']:02}: контроль {check['expected']}, расчёт {check['actual']}, "
            f"разница {check['diff_rub']} ₽ {check['error'] or ''}"
        )
    if any(c["error"] for c in prepared[3]):
        return 2
    if args.apply:
        print("Добавлено строк:", apply_import(args.file, args.code, args.year, args.actor_id, prepared))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        ValueError,
        KeyError,
        TypeError,
        InvalidFileException,
        BadZipFile,
        OSError,
        csv.Error,
        AttributeError,
        OverflowError,
    ) as exc:
        sys.exit(f"Импорт остановлен: {exc}")
    except psycopg.Error as exc:
        sys.exit(f"Ошибка PostgreSQL {exc.sqlstate}, транзакция отменена")
