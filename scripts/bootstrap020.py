"""Provision the private company cluster and append verified dealer contacts.

The caller supplies an open transaction. This module never connects to a
business system, seeds training orders or attempts to write back to Sheets.
"""

import hashlib
import json
import os
import re
import secrets
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from api.auth import StaffCreate, save_staff
from api.cashbooks import hidden_cashbooks
from scripts.company_seed import BOOKS, ROLES, SITES, profiles

MANAGERS = {
    name.casefold(): slug for slug, name, *_ in profiles if slug in {"sales", "sales2"}
}


def archive_closed_points(db):
    """Retire only built-in branch identities, preserving all historical references."""
    hidden = list(hidden_cashbooks())
    if not hidden:
        return
    db.execute("SELECT pg_advisory_xact_lock(27010501)")
    db.execute("UPDATE staff SET active=false WHERE active AND identity_subject=ANY(%s::text[])", (hidden,))
    db.execute("""DELETE FROM api_tokens t USING staff s
        WHERE t.staff_id=s.id AND s.identity_subject=ANY(%s::text[])""", (hidden,))


def _provision(db):
    db.execute("SELECT pg_advisory_xact_lock(27010501)")
    existing = {
        row["identity_subject"]: row["login"]
        for row in db.execute("SELECT identity_subject, login FROM staff")
    }
    sites = {r["code"]: r["id"] for r in db.execute("SELECT code,id FROM warehouses")}
    passwords = {}
    for slug, name, *_ in profiles:
        if slug in hidden_cashbooks():
            continue
        if slug in existing:
            if not existing[slug]:
                raise ValueError("A training identity cannot be upgraded in place")
            continue
        if slug in existing.values():
            raise ValueError("Login belongs to a different identity")
        secret = secrets.token_urlsafe(24)
        roles = [ROLES.get(slug, "sales")]
        if slug == "tel":
            roles.append("coordinator")
        staff = save_staff(
            db,
            StaffCreate(
                login=slug,
                display_name=name,
                password=secret,
                must_change_password=True,
                roles=roles,
                warehouses=[sites[SITES[slug]]] if slug in SITES else [],
                cashbooks=[BOOKS[slug]] if slug in BOOKS else [],
            ),
        )
        db.execute(
            "UPDATE staff SET identity_subject=%s WHERE id=%s", (slug, staff["id"])
        )
        passwords[slug] = secret
    return passwords


def _publish(access, passwords):
    for slug, secret in passwords.items():
        # A retry after rollback may need to replace an orphan first-login file.
        # Publish only complete private files and never follow a destination link.
        with NamedTemporaryFile(mode="w", dir=access, delete=False) as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(secret + "\n")
        os.replace(file.name, access / f"{slug}.txt")


def _key(name):
    return " ".join(name.casefold().split())


def _phones(cell):
    """Split multiple numbers without losing the source's display format."""
    if len(re.findall(r"[0-9]", cell)) > 15:
        return [s.strip() for s in re.split(r"[\n\r,;/]+| {2,}", cell) if s.strip()]
    return [cell] if cell else []


def _prepare(db, snapshot):
    records = []
    for row in snapshot["clients"]:
        if (
            not isinstance(row, list)
            or len(row) != 5
            or not all(isinstance(s, str) for s in row)
        ):
            raise ValueError("Unexpected client columns")
        name, person, phone, address, manager = (v.strip() for v in row)
        numbers = {}
        valid = True
        for raw in _phones(phone):
            normal = db.execute("SELECT normalize_phone(%s) AS n", (raw,)).fetchone()[
                "n"
            ]
            if normal and 7 <= len(normal) <= 15:
                numbers.setdefault(normal, raw)
            else:
                # Quarantine this row without blocking unrelated work.
                valid = False
        # No source id is present. Keep the original organisation key even
        # when CRM staff later edit, archive, reassign or merge the customer.
        key = _key(name)
        digest = hashlib.sha256(
            json.dumps([key, person, list(numbers), address, _key(manager)]).encode()
        ).hexdigest()
        records.append(
            (
                key,
                digest,
                name,
                person,
                numbers,
                address,
                MANAGERS.get(_key(manager)),
                valid,
            )
        )
    return records


