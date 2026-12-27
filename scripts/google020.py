"""Support the original 019 workbooks and the smaller 021 set."""

import base64
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from scripts import install019
from scripts.access019 import BOOKS

TOKEN = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
MONTHS = [
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
]
MOSCOW = timezone(timedelta(hours=3))
MAX_ROWS = 20000


def _month(now):
    # All five cash workbooks cover 2026 only.
    return min(now.astimezone(MOSCOW).strftime("%Y-%m"), "2026-12")


def _layout(month):
    label = MONTHS[int(month[-2:]) - 1] + " " + month[:4]
    # Sheet title, disjoint column pairs, key within the joined row, rows to skip.
    return {
        "delivery": [("Доставки", ["AV"], 2, 0), ("_docs", ["AA", "CE"], 0, 0)],
        "portal": [("Заявки", ["AR"], 0, 0)],
        "warehouse": [("Заказы", ["AE"], 1, 0)],
        "tasks": [("Данные", ["AE"], 1, 0)],
        "clients": [("БАЗА ДИЛЛЕРЫ", ["AC", "EE", "II"], 0, 1)],
        "stock": [(size, ["AD", "HK"], 0, 0) for size in ("60x60", "60x120")],
        **{
            k: [(label, ["AD", "FJ"] if k == "office" else ["AE", "IP"], 0, 6)]
            for k in BOOKS
        },
    }


def _json(response):
    if response.status_code != 200:
        raise ValueError("google response")
    return response.json()


def _script(client, config):
    url, key = config["reader_url"], config["reader_secret"]
    if (
        not re.fullmatch(
            r"https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec", url
        )
        or not isinstance(key, str)
        or not key.strip()
    ):
        raise ValueError("reader configuration")
    res = client.post(url, json={"action": "snapshot020", "key": key})
    if res.status_code in (302, 303):
        target = res.headers["location"]
        parts = urlsplit(target)
        if (parts.scheme, parts.netloc, parts.path) != (
            "https",
            "script.googleusercontent.com",
            "/macros/echo",
        ) or key in unquote(target):
            raise ValueError("reader redirect")
        # ContentService returns a one-use URL. Never replay the original POST.
        res = client.get(target)
    result = _json(res)
    if result.get("ok") is not True:
        raise ValueError("reader access")
    return result["raw"]


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _token(client, account):
    if account["type"] != "service_account" or account.get("token_uri", TOKEN) != TOKEN:
        raise ValueError("service account")
    key = serialization.load_pem_private_key(
        account["private_key"].encode(), password=None
    )
    if not isinstance(key, rsa.RSAPrivateKey):
        raise TypeError("service key")
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "iss": account["client_email"],
        "scope": SCOPE,
        "aud": TOKEN,
        "iat": now,
        "exp": now + 3600,
    }
    data = (
        _b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + _b64(json.dumps(claims).encode())
    )
    signature = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    result = _json(
        client.post(
            TOKEN,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": (data + b"." + _b64(signature)).decode("ascii"),
            },
        )
    )
    if not result["access_token"] or result.get("scope", SCOPE) != SCOPE:
        raise ValueError("google token")
    return result["access_token"]


def _book(client, token, sheet_id, tabs):
    url = "https://sheets.googleapis.com/v4/spreadsheets/" + sheet_id
    headers = {"Authorization": "Bearer " + token}

    def get(path, params):
        reply = _json(client.get(url + path, params=params, headers=headers))
        if reply["spreadsheetId"] != sheet_id:
            raise ValueError("unexpected spreadsheet")
        return reply

    meta = get(
        "",
        {"fields": "spreadsheetId,sheets(properties(title,gridProperties(rowCount)))"},
    )
    sizes = {}
    for sheet in meta["sheets"]:
        props = sheet["properties"]
        sizes[props["title"]] = props.get("gridProperties", {}).get("rowCount")
    ranges = []
    for tab, cols, _, _ in tabs:
        size = sizes[tab]
        if not 1 <= size <= MAX_ROWS:
            raise ValueError("sheet size")
        ranges.extend(f"'{tab}'!{a}1:{b}{size}" for a, b in cols)

    def read():
        result = get(
            "/values:batchGet",
            {
                "ranges": ranges,
                "valueRenderOption": "FORMATTED_VALUE",
                "majorDimension": "ROWS",
            },
        )
        parts = result["valueRanges"]
        if len(parts) != len(ranges):
            raise ValueError("range count")
        return [v.get("values", []) for v in parts]

    # Sheets v4 does not return Drive modifiedTime. Read again under the same narrow scope.
    values = read()
    if read() != values:
        raise ValueError("unstable workbook")
    parts = iter(values)
    tables = []
    for tab, cols, key, skip in tabs:
        blocks = [(next(parts), ord(b) - ord(a) + 1) for a, b in cols]
        if any(len(block) > sizes[tab] for block, _ in blocks):
            raise ValueError("range size")
        rows = []
        end = 0
        for i in range(max(len(block) for block, _ in blocks)):
            row = []
            for block, width in blocks:
                cells = block[i] if i < len(block) else []
                if not isinstance(cells, list) or len(cells) > width:
                    raise ValueError("range width")
                row.extend(cells + [""] * (width - len(cells)))
            if row[key] not in ("", None):
                end = i + 1
            rows.append(row)
        tables.append(rows[skip:end])
    return tables


