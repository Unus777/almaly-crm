"""Local staff credentials, sessions and director-only provisioning."""

import hashlib
import hmac
import secrets
from datetime import datetime
from threading import BoundedSemaphore
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    field_validator,
)

from api.access import DEVICE_COOKIE, Session, connect, device_session, session
from api.cashbooks import hidden_cashbooks

router = APIRouter(prefix="/api", tags=["auth"])
User = Annotated[Session, Depends(session, scope="function")]
Role = Literal["director", "director_assistant", "operations", "sales", "coordinator", "warehouse", "courier"]
MIN_PASSWORD_LENGTH = 8
Password = Annotated[SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)]
Name = Annotated[str, Field(min_length=1, max_length=150)]
_slots = BoundedSemaphore(2)


def derive(password, salt):
    with _slots:
        return hashlib.scrypt(
            password.encode(), salt=salt, n=131072, r=8, p=1, maxmem=192 * 1024 * 1024, dklen=32
        )


def password_hash(password):
    salt = secrets.token_bytes(16)
    return f"scrypt$131072$8$1${salt.hex()}${derive(password, salt).hex()}"


def verify(secret, encoded):
    # Do the same work for an unknown login.
    salt, expected = encoded.split("$")[-2:] if encoded else ("00" * 16, "00" * 32)
    actual = derive(secret.get_secret_value(), bytes.fromhex(salt))
    return hmac.compare_digest(actual, bytes.fromhex(expected)) and bool(encoded)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("login", "display_name", check_fields=False)
    @classmethod
    def normalize(cls, value, info):
        if not value or not value.strip():
            raise ValueError("empty field")
        return value.strip().casefold() if info.field_name == "login" else value.strip()


class Login(Credentials):
    login: Name = Field(validation_alias=AliasChoices("login", "email"))
    password: SecretStr = Field(min_length=1, max_length=256)
    remember: StrictBool = False


class Change(Credentials):
    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: Password


class StaffEdit(Credentials):
    display_name: Name | None = None
    login: Name | None = Field(default=None, validation_alias=AliasChoices("login", "email"))
    password: Password | None = None
    active: StrictBool | None = None
    must_change_password: StrictBool | None = None
    roles: list[Role] | None = Field(default=None, min_length=1)
    warehouses: list[UUID] | None = None
    cashbooks: list[str] | None = None


class StaffCreate(StaffEdit):
    display_name: Name
    login: Name = Field(validation_alias=AliasChoices("login", "email"))
    password: Password
    active: StrictBool = True
    must_change_password: StrictBool = True
    roles: list[Role] = Field(min_length=1)
    warehouses: list[UUID] = Field(default_factory=list)
    cashbooks: list[str] = Field(default_factory=list)


class Profile(BaseModel):
    id: UUID
    display_name: str
    login: str | None
    active: bool
    must_change_password: bool
    last_login_at: datetime | None
    roles: list[Role]
    warehouses: list[UUID]
    cashbooks: list[str]