def import_clients(db, snapshot):
    """Append new clients only. Report overlaps and changed source rows for review."""
    if db.autocommit:
        raise ValueError("Client import needs a transaction")
    db.execute("SELECT pg_advisory_xact_lock(27012001)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.company020_clients (
            source_name text PRIMARY KEY,
            source_hash text NOT NULL,
            original_phones text[] NOT NULL,
            client_id uuid NOT NULL UNIQUE REFERENCES crm.clients
        )"""
    )
    managers = {
        row["identity_subject"]: row["id"]
        for row in db.execute(
            """SELECT identity_subject,id FROM staff JOIN staff_roles ON staff_id=id
            WHERE active AND role='sales' AND identity_subject IN ('sales','sales2')"""
        )
    }
    records = _prepare(db, snapshot)
    names = Counter(r[0] for r in records)
    phones = Counter(n for r in records for n in r[4])
    imported = {}
    taken = set()
    for r in db.execute(
        "SELECT source_name,source_hash,original_phones FROM crm.company020_clients"
    ):
        imported[r["source_name"]] = r["source_hash"]
        taken.update(r["original_phones"])
    known = {_key(r["name"]) for r in db.execute("SELECT name FROM clients")}
    taken.update(
        r["n"]
        for r in db.execute(
            """SELECT phone_normalized n FROM clients WHERE phone IS NOT NULL
            UNION SELECT normalize_phone(phone) n FROM contacts WHERE phone IS NOT NULL"""
        )
    )
    result = {
        "created": 0,
        "skipped": 0,
        "conflicts": 0,
        "unassigned": 0,
        "contacts": 0,
    }
    for key, digest, name, person, numbers, address, manager, valid in records:
        if not manager:
            result["unassigned"] += 1
            continue
        if not valid or len(key.encode()) > 2048:
            result["conflicts"] += 1
            continue
        if key in imported:
            result["skipped" if imported[key] == digest else "conflicts"] += 1
            continue
        if (
            manager not in managers
            or not key
            or names[key] != 1
            or key in known
            or any(n in taken or phones[n] != 1 for n in numbers)
        ):
            result["conflicts"] += 1
            continue
        primary = next(iter(numbers.values()), None)
        row = db.execute(
            """INSERT INTO clients(name,kind,manager_id,contact_person,phone,address)
            VALUES(%s,'Дилер',%s,%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING id""",
            (name, managers[manager], person or None, primary, address or None),
        ).fetchone()
        if not row:
            result["conflicts"] += 1
            continue
        cid = row["id"]
        for number in numbers.values() or ([None] if person else []):
            db.execute(
                "INSERT INTO contacts(client_id,name,phone) VALUES(%s,%s,%s)",
                (cid, person or name, number),
            )
            result["contacts"] += 1
        db.execute(
            """INSERT INTO crm.company020_clients(source_name,source_hash,original_phones,client_id)
            VALUES(%s,%s,%s,%s)""",
            (key, digest, list(numbers), cid),
        )
        # An import is not a sales manager's interaction with a customer.
        db.execute(
            "INSERT INTO activity(client_id,event_type) VALUES(%s,'client.imported')",
            (cid,),
        )
        result["created"] += 1
    return result


def bootstrap(db, snapshot, private_dir):
    """Use only the dedicated local PostgreSQL socket, never a remote DSN."""
    root = Path(private_dir)
    if db.autocommit or Path(db.info.host).resolve() != (root / "socket").resolve():
        raise ValueError("An isolated local workspace and transaction are required")
    if (
        root.is_symlink()
        or (root / "socket").is_symlink()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("Private workspace must have mode 0700")
    access = root / "access"
    access.mkdir(mode=0o700, exist_ok=True)
    if access.is_symlink() or access.stat().st_mode & 0o077:
        raise ValueError("Unsafe credential directory")
    passwords = _provision(db)
    result = import_clients(db, snapshot)
    _publish(access, passwords)
    return {"staff_created": len(passwords), **result}
