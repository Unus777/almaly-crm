"""Живые геопозиции сотрудников (курьеры и менеджеры) для общей карты CRM."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from api import rest

router = APIRouter(tags=["staff_location"])

ONLINE_SECONDS = 15 * 60
# Кто видит сотрудников на общей карте: руководство, офис/координаторы, менеджеры.
VIEWERS = {"director", "operations", "coordinator", "sales"}

ROLE_PRIORITY = ["director", "operations", "coordinator", "sales", "warehouse", "courier"]
ROLE_LABELS = {
    "director": "Руководитель",
    "operations": "Операции",
    "coordinator": "Координатор",
    "sales": "Менеджер",
    "warehouse": "Склад",
    "courier": "Курьер",
}

_ready = False


def initialize(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS crm.staff_locations (
            staff_id uuid PRIMARY KEY REFERENCES crm.staff(id) ON DELETE CASCADE,
            lat double precision CHECK (lat BETWEEN -90 AND 90),
            lng double precision CHECK (lng BETWEEN -180 AND 180),
            accuracy_m real CHECK (accuracy_m IS NULL OR accuracy_m >= 0),
            heading real,
            speed real,
            source text NOT NULL DEFAULT 'browser',
            sharing boolean NOT NULL DEFAULT true,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CHECK ((lat IS NULL) = (lng IS NULL))
        )"""
    )


def _ensure(db):
    global _ready
    if _ready:
        return
    if not db.execute("SELECT to_regclass('crm.staff_locations') IS NOT NULL AS ok").fetchone()["ok"]:
        db.execute("SELECT pg_advisory_xact_lock(27012271)")
        initialize(db)
    _ready = True


class LocationIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lat: Annotated[float, Field(ge=-90, le=90)] | None = None
    lng: Annotated[float, Field(ge=-180, le=180)] | None = None
    accuracy_m: Annotated[float, Field(ge=0, le=100000)] | None = None
    heading: float | None = None
    speed: float | None = None
    source: Annotated[str, Field(max_length=40)] = "browser"
    sharing: bool = True


def _finite(v):
    if v is None:
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def _save(s, body: LocationIn):
    _ensure(s.db)
    if not _is_tracked(s):
        # Руководство и офис на карте не отслеживаются: их геопозицию не сохраняем.
        s.db.execute("DELETE FROM crm.staff_locations WHERE staff_id = %s", (s.id,))
        return {"ok": True, "tracked": False, "sharing": False}
    if not body.sharing:
        s.db.execute(
            """INSERT INTO crm.staff_locations(staff_id, sharing, updated_at)
               VALUES (%s, false, now())
               ON CONFLICT (staff_id) DO UPDATE SET sharing = false""",
            (s.id,),
        )
        return {"ok": True, "sharing": False}
    if body.lat is None or body.lng is None:
        raise HTTPException(422, "coordinates_required")
    heading = _finite(body.heading)
    if heading is not None and not (0 <= heading <= 360):
        heading = None
    speed = _finite(body.speed)
    if speed is not None and speed < 0:
        speed = None
    row = s.db.execute(
        """INSERT INTO crm.staff_locations
             (staff_id, lat, lng, accuracy_m, heading, speed, source, sharing, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, true, now())
           ON CONFLICT (staff_id) DO UPDATE SET
             lat = EXCLUDED.lat, lng = EXCLUDED.lng, accuracy_m = EXCLUDED.accuracy_m,
             heading = EXCLUDED.heading, speed = EXCLUDED.speed, source = EXCLUDED.source,
             sharing = true, updated_at = now()
           RETURNING updated_at""",
        (s.id, body.lat, body.lng, _finite(body.accuracy_m), heading, speed,
         (body.source or "browser")[:40]),
    ).fetchone()
    return {"ok": True, "sharing": True, "updated_at": row["updated_at"].isoformat()}


@router.post("/api/company/staff-location")
def save_staff_location(body: LocationIn, s: rest.User):
    """Любой вошедший сотрудник сохраняет свою геопозицию (или выключает передачу)."""
    return _save(s, body)


# Совместимый адрес для возможных будущих/сторонних отправщиков геопозиции курьера.
@router.post("/api/company/location")
def save_location_alias(body: LocationIn, s: rest.User):
    return _save(s, body)


@router.get("/api/company/staff-location/me")
def my_staff_location(s: rest.User):
    _ensure(s.db)
    row = s.db.execute(
        "SELECT sharing, lat, updated_at FROM crm.staff_locations WHERE staff_id=%s", (s.id,)
    ).fetchone()
    tracked = _is_tracked(s)
    if not row:
        return {"sharing": None, "has_location": False, "updated_at": None, "tracked": tracked}
    return {
        "sharing": row["sharing"],
        "has_location": row["lat"] is not None,
        "updated_at": row["updated_at"].isoformat(),
        "tracked": tracked,
    }


