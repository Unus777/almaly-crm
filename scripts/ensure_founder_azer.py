"""Idempotently provision the founder director account for Azer.

Writes the generated one-time initial password only to --out-file (mode 0600)
and never prints credentials to stdout or stderr.
"""

import argparse
import os
import secrets
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg
from fastapi import HTTPException
from pydantic import ValidationError

from api.access import connect
from api.auth import StaffCreate, save_staff


def _normalize_login(value: str) -> str:
    login = value.strip().casefold()
    if not login:
        raise ValueError("empty_login")
    return login


def _validate_out_file(out_file: Path) -> Path:
    if out_file.is_symlink():
        raise ValueError("Refusing to write credentials to a symlink")
    parent = out_file.parent
    if not parent.exists() or not parent.is_dir() or parent.is_symlink():
        raise ValueError("Credentials output directory must exist and not be a symlink")
    return out_file


def _write_secret_file(out_file: Path, login: str, secret: str) -> None:
    payload = f"login={login}\npassword={secret}\n"
    tmp_path = None
    try:
        with NamedTemporaryFile(
            mode="w", dir=out_file.parent, prefix=".azer-cred-", delete=False, encoding="utf-8"
        ) as handle:
            tmp_path = handle.name
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        # Publish only a complete 0600 file, never replace a file or symlink.
        os.link(tmp_path, out_file)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def ensure_founder(
    *,
    login: str = "azer",
    display_name: str = "Азер",
    out_file: Path,
) -> dict:
    """Create founder account with full director rights if absent.

    Never overwrites an existing user or resets their password.
    """
    if "CRM_DATABASE_URL" not in os.environ and os.environ.get("DATABASE_URL"):
        os.environ["CRM_DATABASE_URL"] = os.environ["DATABASE_URL"]

    norm_login = _normalize_login(login)
    clean_name = display_name.strip()
    if not clean_name:
        raise ValueError("empty_display_name")

    _validate_out_file(out_file)

    secret = None
    result = None
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(27010501)")
        existing = db.execute(
            """SELECT s.id, s.display_name, s.login, s.active,
               ARRAY(SELECT role FROM staff_roles WHERE staff_id=s.id ORDER BY role) AS roles
               FROM staff s WHERE s.login=%s""",
            (norm_login,),
        ).fetchone()
        if existing:
            return {
                "status": "exists",
                "id": str(existing["id"]),
                "login": existing["login"],
                "display_name": existing["display_name"],
                "roles": list(existing["roles"]),
                "active": bool(existing["active"]),
            }

        secret = secrets.token_urlsafe(18)
        created = save_staff(
            db,
            StaffCreate(
                display_name=clean_name,
                login=norm_login,
                password=secret,
                active=True,
                must_change_password=True,
                roles=["director"],
                warehouses=[],
                cashbooks=[],
            ),
        )
        result = {
            "status": "created",
            "id": str(created["id"]),
            "login": created["login"],
            "display_name": created["display_name"],
            "roles": list(created["roles"]),
            "must_change_password": bool(created["must_change_password"]),
            "out_file": str(out_file),
        }

        # A failed write must roll back the account, not strand a new director.
        _write_secret_file(out_file, norm_login, secret)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--login", default="azer", help="Account login (default: azer)")
    parser.add_argument("--name", default="Азер", help="Display name (default: Азер)")
    parser.add_argument(
        "--out-file",
        required=True,
        type=Path,
        help="Private file path (mode 0600) where the initial password is written if created",
    )
    args = parser.parse_args(argv)
    try:
        info = ensure_founder(login=args.login, display_name=args.name, out_file=args.out_file)
    except (ValidationError, HTTPException, psycopg.Error, ValueError, OSError) as exc:
        # Validation and database errors can contain input values.
        sys.stderr.write(f"error: {type(exc).__name__}\n")
        return 1

    roles = ",".join(info["roles"])
    if info["status"] == "exists":
        print(f"exists: login={info['login']} roles={roles} active={info['active']}")
    else:
        print(
            f"created: login={info['login']} id={info['id']} roles={roles} "
            f"must_change_password=true out={info['out_file']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
