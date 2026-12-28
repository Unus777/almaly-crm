"""Provision a local director interactively. Optional staff file contains assignments only."""

import argparse
import getpass
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg
from fastapi import HTTPException
from pydantic import ValidationError

from api.access import connect
from api.auth import MIN_PASSWORD_LENGTH, StaffCreate, StaffEdit, save_staff


def read_password(label):
    if not sys.stdin.isatty():
        raise ValueError("Для ввода пароля откройте интерактивный терминал")
    first = getpass.getpass(f"Пароль для {label} (от {MIN_PASSWORD_LENGTH} символов): ")
    if len(first) < MIN_PASSWORD_LENGTH or first != getpass.getpass("Повторите пароль: "):
        raise ValueError("Проверьте длину и совпадение паролей")
    return first


def bootstrap(login, name, password, staff=()):
    director = StaffCreate(
        login=login, display_name=name, password=password, roles=["director"], must_change_password=False
    )
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(27010501)")
        existing = db.execute("SELECT id FROM staff WHERE login=%s", (director.login,)).fetchone()
        if existing:
            uid = existing["id"]
            if not db.execute(
                "SELECT 1 FROM staff_roles WHERE staff_id=%s AND role='director'", (uid,)
            ).fetchone():
                raise ValueError("Этот логин уже занят другим сотрудником")
            save_staff(
                db,
                StaffEdit(display_name=name, password=password, must_change_password=False, active=True),
                uid,
            )
        else:
            uid = save_staff(db, director)["id"]
        for row in staff:
            if "password" in row or {"director", "director_assistant"}.intersection(row["roles"]):
                raise ValueError("В файле сотрудников разрешены только назначения обычных сотрудников")
            if db.execute(
                "SELECT 1 FROM staff WHERE login=%s", (row["login"].strip().casefold(),)
            ).fetchone():
                continue
            values = dict(row)
            codes = values.pop("warehouses", [])
            values["warehouses"] = [
                r["id"]
                for r in db.execute("SELECT id FROM warehouses WHERE code=ANY(%s::text[])", (codes,))
            ]
            if len(values["warehouses"]) != len(set(codes)):
                raise ValueError("Проверьте коды складов")
            values["must_change_password"] = True
            save_staff(db, StaffCreate(**values, password=read_password(row["login"])))
        return uid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--login", required=True)
    parser.add_argument("--name", default="Директор")
    parser.add_argument("--staff", type=Path)
    args = parser.parse_args()
    try:
        records = json.loads(args.staff.read_text(encoding="utf-8-sig")) if args.staff else []
        print(bootstrap(args.login, args.name, read_password(args.login), records))
    except (ValidationError, HTTPException, KeyError, psycopg.Error, TypeError):
        sys.exit("Ошибка учётной записи или назначения. Изменения отменены.")
    except ValueError as exc:
        sys.exit(str(exc))