def _sheets(client, config, month):
    ids = config["ids"]
    sources = set(ids) & install019.SOURCES
    if sources not in (install019.CURRENT, install019.SOURCES):
        raise ValueError("spreadsheet ids")
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]{30,100}", ids[k]) for k in sources):
        raise ValueError("spreadsheet ids")
    token = _token(client, config["service_account"])
    raw = {"month": month, "versions": {}}
    for key, tabs in _layout(month).items():
        if key not in sources:
            continue
        tables = _book(client, token, ids[key], tabs)
        if key == "delivery":
            raw[key], raw["docs"] = tables
        elif key == "stock":
            raw[key] = tables
        else:
            (raw[key],) = tables
        raw["versions"][key] = datetime.now(UTC).isoformat()
    return raw


def _versions(versions, month, *, include_month=True):
    normalized = {}
    for key, stamp in versions.items():
        suffix = month if key in BOOKS else ""
        stamp = stamp.removesuffix(suffix).replace(" UTC", "+00:00")
        value = datetime.fromisoformat(stamp)
        if value.tzinfo is None or value > datetime.now(UTC) + timedelta(minutes=2):
            raise ValueError("invalid version")
        normalized[key] = value.astimezone(UTC).isoformat(timespec="microseconds")
        if include_month:
            normalized[key] += suffix
    return normalized


def _validate_tables(raw):
    keys = set(raw["versions"])
    if keys not in (install019.SOURCES, install019.CURRENT):
        raise ValueError("invalid sources")
    for key in (*keys, "docs"):
        tables = raw[key] if key == "stock" else [raw[key]]
        for table in tables:
            if not isinstance(table, list) or not 1 <= len(table) <= MAX_ROWS:
                raise ValueError("invalid table")
            for row in table:
                if not isinstance(row, list) or any(
                    isinstance(cell, (list, dict)) for cell in row
                ):
                    raise ValueError("invalid row")


def prepare(raw, old, ozon, *, script=True):
    """Validate a full signed-in reader payload, including workbook revision order."""
    month = _month(datetime.now(UTC))
    if raw["month"] != month or old.get("month", "") > month:
        raise ValueError("wrong month")
    _validate_tables(raw)
    # Keep Drive timestamps across a change of reader. Sheets-only versions
    # describe verification time and cannot be compared to Drive modifiedTime.
    previous = old.get("versions", {})
    modified = old.get("google_modified", previous)
    old_month = old.get("month", month)
    baseline = _versions(modified if script else previous, old_month)
    raw["versions"] = _versions(raw["versions"], month)
    before = {"delivery": [], "portal": [], **old, "versions": baseline}
    out = install019.prepare(raw, before, ozon)
    # Keep optimistic locking data outside public role projections.
    from scripts.company_sheets import DELIVERY, rows

    from scripts.logistics024 import details

    out["trip024"] = {
        r[2].strip(): d for r in rows(raw["delivery"], DELIVERY) if (d := details(r))
    }
    out["exchange_versions"] = {
        row[2].strip(): {
            "ver": row[20],
            "cid": row[19],
            "blocked": row[10] == "FBS",
            "ref": next(
                (
                    v
                    for v in row[14].splitlines()
                    if re.fullmatch(r"CRM-021-[a-f0-9-]{36}", v)
                ),
                "",
            ),
        }
        for row in rows(raw["delivery"], DELIVERY)
        if row[2].strip()
    }
    if not all(out[k] for k in ("delivery", "portal", "clients")):
        raise ValueError("empty source")
    if script:
        out.pop("google_modified", None)
    else:
        # A later read may be in a different month. Keep only the real
        # timestamps here, not the legacy suffix used for cash workbooks.
        out["google_modified"] = _versions(modified, old_month, include_month=False)
    return out


def refresh(config: dict, old: dict, ozon: dict) -> dict:
    """Fetch and validate a full snapshot in memory. Keep the previous one on error."""
    try:
        month = _month(datetime.now(UTC))
        script = "reader_url" in config
        if script == ("service_account" in config):
            raise ValueError("select one reader")
        with httpx.Client(
            timeout=120, trust_env=False, follow_redirects=False
        ) as client:
            raw = _script(client, config) if script else _sheets(client, config, month)
        return prepare(raw, old, ozon, script=script)
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        UnsupportedAlgorithm,
    ):
        # HTTP exceptions may contain a private workbook or ContentService URL.
        raise ValueError("google_snapshot_invalid") from None