class LoginResult(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_at: datetime
    user: Profile


PROFILES = """SELECT s.id,s.display_name,s.login,s.active,s.must_change_password,s.last_login_at,
    ARRAY(SELECT role FROM staff_roles WHERE staff_id=s.id
          UNION ALL SELECT 'director_assistant' FROM staff_roles WHERE staff_id=s.id AND director_assistant
          ORDER BY 1) roles,
    ARRAY(SELECT warehouse_id FROM warehouse_staff WHERE staff_id=s.id ORDER BY warehouse_id) warehouses,
    ARRAY(SELECT b.code FROM cashbooks b JOIN cashbook_staff m ON b.id=m.cashbook_id
          WHERE m.staff_id=s.id ORDER BY b.code) cashbooks FROM staff s"""


def visible_profile(row):
    if row and (hidden := hidden_cashbooks()):
        return row | {"cashbooks": [code for code in row["cashbooks"] if code not in hidden]}
    return row


def profile(db, key):
    return visible_profile(db.execute(PROFILES + " WHERE s.id=%s", (key,)).fetchone())


def limit_attempt(db, key, maximum):
    digest = hashlib.sha256(key.encode()).hexdigest()
    row = db.execute(
        """INSERT INTO auth_limits VALUES (%s,1,now()+interval '15 minutes')
        ON CONFLICT(bucket) DO UPDATE SET attempts=auth_limits.attempts+1
        WHERE auth_limits.attempts<%s RETURNING expires_at""",
        (digest, maximum),
    ).fetchone()
    if not row:
        raise HTTPException(429, "too_many_attempts", headers={"Retry-After": "900"})
    return digest


DEVICE_SECONDS = 30 * 24 * 60 * 60


def forget_device(response: Response):
    response.delete_cookie(DEVICE_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


@router.post("/auth/login", response_model=LoginResult)
def login(body: Login, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with connect() as db:
        db.execute("DELETE FROM auth_limits WHERE expires_at<=now()")
        ip = request.client.host if request.client else "local"
        network = limit_attempt(db, "ip:" + ip, 30)
        account = limit_attempt(db, "login:" + body.login, 5)
        row = db.execute(
            "SELECT id,password_hash,must_change_password FROM staff WHERE active AND login=%s FOR UPDATE", (body.login,)
        ).fetchone()
        if verify(body.password, row["password_hash"] if row else None):
            db.execute("DELETE FROM auth_limits WHERE bucket=%s", (account,))
            db.execute("UPDATE auth_limits SET attempts=attempts-1 WHERE bucket=%s", (network,))
            db.execute("UPDATE staff SET last_login_at=now() WHERE id=%s", (row["id"],))
            remember = (
                body.remember and not row["must_change_password"]
                and getattr(request.state, "unified_crm", False)
                and (request.url.scheme == "https" or request.url.hostname == "127.0.0.1")
                and request.headers.get("origin") == str(request.base_url).rstrip("/")
            )
            previous = device_session(request)
            if previous:
                db.execute("DELETE FROM api_tokens WHERE digest=%s", (hashlib.sha256(previous.encode()).hexdigest(),))
                if not remember:
                    forget_device(response)
            token = secrets.token_urlsafe(32)
            if remember:
                # Only the public part goes to JavaScript. The cookie holds the full random pair.
                handle = "device." + secrets.token_urlsafe(18)
                token = handle + "." + token
                response.set_cookie(DEVICE_COOKIE, token, max_age=DEVICE_SECONDS, path="/",
                                    secure=True, httponly=True, samesite="strict")
            expiry = db.execute(
                """INSERT INTO api_tokens(digest,staff_id,expires_at)
                VALUES(%s,%s,now()+make_interval(secs => %s)) RETURNING expires_at""",
                (hashlib.sha256(token.encode()).hexdigest(), row["id"], DEVICE_SECONDS if remember else 8*3600),
            ).fetchone()
            return LoginResult(
                access_token=handle if remember else token, expires_at=expiry["expires_at"], user=profile(db, row["id"])
            )
    # Commit failed-attempt counters before returning 401.
    raise HTTPException(401, "invalid_credentials")


@router.get("/auth/me", response_model=Profile)
def me(s: User):
    current = profile(s.db, s.id)
    if s.preview:
        # This is the work area, never a password-change session for the employee.
        return current | {"login": None, "last_login_at": None, "must_change_password": False}
    return current


@router.post("/auth/logout", status_code=204)
def logout(s: User, request: Request, response: Response):
    s.db.execute("DELETE FROM api_tokens WHERE digest=current_setting('crm.cashbook_token')")
    if getattr(request.state, "device_session", False):
        forget_device(response)


@router.post("/auth/change-password", status_code=204)
def change_password(body: Change, s: User, request: Request, response: Response):
    row = s.db.execute("SELECT password_hash FROM staff WHERE id=%s FOR UPDATE", (s.id,)).fetchone()
    if not verify(body.current_password, row["password_hash"]):
        raise HTTPException(403, "wrong_password")
    if body.current_password == body.new_password:
        raise HTTPException(422, "password_unchanged")
    s.db.execute(
        "UPDATE staff SET password_hash=%s,must_change_password=false WHERE id=%s",
        (password_hash(body.new_password.get_secret_value()), s.id),
    )
    s.db.execute("DELETE FROM api_tokens WHERE staff_id=%s", (s.id,))
    if getattr(request.state, "device_session", False):
        forget_device(response)


def sync_memberships(db, uid, data):
    for key, table, column in (
        ("roles", "staff_roles", "role"),
        ("warehouses", "warehouse_staff", "warehouse_id"),
        ("cashbooks", "cashbook_staff", "cashbook_id"),
    ):
        if key not in data:
            continue
        values = set(data[key])
        if key == "cashbooks":
            ids = {
                r["id"]
                for r in db.execute(
                    "SELECT id FROM cashbooks WHERE code=ANY(%s::text[])", (list(values),)
                )
            }
            if len(ids) != len(values):
                raise HTTPException(422, "invalid_cashbook")
            values = ids
        if key == "cashbooks" and (hidden := hidden_cashbooks()):
            # The editor only replaces current memberships, never archived ones.
            db.execute("""DELETE FROM cashbook_staff m USING cashbooks b
                WHERE m.staff_id=%s AND m.cashbook_id=b.id AND b.code<>ALL(%s::text[])""",
                (uid, list(hidden)))
        else:
            db.execute(f"DELETE FROM {table} WHERE staff_id=%s", (uid,))
        if key == "roles" and "director_assistant" in values:
            # Keep one director grant for all existing RBAC checks, cashbook triggers and notifications.
            values -= {"director", "director_assistant"}
            db.execute(
                "INSERT INTO staff_roles(staff_id,role,director_assistant) VALUES(%s,'director',true)", (uid,)
            )
        for value in sorted(values):
            db.execute(f"INSERT INTO {table}(staff_id,{column}) VALUES(%s,%s)", (uid, value))


def save_staff(db, body, key=None):
    # Serialize provisioning and the last-director check across workers.
    db.execute("SELECT pg_advisory_xact_lock(27010501)")
    creating = key is None
    data = body.model_dump(exclude_unset=not creating)
    if not data or any(v is None for v in data.values()):
        raise HTTPException(422, "invalid_staff_update")
    hidden = hidden_cashbooks()
    if data.get("login") in hidden:
        raise HTTPException(422, "invalid_staff_update")
    if set(data.get("cashbooks", ())).intersection(hidden):
        raise HTTPException(422, "invalid_cashbook")
    fields = {k: v for k, v in data.items() if k not in ("password", "roles", "warehouses", "cashbooks")}
    if "password" in data:
        fields["password_hash"] = password_hash(data["password"].get_secret_value())
        fields.setdefault("must_change_password", True)
    if creating:
        fields["identity_subject"] = "local:" + str(uuid4())
        columns = ", ".join(fields)
        placeholders = ", ".join(["%s"] * len(fields))
        key = db.execute(
            f"INSERT INTO staff({columns}) VALUES({placeholders}) RETURNING id", tuple(fields.values())
        ).fetchone()["id"]
    else:
        if not db.execute("SELECT id FROM staff WHERE id=%s AND identity_subject<>ALL(%s::text[]) FOR UPDATE",
                          (key, list(hidden))).fetchone():
            raise HTTPException(404, "resource_not_found")
        if fields:
            assignments = ", ".join(f"{column}=%s" for column in fields)
            db.execute(f"UPDATE staff SET {assignments} WHERE id=%s", (*fields.values(), key))
        if set(data) - {"display_name"}:
            db.execute("DELETE FROM api_tokens WHERE staff_id=%s", (key,))
    sync_memberships(db, key, data)
    if not db.execute("""SELECT 1 FROM staff s JOIN staff_roles r ON r.staff_id=s.id
                         WHERE r.role='director' AND s.active LIMIT 1""").fetchone():
        raise HTTPException(409, "last_director")
    return profile(db, key)


@router.get("/admin/staff", response_model=list[Profile])
def staff_list(s: User):
    s.require("director")
    rows = s.db.execute(PROFILES + " WHERE s.identity_subject<>ALL(%s::text[]) ORDER BY s.display_name,s.id",
                        (list(hidden_cashbooks()),)).fetchall()
    return [visible_profile(row) for row in rows]


@router.post("/admin/staff", response_model=Profile, status_code=201)
def create_staff(body: StaffCreate, s: User):
    s.require("director")
    return save_staff(s.db, body)


@router.patch("/admin/staff/{id}", response_model=Profile)
def edit_staff(id: UUID, body: StaffEdit, s: User):
    s.require("director")
    return save_staff(s.db, body, id)


class StaffUpdate(StaffEdit):
    id: UUID


@router.patch("/admin/staff", response_model=Profile)
def edit_staff_by_body(body: StaffUpdate, s: User):
    s.require("director")
    return save_staff(
        s.db, StaffEdit.model_validate(body.model_dump(exclude={"id"}, exclude_unset=True)), body.id
    )