def _age_text(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "только что"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч назад"
    days = hours // 24
    return f"{days} дн назад"


def _plural_orders(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        word = "заказ"
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = "заказа"
    else:
        word = "заказов"
    return f"{n} {word}"


# На карте показываем только полевых сотрудников:
#   курьеры — роль courier;
#   менеджеры — роль sales без руководящих/офисных ролей и не аккаунты шоурумов.
SHOWROOM_LOGINS = {"tver", "lyublino", "yauza"}
NON_FIELD_ROLES = {"director", "operations", "coordinator", "warehouse"}


def _tracked_group(roles: set[str], login: str | None) -> str | None:
    if "courier" in roles and not roles.intersection(NON_FIELD_ROLES | {"sales"}):
        return "courier"
    if "sales" in roles and not roles.intersection(NON_FIELD_ROLES):
        if (login or "").strip().lower() in SHOWROOM_LOGINS:
            return None
        return "manager"
    return None


def _group(roles: set[str]) -> str:
    return _tracked_group(roles, None) or "manager"


def _purge_untracked(db):
    rows = db.execute(
        """SELECT l.staff_id, st.login,
                  COALESCE(array_agg(r.role) FILTER (WHERE r.role IS NOT NULL), '{}') AS roles
           FROM crm.staff_locations l
           JOIN crm.staff st ON st.id = l.staff_id
           LEFT JOIN crm.staff_roles r ON r.staff_id = st.id
           GROUP BY l.staff_id, st.login"""
    ).fetchall()
    drop = [r["staff_id"] for r in rows if _tracked_group(set(r["roles"] or []), r["login"]) is None]
    if drop:
        db.execute("DELETE FROM crm.staff_locations WHERE staff_id = ANY(%s)", (drop,))


def _is_tracked(s) -> bool:
    row = s.db.execute(
        """SELECT s.login, COALESCE(array_agg(r.role) FILTER (WHERE r.role IS NOT NULL), '{}') AS roles
           FROM crm.staff s LEFT JOIN crm.staff_roles r ON r.staff_id = s.id
           WHERE s.id = %s GROUP BY s.id""",
        (s.id,),
    ).fetchone()
    return bool(row) and _tracked_group(set(row["roles"] or []), row["login"]) is not None


def _role_label(roles: set[str], group: str) -> str:
    if group == "courier":
        return "Курьер"
    if "sales" in roles:
        return "Менеджер"
    for role in ROLE_PRIORITY:
        if role in roles and role != "courier":
            return ROLE_LABELS[role]
    return "Сотрудник"


@router.get("/api/company/staff-locations")
def list_staff_locations(s: rest.User):
    if not s.roles.intersection(VIEWERS):
        raise HTTPException(403, "role_forbidden")
    _ensure(s.db)
    _purge_untracked(s.db)
    staff = s.db.execute(
        """SELECT s.id, s.display_name, s.login,
                  COALESCE(array_agg(r.role) FILTER (WHERE r.role IS NOT NULL), '{}') AS roles,
                  l.lat, l.lng, l.accuracy_m, l.heading, l.speed, l.source, l.sharing, l.updated_at
           FROM crm.staff s
           LEFT JOIN crm.staff_roles r ON r.staff_id = s.id
           LEFT JOIN crm.staff_locations l ON l.staff_id = s.id
           WHERE s.active
           GROUP BY s.id, l.staff_id
           ORDER BY s.display_name"""
    ).fetchall()
    counts: dict = {}
    if s.db.execute("SELECT to_regclass('crm.courier_state026') IS NOT NULL AS ok").fetchone()["ok"]:
        for r in s.db.execute(
            """SELECT owner_id, count(*) AS n FROM crm.courier_state026
               WHERE stage <> 'delivered' GROUP BY owner_id"""
        ).fetchall():
            counts[r["owner_id"]] = int(r["n"])
    now = datetime.now(timezone.utc)
    located, missing = [], []
    for row in staff:
        roles = set(row["roles"] or [])
        if not roles:
            continue
        group = _tracked_group(roles, row["login"])
        if group is None:
            continue
        item = {
            "user_id": str(row["id"]),
            "name": row["display_name"],
            "login": row["login"],
            "roles": sorted(roles),
            "role": next((r for r in ROLE_PRIORITY if r in roles), None),
            "role_label": _role_label(roles, group),
            "group": group,
            "is_me": row["id"] == s.id,
            "phone": None,
        }
        if group == "courier":
            n = counts.get(row["id"], 0)
            item["active_orders"] = n
            item["active_orders_text"] = _plural_orders(n)
        has_fix = row["lat"] is not None and row["sharing"] is not False
        if not has_fix:
            item.update(lat=None, lng=None, sharing=row["sharing"])
            missing.append(item)
            continue
        age = (now - row["updated_at"]).total_seconds()
        item.update(
            lat=row["lat"],
            lng=row["lng"],
            accuracy_m=row["accuracy_m"],
            heading=row["heading"],
            speed=row["speed"],
            source=row["source"],
            updated_at=row["updated_at"].isoformat(),
            age_seconds=max(0, int(age)),
            age_text=_age_text(age),
            is_online=age <= ONLINE_SECONDS,
            stale=age > ONLINE_SECONDS,
            sharing=True,
        )
        located.append(item)
    located.sort(key=lambda x: (not x["is_online"], x["group"] != "courier", x["name"]))
    on_map = len(located)
    return {
        "generated_at": now.isoformat(),
        "online_seconds": ONLINE_SECONDS,
        "staff": located,
        "without_location": missing,
        "counts": {
            "on_map": on_map,
            "without_location": len(missing),
            "couriers_on_map": sum(1 for x in located if x["group"] == "courier"),
            "managers_on_map": sum(1 for x in located if x["group"] == "manager"),
            "online": sum(1 for x in located if x["is_online"]),
        },
        "summary": f"На карте: {on_map} · Нет геоданных: {len(missing)}",
    }
