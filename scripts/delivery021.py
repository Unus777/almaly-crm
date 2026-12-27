"""Narrow Apps Script client. A lost acknowledgement must never replay a write."""

import base64
import hashlib
import json
import re
from datetime import date
from urllib.parse import unquote, urlsplit

import httpx

_NO_DOCUMENT = object()
_PDF_LIMIT = 8 * 1024 * 1024
_PDF_MIME = "application/pdf"
_DOCUMENT_FIELDS = {
    "get_doc": {"posting"},
    "upload_doc": {"posting", "name", "mime", "data"},
    "update": {"posting", "data"},
}


class Rejected(Exception):
    """Local validation failed or the server confirmed a pre-write refusal."""


class Uncertain(Exception):
    """No trustworthy acknowledgement. Reconcile against a fresh snapshot."""


def _check(condition):
    if not condition:
        raise Rejected("delivery_invalid")


def _confirmed(condition):
    if not condition:
        raise Uncertain("delivery_unconfirmed")


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _request(config, action, **fields):
    if action in _DOCUMENT_FIELDS:
        _check(set(fields) == _DOCUMENT_FIELDS[action])
        _check(_matches(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", fields["posting"]))
        if action == "update":
            patch = fields["data"]
            _check(isinstance(patch, dict) and set(patch) == {"cb", "packs"})
            _check_packing(patch["cb"], patch["packs"])
        if action == "upload_doc":
            _check(fields["mime"] == _PDF_MIME)
    else:
        if action == "create":
            _check(
                set(fields) == {"data", "jwts"}
                and fields["jwts"] == {}
                and isinstance(fields["data"], dict)
                and set(fields["data"]) == CREATE_FIELDS
            )
        else:
            _check(action in ("couriers", "assign", "dealer_create"))
    _check(isinstance(config, dict))
    url, key = config.get("url"), config.get("key")
    _check(_matches(r"https://script\.google\.com/macros/s/[a-zA-Z0-9_-]+/exec", url))
    _check(isinstance(key, str) and key.strip() and key == key.strip())
    body = json.dumps({**fields, "action": action, "key": key}).encode()
    try:
        with httpx.Client(
            timeout=35, trust_env=False, follow_redirects=False
        ) as client:
            response = client.post(
                url, content=body, headers={"Content-Type": "text/plain;charset=utf-8"}
            )
            if response.status_code in (302, 303):
                target = response.headers["location"]
                parts = urlsplit(target)
                if (
                    (parts.scheme, parts.netloc, parts.path)
                    != ("https", "script.googleusercontent.com", "/macros/echo")
                    or parts.fragment
                    or key in unquote(target)
                ):
                    raise ValueError
                # ContentService returns a one-use URL. A fresh request carries
                # neither the original POST body nor any cookies set by the script.
                response = client.send(httpx.Request("GET", target))
            reply = response.json() if response.status_code == 200 else None
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        ValueError,
        KeyError,
        OSError,
        RuntimeError,
    ):
        # Transport and JSON exceptions can contain the script URL and raw data.
        # Raise outside the handler to discard the original exception context.
        reply = None
    # A missing Drive file, an access error or a malformed success is not
    # permission to replace a document. Only this exact route error is absence.
    if (
        action == "get_doc"
        and reply == {"ok": False, "error": "Накладная к заказу не прикреплена"}
        and reply["ok"] is False
    ):
        return _NO_DOCUMENT
    _confirmed(
        isinstance(reply, dict)
        and reply.get("ok") is True
        and "result" in reply
        and not reply.get("error")
    )
    return reply["result"]


def _courier_id(value):
    return _matches(r"[a-z0-9_-]{1,20}", value) and value != "auto"


def couriers(config):
    rows = _request(config, "couriers")
    _confirmed(isinstance(rows, list))
    result, seen = [], set()
    for row in rows:
        _confirmed(isinstance(row, dict) and type(row.get("active")) is bool)
        if not row["active"]:
            continue
        cid, name = row.get("id"), row.get("name")
        _confirmed(_courier_id(cid) and cid not in seen)
        _confirmed(isinstance(name, str) and name.strip() and name.isprintable())
        seen.add(cid)
        result.append({"id": cid, "name": name})
    return result


def assign(config, *, number, ver, cid, target):
    """Change one assignment under the script lock, with normal courier notices."""
    _check(_matches(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", number))
    if type(ver) is int:
        _check(0 <= ver < 10**15)
        ver = str(ver)
    _check(_matches(r"0|[1-9][0-9]{0,14}", ver))
    _check((cid == "" or _courier_id(cid)) and _courier_id(target) and cid != target)
    result = _request(
        config,
        "assign",
        postings=[number],
        courier_id=target,
        expect={number: {"ver": ver, "cid": cid}},
        data={"notify": True},
    )
    return _assigned(result, number, ver, target)


def _assigned(result, number, ver, target):
    _confirmed(isinstance(result, dict))
    rows, errors = result.get("rows"), result.get("errors")
    if (
        rows == []
        and result.get("pushed") == 0
        and isinstance(errors, list)
        and len(errors) == 1
        and isinstance(errors[0], dict)
        and errors[0].get("posting") == number
        and _matches(
            r"Заказ .+ уже (?:изменили|у .+|сняли с курьера) — обновите список",
            errors[0].get("error"),
        )
    ):
        raise Rejected("delivery_conflict")
    _confirmed(errors == [] and isinstance(rows, list) and len(rows) == 1)
    row = rows[0]
    # DL_afterChange_ can advance the sheet version once more after producing
    # this acknowledgement. The caller must use a fresh version for the next CAS.
    _confirmed(
        isinstance(row, dict)
        and row.get("posting") == number
        and (
            _courier_id(row.get("courier_id"))
            if target == "auto"
            else row.get("courier_id") == target
        )
        and row.get("ver") == str(int(ver) + 1)
    )
    return {"posting": number, "ver": row["ver"], "courier_id": row["courier_id"]}


def _manual_hold(row):
    # MC_aaKind uses the first dealer metadata line. An empty courier ID alone
    # would make this row eligible on the next auto-assignment tick.
    for line in row["comment"].split("\n"):
        if line.startswith("Дилер: "):
            try:
                meta = json.loads(line.removeprefix("Дилер: "))
            except (ValueError, RecursionError):
                return False
            return (
                isinstance(meta, dict)
                and meta.get("id") == row["posting"]
                and meta.get("sent") == "manual_none"
            )
    return False


def draft(config, *, cb, address, phone, packs, day, reference):
    """Create one unassigned DL row. sheet_written describes the second workbook."""
    for value in (cb, address):
        _check(
            isinstance(value, str)
            and value.strip()
            and value.strip()[0] not in "=+-@"
            and value.isprintable()
        )
    _check(_matches(r"\+?[0-9() -]{1,40}", phone) and re.search(r"[0-9]", phone))
    if not _matches(r"[1-9][0-9]*(?: *уп\.?)?", packs):
        _check_packing(cb, packs)
    _check(_matches(r"CRM-021-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", reference))
    _check(day == "" or _matches(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day))
    formatted = ""
    if day:
        try:
            formatted = date.fromisoformat(day).strftime("%d.%m.%Y")
        except ValueError:
            formatted = None
        _check(formatted)
    result = _request(
        config,
        "dealer_create",
        data={
            "cb": cb,
            "address": address,
            "phone": phone,
            "packs": packs,
            "date": formatted,
            "note": reference,
            # Omitting courier_id enables auto-assignment. An explicit empty
            # value makes Dealers.gs persist the manual_none marker instead.
            "courier_id": "",
            "notify": False,
        },
    )
    _confirmed(isinstance(result, dict) and type(result.get("sheet_written")) is bool)
    row = result.get("row")
    _confirmed(
        isinstance(row, dict)
        and _matches(r"DL-[0-9]{4,}", row.get("posting"))
        and row.get("ver") == "1"
        and row.get("status") == "Новый"
        and row.get("courier_id") == ""
        and row.get("courier") == "Не назначен"
        and isinstance(row.get("comment"), str)
        and reference in row["comment"]
        and _manual_hold(row)
        and result.get("pushed") == 0
    )
    return {
        "posting": row["posting"],
        "ver": row["ver"],
        "sheet_written": result["sheet_written"],
    }


def _check_packing(cb, packs):
    """Validate the one-line cargo format used by packing.mjs and courier.html."""
    _check(_matches(r"(?:УУ)?ЦБ-[0-9]{1,14}", cb))
    _check(isinstance(packs, str) and len(packs) <= 50000 and packs.isprintable())
    summary = re.fullmatch(
        r"([^|]+) \| Всего упаковок: (0|[1-9][0-9]{0,5}) \| Вес 1С: ([0-9]{1,6}(?:[.,][0-9]{1,6})?) кг",
        packs,
    )
    _check(summary and float(summary[3].replace(",", ".")) > 0)
    count = 0
    for line in summary[1].split("; "):
        _check(line.strip() and line.strip()[0] not in "=+-@" and ";" not in line)
        amounts, separator, label = line.partition(" · ")
        if not separator:
            _check(_matches(r".+ \(количество уточнить\)", line))
            continue
        _check(label.strip())
        # A pallet, a loose piece and an extra product are not packages.
        if summary[2] == "0" and amounts.startswith("0 уп + "):
            amounts = amounts.removeprefix("0 уп + ")
        for amount in amounts.split(" + "):
            part = re.fullmatch(r"([1-9][0-9]{0,5}) (палл\.|уп|шт|ед\.)", amount)
            _check(part)
            if part[2] == "уп":
                count += int(part[1])
    _check(count == int(summary[2]))


def _same_document(doc, digest):
    _confirmed(
        isinstance(doc, dict)
        and doc.get("ok") is True
        and not doc.get("error")
        and _matches(r"[^/\\\x00-\x1f]{1,120}", doc.get("name"))
        and isinstance(doc.get("mime"), str)
        and isinstance(doc.get("data"), str)
        and 0 < len(doc["data"]) <= ((_PDF_LIMIT + 2) // 3) * 4
        and (
            "at" not in doc
            or _matches(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", doc["at"])
        )
    )
    try:
        decoded = base64.b64decode(doc["data"], validate=True)
    except ValueError:
        decoded = None
    _confirmed(decoded and len(decoded) <= _PDF_LIMIT)
    return doc["mime"] == _PDF_MIME and hashlib.sha256(decoded).hexdigest() == digest


def attach_packing(config, *, number, cb, packs, content, ver, cid, created=False):
    """Attach one PDF and write only the two packing fields on an active trip.

    The deployed routes do not implement a conditional write. Version and driver
    are checked on acknowledgement, not locked by this client. Never retry a
    partial result. An existing identical PDF can lack a timestamp in get_doc.
    """
    _check_packing(cb, packs)
    _check(
        isinstance(content, bytes)
        and content.startswith(b"%PDF-")
        and len(content) <= _PDF_LIMIT
    )
    _check(_matches(r"0|[1-9][0-9]{0,14}", ver) and (cid == "" or _courier_id(cid)))
    _check(
        _matches(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", number)
        and not re.search(r"-R[0-9]*$", number)
    )
    _check(type(created) is bool)
    if created:
        _check(_matches(r"DL-[0-9]{4,}", number) and ver == "1" and cid == "")
    name, at = upload_verified(config, number, cb, content)
    row = _request(config, "update", posting=number, data={"cb": cb, "packs": packs})
    _confirmed(
        isinstance(row, dict)
        and row.get("posting") == number
        and row.get("cb") == cb
        and row.get("packs") == packs
        and row.get("courier_id") == cid
        and row.get("ver") == str(int(ver) + 1)
        and row.get("status") in ("Новый", "Согласован")
        and (not created or row["status"] == "Новый")
    )
    return {"posting": number, "name": name, "at": at, "ver": row["ver"]}


def upload_verified(config, number, cb, content):
    digest = hashlib.sha256(content).hexdigest()
    existing = _request(config, "get_doc", posting=number)
    if existing is _NO_DOCUMENT:
        # _docs timestamps have minute resolution. Distinguish files in the
        # downstream PDF cache even when their invoice numbers coincide.
        name = f"{cb}-{digest[:16]}.pdf"
        result = _request(
            config,
            "upload_doc",
            posting=number,
            name=name,
            mime=_PDF_MIME,
            data=base64.b64encode(content).decode("ascii"),
        )
        _confirmed(
            isinstance(result, dict)
            and result.get("ok") is True
            and not result.get("error")
        )
        meta = result.get("doc")
        _confirmed(
            isinstance(meta, dict)
            and meta.get("name") == name
            and meta.get("mime") == _PDF_MIME
            and _matches(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", meta.get("at")
            )
        )
        at = meta["at"]
        readback = _request(config, "get_doc", posting=number)
        _confirmed(
            _same_document(readback, digest)
            and readback["name"] == name
            and readback.get("at", at) == at
        )
    else:
        if not _same_document(existing, digest):
            raise Rejected("delivery_document_exists")
        name, at = existing["name"], existing.get("at", "")
    return name, at


CREATE_FIELDS = {
    "posting",
    "source",
    "cb",
    "packs",
    "date",
    "address",
    "phone",
    "ext",
    "lat",
    "lon",
    "unload",
    "comment",
    "warehouse_id",
    "courier_id",
    "delivery",
    "lift",
}


def adjust(config, action, p):
    """Use only the legacy conditional assign path, never a blind status update."""
    number, ver, cid, target = (p[k] for k in ("number", "ver", "cid", "target"))
    _check(
        _matches(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", number)
        and not re.search(r"-R\d*$", number)
    )
    _check(_matches(r"0|[1-9][0-9]{0,11}", ver) and (not cid or _courier_id(cid)))
    data = {"notify": True}
    if action == "auto":
        _check(target == "auto")
    elif action == "unassign":
        _check(_matches(r"DL-\d+", number) and cid and target == "")
    elif action in ("tariff", "reschedule"):
        _check(cid == target and (cid or _matches(r"DL-\d+", number)))
        if action == "reschedule":
            data["date"] = date.fromisoformat(p["day"]).strftime("%d.%m.%Y")
        else:
            for field in ("delivery", "lift"):
                _check(type(p[field]) is int and 0 <= p[field] <= 999999)
                data[field] = str(p[field])
    else:
        raise Rejected("delivery_invalid")
    result = _request(
        config,
        "assign",
        postings=[number],
        courier_id=target,
        expect={number: {"ver": ver, "cid": cid}},
        data=data,
    )
    answer = _assigned(result, number, ver, target)
    _confirmed(
        all(
            str(result["rows"][0].get(k)) == v for k, v in data.items() if k != "notify"
        )
    )
    return answer


def _plain(value, limit=500):
    return " ".join(str(value or "").split())[:limit]


def create_market(config, job):
    from scripts.live_sources import _phone

    src, p, doc = job["row"], job["payload"], job["packing"]
    option = src["route025"]
    ym = src["channel"] == "Яндекс Маркет"
    number = p["number"]
    _check(
        src["channel"] in ("Ozon", "Яндекс Маркет")
        and not src.get("delivery")
        and not src.get("fbs")
        and option["eligible"]
        and number == src["number"]
        and src.get("active")
        and _matches(r"YM-[1-9][0-9]*" if ym else r"[0-9]+-[0-9]+-[0-9]+", number)
    )
    _check(p["target"] == "auto" or _courier_id(p["target"]))
    _check_packing(doc["cb"], doc["packs"])
    content = doc["content"]
    _check(
        content.startswith(b"%PDF-")
        and len(content) <= _PDF_LIMIT
        and hashlib.sha256(content).hexdigest() == doc["sha256"]
    )
    source = "ym_remi" if ym else "ozon_almaly"
    products = [{k: i.get(k) for k in ("name", "offer", "qty")} for i in src["items"]]
    info = {
        "src": source,
        "customer": _plain(src.get("name")),
        "products": products,
        "window": _plain(src.get("window")),
        "eac_required": bool(ym and option.get("eac_required")),
        "address_comment": _plain(option.get("note"), 600),
    }
    lines = [p["reference"]]
    if info["window"]:
        lines.append("Время доставки: " + info["window"])
    lines.append("Ozon: " + json.dumps(info, ensure_ascii=False, separators=(",", ":")))
    lng, lat = src.get("pt") or ("", "")
    data = {
        "posting": number,
        "source": source,
        "date": date.fromisoformat(p["day"]).strftime("%d.%m.%Y"),
        "cb": doc["cb"],
        "packs": doc["packs"],
        "courier_id": p["target"],
        "delivery": str(p["delivery"]),
        "lift": str(p["lift"]),
        "lat": str(lat),
        "lon": str(lng),
        "address": _plain(src["address"], 1000),
        "phone": _phone(src["phone"]),
        "ext": option.get("ext", ""),
        "unload": _plain(option.get("unload")),
        "warehouse_id": option.get("warehouse_id", ""),
        "comment": "\n".join(lines),
    }
    _check(
        data["address"]
        and data["address"][0] not in "=+-@"
        and data["phone"]
        and len(data["comment"]) < 45000
        and _matches(r"[0-9]{0,12}", data["ext"])
        and _matches(r"[0-9]{0,24}", data["warehouse_id"])
        and _matches(r"CRM-021-[0-9a-f-]{36}", p["reference"])
        and all(_matches(r"\d{1,6}", data[k]) for k in ("delivery", "lift"))
    )
    result = _request(config, "create", data=data, jwts={})
    _confirmed(
        isinstance(result, dict)
        and result.get("status") == "Новый"
        and result.get("ver") == "1"
        and all(
            result.get(k) == data[k]
            for k in ("posting", "cb", "packs", "source", "date", "comment")
        )
        and _courier_id(result.get("courier_id"))
        and p["target"] in ("auto", result["courier_id"])
    )
    # The full manifest was already stored at creation. Never update the row again.
    try:
        upload_verified(config, number, doc["cb"], content)
    except Rejected:
        raise Uncertain("created_check_pdf") from None
    return result["courier_id"]
