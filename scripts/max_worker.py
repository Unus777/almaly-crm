"""MaxBot worker inside almaly-crm (clean Python port of MaxBot.gs v21).

Read-only towards Ozon (Almaly + Remi) and Yandex Market (DBS 149354524).
Stores marker and all bot state in PostgreSQL (crm.max_bot_state).
Writes accepted ЦБ/УУЦБ PDFs directly to crm.company_pdfs020 + crm.max_bot_deliveries,
triggering internal warehouse tasks and courier Web Push via api.push.
"""

import argparse
from datetime import UTC, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from psycopg.types.json import Jsonb

from api.access import connect
from scripts import max_delivery
from scripts.max_format import (
    MANUAL_POSTS,
    MSK,
    SOURCES,
    SRC_CFG,
    SRC_DEFAULT,
    build_delivery_payload,
    cancel_text,
    cfg_of,
    change_text,
    channel_of,
    fresh_delivering,
    is_fbs,
    is_pickup,
    items_sig,
    items_str,
    key_of,
    kind_of,
    order_text,
    posting_items,
    return_text,
    src_of,
    tag_of,
    ym_parse_date,
    ym_posting,
)
from scripts.max_pdf import (
    cb_forms,
    cb_from_name,
    cb_from_text,
    cb_same,
    diff_items,
    extract_text,
    items_from_text,
    items_total,
    parse_cb_items,
    row_total,
    same_items,
    verify_cb,
)

LOG = logging.getLogger("max_worker")

CLOSED_MARKETS = frozenset({"delivered", "cancelled", "returned", "partially_returned"})
CLOSED_STATUSES = frozenset({
    "Доставлен", "Отменён", "Отменен", "Возврат", "Частичный возврат",
    "delivered", "cancelled", "returned", "partially_returned",
})


def _row_is_closed(row: dict | None) -> bool:
    if not row:
        return False
    return (
        row.get("active") is False
        or str(row.get("market") or "").strip().lower() in CLOSED_MARKETS
        or str(row.get("status") or "").strip() in CLOSED_STATUSES
    )


def _db_board_rows(db) -> list[dict]:
    if db is None:
        return []
    try:
        reg = db.execute("SELECT to_regclass('crm.company_sources020') AS reg").fetchone()
        if not reg or not reg["reg"]:
            return []
        rec = db.execute("SELECT data FROM crm.company_sources020 WHERE singleton").fetchone()
        data = (rec["data"] if rec else None) or {}
        rows = data.get("rows") if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else []
    except Exception as err:
        LOG.warning("Failed to read crm.company_sources020 for active fallback: %s", mask(err))
        return []


def _db_delivery_flags(db) -> dict[tuple[str, str], dict]:
    if db is None:
        return {}
    try:
        if not max_delivery._tables_exist(db):
            return {}
        rows = db.execute("SELECT channel, number, status, fbs, cb FROM crm.max_bot_deliveries").fetchall()
        return {(str(r["channel"]), str(r["number"]).strip()): dict(r) for r in rows}
    except Exception as err:
        LOG.warning("Failed to read crm.max_bot_deliveries flags: %s", mask(err))
        return {}


def _src_for_board_row(row: dict) -> str:
    src = str(row.get("source") or "").strip()
    if src in SRC_CFG:
        return src
    if row.get("channel") == "Яндекс Маркет":
        return "ym_remi"
    return SRC_DEFAULT

OZON_BASE = "https://api-seller.ozon.ru"
YM_BASE = "https://api.partner.market.yandex.ru"
MAX_APIS = ("https://platform-api.max.ru", "https://platform-api2.max.ru")

OZON_STATUSES = [
    "awaiting_registration",
    "acceptance_in_progress",
    "awaiting_approve",
    "awaiting_packaging",
    "awaiting_deliver",
    "not_accepted",
]
YM_NEW_STATUSES = ["PROCESSING", "DELIVERY"]
YM_RET_STATUSES = ["RETURNED"]

DAY_MS = 86_400_000
KEEP_DAYS = 30
RET_DAYS = 14
CB_TRIES = 5
MAX_EVENTS = 8
FAIL_ALERT = 6
CHG_WAIT_MIN = 20
LOCK_ID = 27012616

DEFAULT_CHAT_ID = "-72062128349815"
DEFAULT_CREDS_FILE = Path("/max-credentials/max.json")
DEFAULT_STATE_DIR = Path("/state")

_RE_PHONE_MASK = re.compile(r"\+?\d[\d\s()-]{9,}\d")
_RE_KEY_MASK = re.compile(r"[A-Za-z0-9_-]{40,}")
_RE_ADDR_NORM = re.compile(r"[^a-zа-яё0-9]+")
_RE_CHG_TEXT = re.compile(r"измен[её]н|изменени|исправлен|скорректир", re.IGNORECASE)
_RE_CHG_DELTA = re.compile(r"([+\-−–])\s*(\d+)\s*уп", re.IGNORECASE)
_RE_SEND_CMD = re.compile(r"/send\s+([0-9A-Za-z-]{5,})", re.IGNORECASE)


def mask(s: Any) -> str:
    text = _RE_PHONE_MASK.sub("<тел>", str(s))
    return _RE_KEY_MASK.sub("<ключ>", text)


def today_day(now_ms: int | None = None) -> int:
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    return ms // DAY_MS


def load_config(env: dict[str, str] | None = None, creds_path: Path | None = None) -> dict[str, str]:
    """Load config from optional read-only JSON file + environment variables (env wins)."""
    cfg: dict[str, str] = {}
    env_map = os.environ if env is None else env
    path = creds_path or Path(env_map.get("MAX_CREDENTIALS_FILE") or str(DEFAULT_CREDS_FILE))
    if path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                if v is not None and str(v).strip():
                    cfg[str(k)] = str(v).strip()
    for k, v in env_map.items():
        if v is not None and str(v).strip():
            cfg[k] = str(v).strip()
    cfg.setdefault("MAX_CHAT_ID", DEFAULT_CHAT_ID)
    cfg.setdefault("MAX_DEFAULT_COURIER", "Рашад")
    return cfg


def is_dry_run(cfg: dict[str, str]) -> bool:
    return cfg.get("MAX_DRY_RUN", "0") == "1"


def enabled_sources(cfg: dict[str, str]) -> list[str]:
    out = []
    for src in SOURCES:
        c = SRC_CFG[src]
        if not c["optional"] or bool(cfg.get(c["key_env"])):
            out.append(src)
    return out


def fbs_warehouses_for(cfg: dict[str, str], src: str) -> tuple[int, ...]:
    c = cfg_of(src)
    if c.get("fbs"):
        return tuple(c["fbs"])
    raw = cfg.get(c.get("fbs_env", ""), "")
    vals = []
    for tok in re.split(r"[\s,;]+", raw):
        if tok.isdigit():
            vals.append(int(tok))
    return tuple(vals)


# ---------- PostgreSQL state store ----------

EMPTY_STATE_KEYS = ("orders", "mids", "seen", "done", "cx", "rets", "err", "chg", "pend", "init", "prime")


def normalize_state(raw: dict | None) -> dict:
    st = dict(raw) if isinstance(raw, dict) else {}
    for k in EMPTY_STATE_KEYS:
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def prune_state(st: dict, now_ms: int | None = None) -> dict:
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    td = today_day(ms)
    old = lambda d: td - int(d or 0) > KEEP_DAYS

    for bucket in ("seen", "done", "cx", "rets"):
        for k in list(st[bucket]):
            if old(st[bucket][k]):
                del st[bucket][k]
    for k in list(st["chg"]):
        if ms - int((st["chg"][k] or {}).get("at") or 0) > 3 * DAY_MS:
            del st["chg"][k]
    for k in list(st["orders"]):
        o = st["orders"][k] or {}
        at = int(o.get("at") or 0)
        if at and old(at // DAY_MS):
            del st["orders"][k]
            mid = o.get("mid")
            if mid and mid in st["mids"]:
                del st["mids"][mid]
    return st


def db_get_kv(db, key: str, default: Any = None) -> Any:
    rec = db.execute("SELECT value FROM crm.max_bot_state WHERE key=%s", (key,)).fetchone()
    return rec["value"] if rec else default


def db_set_kv(db, key: str, value: Any):
    db.execute(
        """INSERT INTO crm.max_bot_state(key, value) VALUES (%s, %s)
           ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=now()""",
        (key, Jsonb(value)),
    )


def load_state(db) -> dict:
    max_delivery.initialize(db)
    return normalize_state(db_get_kv(db, "state", {}))


def save_state(db, st: dict, now_ms: int | None = None):
    prune_state(st, now_ms)
    db_set_kv(db, "state", st)


def import_gas_state(db, raw_data: dict) -> dict:
    """Import state exported from GAS (supports raw state dict, {marker, state}, or MB_STATE_* chunks)."""
    max_delivery.initialize(db)
    marker = None
    bot_id = None
    chat_id = None
    incoming = raw_data

    if isinstance(raw_data, dict):
        if "MB_STATE_N" in raw_data:
            n = int(raw_data.get("MB_STATE_N") or 0)
            joined = "".join(str(raw_data.get(f"MB_STATE_{i}", "")) for i in range(n))
            incoming = json.loads(joined) if joined else {}
            marker = raw_data.get("MB_MARKER")
            bot_id = raw_data.get("MB_BOT_ID")
            chat_id = raw_data.get("MAX_CHAT_ID")
        elif "state" in raw_data and isinstance(raw_data["state"], dict):
            incoming = raw_data["state"]
            marker = raw_data.get("marker") or raw_data.get("MB_MARKER")
            bot_id = raw_data.get("bot_id") or raw_data.get("MB_BOT_ID")
            chat_id = raw_data.get("chat_id") or raw_data.get("MAX_CHAT_ID")

    cur = load_state(db)
    inc = normalize_state(incoming)
    for k in EMPTY_STATE_KEYS:
        cur[k].update(inc[k])
    for extra in ("cxinit", "rinit"):
        if extra in inc:
            cur[extra] = inc[extra]

    # Always register the 3 manually posted Ozon Almaly orders so they never duplicate
    td = today_day()
    for mp in MANUAL_POSTS:
        pn, mid = mp["posting"], mp["mid"]
        cur["seen"].setdefault(pn, td)
        cur["mids"][mid] = pn
        cur["orders"].setdefault(
            pn,
            {"mid": mid, "items": [], "at": int(time.time() * 1000), "src": SRC_DEFAULT},
        )

    save_state(db, cur)
    if marker is not None and str(marker).strip():
        db_set_kv(db, "marker", str(marker).strip())
    if bot_id is not None and str(bot_id).strip():
        db_set_kv(db, "bot_id", str(bot_id).strip())
    if chat_id is not None and str(chat_id).strip():
        db_set_kv(db, "chat_id", str(chat_id).strip())

    return {
        "orders": len(cur["orders"]),
        "mids": len(cur["mids"]),
        "seen": len(cur["seen"]),
        "done": len(cur["done"]),
        "marker": db_get_kv(db, "marker", ""),
    }


# ---------- HTTP Clients (STRICTLY READ-ONLY for Ozon and Yandex Market) ----------


class MaxApiClient:
    """Max Messenger API client with primary + fallback host and MAX_DRY_RUN protection."""

    def __init__(self, cfg: dict[str, str], client: httpx.Client | None = None):
        self.cfg = cfg
        self._client = client

    def _token(self) -> str:
        tok = self.cfg.get("MAX_BOT_TOKEN", "").strip()
        if not tok:
            raise RuntimeError("MaxBot: не задан MAX_BOT_TOKEN")
        return tok

    def request(self, method: str, path: str, query: dict | None = None, body: dict | None = None) -> dict:
        token = self._token()
        qs = urlencode({k: v for k, v in (query or {}).items() if v not in (None, "")})
        last_err: Exception | None = None
        for idx, base in enumerate(MAX_APIS):
            url = f"{base}{path}" + (f"?{qs}" if qs else "")
            try:
                if self._client is not None:
                    res = self._client.request(
                        method.upper(), url, headers={"Authorization": token}, json=body, timeout=30.0
                    )
                else:
                    with httpx.Client(verify=(idx == 0), timeout=30.0) as cli:
                        res = cli.request(
                            method.upper(), url, headers={"Authorization": token}, json=body
                        )
                text = res.text or ""
                try:
                    data = res.json() if text else {}
                except ValueError:
                    data = {"raw": text[:200]}
                if res.status_code >= 500 or (res.status_code == 404 and data.get("code") == "method.not.found"):
                    last_err = RuntimeError(f"Max HTTP {res.status_code}")
                    continue
                if res.status_code < 200 or res.status_code >= 300:
                    raise RuntimeError(f"Max {method} {path} HTTP {res.status_code}: {text[:200]}")
                return data if isinstance(data, dict) else {}
            except httpx.HTTPError as err:
                last_err = err
        raise last_err or RuntimeError("Max API недоступен")

    def send(self, where: dict, text: str, reply_mid: str | None = None) -> str:
        if is_dry_run(self.cfg):
            LOG.info("[DRY-RUN] send %s: %s", where, mask(text.replace("\n", " | "))[:160])
            return ""
        body: dict[str, Any] = {"text": text}
        if reply_mid:
            body["link"] = {"type": "reply", "mid": reply_mid}
        data = self.request("POST", "/messages", where, body)
        return str(((data.get("message") or {}).get("body") or {}).get("mid") or "")

    def notify(self, text: str, reply_mid: str | None = None) -> str:
        owner = self.cfg.get("MAX_OWNER_ID", "").strip()
        chat = self.cfg.get("MAX_CHAT_ID", "").strip()
        if owner and not text.startswith("✅"):
            try:
                return self.send({"user_id": owner}, text)
            except Exception as err:
                LOG.error("MaxBot DM owner failed: %s", mask(err))
        if chat:
            return self.send({"chat_id": chat}, text, reply_mid)
        LOG.info("MaxBot (no chat): %s", mask(text))
        return ""

    def download(self, url: str) -> bytes:
        if not url:
            raise RuntimeError("у файла нет ссылки")
        if self._client is not None:
            r = self._client.get(url, follow_redirects=True, timeout=30.0)
            if r.status_code != 200:
                r = self._client.get(url, headers={"Authorization": self._token()}, follow_redirects=True, timeout=30.0)
            if r.status_code != 200:
                raise RuntimeError(f"PDF не скачался: HTTP {r.status_code}")
            return r.content
        with httpx.Client(follow_redirects=True, timeout=30.0) as cli:
            r = cli.get(url)
            if r.status_code != 200:
                r = cli.get(url, headers={"Authorization": self._token()})
            if r.status_code != 200:
                raise RuntimeError(f"PDF не скачался: HTTP {r.status_code}")
            return r.content


class MarketReadClient:
    """Strictly READ-ONLY client for Ozon (Almaly + Remi) and Yandex Market (DBS 149354524)."""

    ALLOWED_OZON_PATHS = frozenset({
        "/v4/posting/fbs/list",
        "/v3/posting/fbs/get",
        "/v4/product/info/attributes",
        "/v5/product/info/prices",
        "/v2/returns/rfbs/list",
        "/v1/returns/list",
    })

    def __init__(self, cfg: dict[str, str], client: httpx.Client | None = None):
        self.cfg = cfg
        self._client = client

    def _ozon(self, path: str, body: dict, src: str = SRC_DEFAULT) -> dict:
        if path not in self.ALLOWED_OZON_PATHS:
            raise RuntimeError(f"Read-only violation: {path}")
        c = cfg_of(src)
        cid = self.cfg.get(c["id_env"]) or c.get("id_default") or ""
        key = self.cfg.get(c["key_env"]) or ""
        if not cid or not key:
            raise RuntimeError(f"MaxBot: не заданы {c['id_env']} / {c['key_env']}")
        last_err: Exception | None = None
        for attempt in range(3):
            fatal = False
            try:
                headers = {"Client-Id": cid, "Api-Key": key}
                if self._client is not None:
                    res = self._client.post(OZON_BASE + path, headers=headers, json=body, timeout=30.0)
                else:
                    with httpx.Client(timeout=30.0) as cli:
                        res = cli.post(OZON_BASE + path, headers=headers, json=body)
                if 200 <= res.status_code < 300:
                    return res.json() if res.text else {}
                fatal = res.status_code != 429 and res.status_code < 500
                last_err = RuntimeError(f"Ozon {path} HTTP {res.status_code} {res.text[:200]}")
            except httpx.HTTPError as err:
                last_err = err
            if fatal:
                raise last_err
            if attempt < 2:
                time.sleep(attempt + 1)
        raise last_err or RuntimeError("Ozon API error")

    def _ym_cfg(self) -> dict[str, str]:
        c = SRC_CFG["ym_remi"]
        return {
            "key": self.cfg.get(c["key_env"]) or "",
            "camp": self.cfg.get(c["camp_env"]) or c["camp_default"],
            "biz": self.cfg.get(c["biz_env"]) or c["biz_default"],
        }

    def _ym_get(self, path: str, query: dict | None = None) -> dict:
        yc = self._ym_cfg()
        if not yc["key"]:
            raise RuntimeError("MaxBot: не задан YM_API_KEY")
        params = []
        for k, v in (query or {}).items():
            vals = v if isinstance(v, (list, tuple)) else [v]
            for item in vals:
                if item not in (None, ""):
                    params.append((k, str(item)))
        last_err: Exception | None = None
        for attempt in range(3):
            fatal = False
            try:
                if self._client is not None:
                    res = self._client.get(YM_BASE + path, headers={"Api-Key": yc["key"]}, params=params, timeout=30.0)
                else:
                    with httpx.Client(timeout=30.0) as cli:
                        res = cli.get(YM_BASE + path, headers={"Api-Key": yc["key"]}, params=params)
                if 200 <= res.status_code < 300:
                    return res.json() if res.text else {}
                fatal = res.status_code not in (420, 429) and res.status_code < 500
                last_err = RuntimeError(f"YM {path} HTTP {res.status_code} {res.text[:200]}")
            except httpx.HTTPError as err:
                last_err = err
            if fatal:
                raise last_err
            if attempt < 2:
                time.sleep(attempt + 1)
        raise last_err or RuntimeError("YM API error")

    def _ym_bids(self, skus: list[str]) -> dict:
        out: dict[str, Any] = {}
        yc = self._ym_cfg()
        if not yc["key"] or not skus:
            return out
        try:
            for i in range(0, len(skus), 200):
                batch = skus[i : i + 200]
                url = f"{YM_BASE}/v2/businesses/{yc['biz']}/bids/info"
                if self._client is not None:
                    res = self._client.post(url, headers={"Api-Key": yc["key"]}, json={"skus": batch}, timeout=30.0)
                else:
                    with httpx.Client(timeout=30.0) as cli:
                        res = cli.post(url, headers={"Api-Key": yc["key"]}, json={"skus": batch})
                if not (200 <= res.status_code < 300):
                    raise RuntimeError(f"YM bids/info HTTP {res.status_code}")
                data = res.json() if res.text else {}
                for b in ((data.get("result") or {}).get("bids") or []):
                    sku = b.get("sku")
                    bid = b.get("bid")
                    if sku and isinstance(bid, (int, float)):
                        out[str(sku)] = float(bid) / 100.0
        except Exception as err:
            LOG.warning("YM bids/info failed, using default 5%%: %s", mask(err))
            out["failed"] = True
        return out

    def _ozon_list_statuses(self, now_ms: int, src: str, statuses: list[str], with_analytics: bool = True, max_pages: int = 50) -> list[dict]:
        since = datetime.fromtimestamp((now_ms - 14 * DAY_MS) / 1000, tz=UTC).isoformat()
        to = datetime.fromtimestamp((now_ms + DAY_MS) / 1000, tz=UTC).isoformat()
        out: list[dict] = []
        cursor = ""
        for _ in range(max_pages):
            body: dict[str, Any] = {
                "filter": {"since": since, "to": to, "statuses": statuses},
                "limit": 100,
                "sort_dir": "asc",
                "with": {"analytics_data": with_analytics, "financial_data": False},
            }
            if cursor:
                body["cursor"] = cursor
            d = self._ozon("/v4/posting/fbs/list", body, src)
            postings = d.get("postings") or (d.get("result") or {}).get("postings") or []
            for p in postings:
                if isinstance(p, dict):
                    p["mb_src"] = src
                    out.append(p)
            cursor = d.get("cursor") or ""
            if not d.get("has_next") or not cursor:
                break
        return out

    def list_orders(self, src: str, now_ms: int) -> list[dict]:
        if kind_of(src) == "ym":
            from_day = datetime.fromtimestamp((now_ms - 14 * DAY_MS) / 1000, tz=MSK).strftime("%d-%m-%Y")
            to_day = datetime.fromtimestamp(now_ms / 1000, tz=MSK).strftime("%d-%m-%Y")
            return [ym_posting(o) for o in self._ym_orders({"status": YM_NEW_STATUSES, "fromDate": from_day, "toDate": to_day})]
        return self._ozon_list_statuses(now_ms, src, OZON_STATUSES, with_analytics=True, max_pages=50)

    def list_delivering(self, src: str, now_ms: int) -> list[dict]:
        if kind_of(src) != "ozon":
            return []
        return self._ozon_list_statuses(now_ms, src, ["delivering"], with_analytics=True, max_pages=20)

    def list_cancelled(self, src: str, now_ms: int) -> list[dict]:
        if kind_of(src) == "ym":
            u_from = datetime.fromtimestamp((now_ms - 14 * DAY_MS) / 1000, tz=MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")
            u_to = datetime.fromtimestamp(now_ms / 1000, tz=MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")
            return [ym_posting(o) for o in self._ym_orders({"status": ["CANCELLED"], "updatedAtFrom": u_from, "updatedAtTo": u_to})]
        return self._ozon_list_statuses(now_ms, src, ["cancelled"], with_analytics=False, max_pages=20)

    def list_returns(self, src: str, now_ms: int) -> tuple[list[dict], list[Exception]]:
        if kind_of(src) == "ym":
            u_from = datetime.fromtimestamp((now_ms - RET_DAYS * DAY_MS) / 1000, tz=MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")
            u_to = datetime.fromtimestamp(now_ms / 1000, tz=MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")
            out = []
            for o in self._ym_orders({"status": YM_RET_STATUSES, "updatedAtFrom": u_from, "updatedAtTo": u_to}):
                p = ym_posting(o)
                stt = str(o.get("status") or "")
                try:
                    created = int(datetime.fromisoformat(ym_parse_date(o.get("updatedAt"))).timestamp() * 1000)
                except ValueError:
                    created = 0
                if stt == "PARTIALLY_RETURNED":
                    out.append({
                        "key": key_of("ym_remi", f"ym:{o['id']}:{stt}"),
                        "posting": p["posting_number"],
                        "offer": "",
                        "qty": 0,
                        "reason": "частичный возврат, состав — в кабинете Маркета",
                        "created": created,
                        "partial": True,
                    })
                else:
                    for idx, prod in enumerate(p["products"]):
                        out.append({
                            "key": key_of("ym_remi", f"ym:{o['id']}:{stt}:{idx}"),
                            "posting": p["posting_number"],
                            "offer": prod["offer_id"],
                            "qty": prod["quantity"],
                            "reason": "полный возврат",
                            "created": created,
                            "partial": False,
                        })
            return out, []

        out, errors = [], []
        try:
            last_id = 0
            since = datetime.fromtimestamp((now_ms - RET_DAYS * DAY_MS) / 1000, tz=UTC).isoformat()
            to = datetime.fromtimestamp((now_ms + DAY_MS) / 1000, tz=UTC).isoformat()
            for _ in range(5):
                d = self._ozon(
                    "/v2/returns/rfbs/list",
                    {"filter": {"created_at": {"from": since, "to": to}}, "limit": 200, "last_id": last_id},
                    src,
                )
                rets = d.get("returns") if isinstance(d.get("returns"), list) else (d.get("returns") or {}).get("returns") or []
                for x in rets:
                    stt = x.get("state") or {}
                    if stt.get("state") == "Cancelled" or stt.get("group_state") == "rejected":
                        continue
                    try:
                        cr = int(datetime.fromisoformat(str(x.get("created_at") or "").replace("Z", "+00:00")).timestamp() * 1000)
                    except ValueError:
                        cr = 0
                    out.append({
                        "key": key_of(src, f"rfbs:{x.get('return_id')}"),
                        "posting": x.get("posting_number"),
                        "offer": (x.get("product") or {}).get("offer_id") or "",
                        "qty": 1,
                        "reason": stt.get("state_name") or "",
                        "created": cr,
                        "partial": False,
                    })
                if len(rets) < 200:
                    break
                last_id = rets[-1].get("return_id") or 0
        except Exception as err:
            errors.append(err)

        try:
            lid = 0
            for _ in range(5):
                d2 = self._ozon("/v1/returns/list", {"filter": {}, "limit": 200, "last_id": lid}, src)
                rets2 = d2.get("returns") or []
                for x in rets2:
                    out.append({
                        "key": key_of(src, f"fbs:{x.get('id')}"),
                        "posting": x.get("posting_number"),
                        "offer": (x.get("product") or {}).get("offer_id") or "",
                        "qty": (x.get("product") or {}).get("quantity") or 1,
                        "reason": x.get("return_reason_name") or "",
                        "created": 0,
                        "partial": False,
                    })
                if not d2.get("has_next") or not rets2:
                    break
                lid = rets2[-1].get("id") or 0
        except Exception as err:
            errors.append(err)

        if errors and not out:
            raise errors[0]
        return out, errors

    def get_order(self, src: str, posting: str) -> dict:
        if kind_of(src) == "ym":
            yc = self._ym_cfg()
            oid = re.sub(r"^YM-", "", str(posting), flags=re.IGNORECASE)
            oid = re.sub(r"-R$", "", oid, flags=re.IGNORECASE)
            if not oid.isdigit():
                raise RuntimeError(f"не номер заказа Маркета: {posting}")
            d = self._ym_get(f"/v2/campaigns/{yc['camp']}/orders/{oid}")
            if not (d.get("order") and d["order"].get("id") is not None):
                raise RuntimeError(f"Маркет не вернул заказ {posting}")
            p = ym_posting(d["order"])
            if not p["customer"]["phone"]:
                try:
                    buyer = (self._ym_get(f"/v2/campaigns/{yc['camp']}/orders/{oid}/buyer") or {}).get("result") or {}
                    if buyer.get("phone"):
                        p["customer"]["phone"] = str(buyer["phone"])
                        if not p["addressee"]["phone"]:
                            p["addressee"]["phone"] = str(buyer["phone"])
                    if not p["customer"]["name"]:
                        p["customer"]["name"] = " ".join(
                            x for x in (buyer.get("lastName"), buyer.get("firstName"), buyer.get("middleName")) if x
                        )
                except Exception as err:
                    LOG.warning("YM buyer phone unavailable: %s", mask(err))
            return p

        d = self._ozon(
            "/v3/posting/fbs/get",
            {"posting_number": posting, "with": {"analytics_data": True, "barcodes": True, "related_postings": True}},
            src,
        )
        p = d.get("result") or {}
        if not p.get("posting_number"):
            raise RuntimeError(f"Ozon не вернул отправление {posting}")
        offers = [x.get("offer_id") for x in (p.get("products") or []) if x.get("offer_id")]
        p["product_attributes"] = []
        if offers:
            try:
                a = self._ozon(
                    "/v4/product/info/attributes",
                    {"filter": {"offer_id": offers, "visibility": "ALL"}, "limit": 100, "sort_dir": "ASC", "last_id": ""},
                    src,
                )
                res = a.get("result")
                p["product_attributes"] = res if isinstance(res, list) else ((res or {}).get("items") or a.get("items") or [])
            except Exception:
                pass
        p["mb_src"] = src
        return p

    def get_prices_or_bids(self, src: str, offers: list[str]) -> dict:
        if kind_of(src) == "ym":
            return self._ym_bids(offers)
        out: dict[str, Any] = {}
        for i in range(0, len(offers), 100):
            try:
                d = self._ozon(
                    "/v5/product/info/prices",
                    {"filter": {"offer_id": offers[i : i + 100], "visibility": "ALL"}, "limit": 100},
                    SRC_DEFAULT,
                )
                items = d.get("items") or (d.get("result") or {}).get("items") or []
                for x in items:
                    if x.get("offer_id"):
                        out[x["offer_id"]] = x
            except Exception as err:
                LOG.warning("Ozon prices unavailable, fallback 51%%: %s", mask(err))
        return out

    def _ym_orders(self, query: dict) -> list[dict]:
        yc = self._ym_cfg()
        out = []
        token = ""
        for _ in range(40):
            q = dict(query)
            q["limit"] = 50
            if token:
                q["pageToken"] = token
            d = self._ym_get(f"/v2/campaigns/{yc['camp']}/orders", q)
            lst = d.get("orders") or []
            for o in lst:
                if o and o.get("fake") is not True and o.get("id") is not None:
                    out.append(o)
            token = (d.get("paging") or {}).get("nextPageToken") or ""
            if not token or not lst:
                break
        return out


# ---------- Core Worker Logic ----------


class MaxBotWorker:
    def __init__(
        self,
        cfg: dict[str, str],
        max_api: MaxApiClient | None = None,
        market: MarketReadClient | None = None,
        now_ms_fn=None,
    ):
        self.cfg = cfg
        self.max_api = max_api or MaxApiClient(cfg)
        self.market = market or MarketReadClient(cfg)
        self._now_ms = now_ms_fn or (lambda: int(time.time() * 1000))

    @property
    def dry_run(self) -> bool:
        return is_dry_run(self.cfg)

    def _say(self, dm: str | None, text: str, reply_mid: str | None = None) -> str:
        if not dm:
            return self.max_api.notify(text, reply_mid)
        try:
            return self.max_api.send({"user_id": dm}, text)
        except Exception as err:
            LOG.error("DM send failed: %s", mask(err))
            return ""

    def _waiting(self, o: dict) -> bool:
        return not o.get("done") and not o.get("cx") and not o.get("fbs")

    def _hits_str(self, st: dict, hits: list[str]) -> str:
        srcs = [src_of(st["orders"].get(k)) for k in hits]
        multi = any(s != srcs[0] for s in srcs)
        return ", ".join(f"{k} — {cfg_of(s)['label']}" if multi else k for k, s in zip(hits, srcs))

    def _pdf_attachment(self, body: dict | None) -> dict | None:
        for a in (body or {}).get("attachments") or []:
            name = a.get("filename") or (a.get("payload") or {}).get("filename") or ""
            if a.get("type") == "file" and name.lower().endswith(".pdf"):
                return {"name": name, "url": (a.get("payload") or {}).get("url")}
        return None

    def _source_body(self, msg: dict) -> dict | None:
        link = msg.get("link") or {}
        if self._pdf_attachment(msg.get("body")):
            return msg["body"]
        if link.get("type") == "forward" and link.get("message") and self._pdf_attachment(link["message"]):
            return link["message"]
        return None

    def _find_order_reply(self, st: dict, msg: dict) -> dict:
        link = msg.get("link") or {}
        if link.get("type") != "reply" or not link.get("message"):
            return {"error": "ЦБ прислан не ответом на сообщение заказа"}
        mid = link["message"].get("mid")
        if mid and mid in st["mids"]:
            pn = st["mids"][mid]
            return {"posting": pn, "items": (st["orders"].get(pn) or {}).get("items") or []}
        quoted = items_from_text(link["message"].get("text") or "")
        if not quoted:
            return {"error": "не понял, на какой заказ ответ"}
        hits = [k for k, o in st["orders"].items() if self._waiting(o) and same_items(o.get("items") or [], quoted)]
        if len(hits) == 1:
            return {"posting": hits[0], "items": st["orders"][hits[0]]["items"]}
        if len(hits) > 1:
            return {"error": "под этот состав подходят несколько заказов: " + self._hits_str(st, hits)}
        desc = ", ".join(f"{x['qty']} уп {x['offer']}" for x in quoted)
        return {"error": f"заказ с составом {desc} не найден среди новых заказов"}

    def _match_by_pdf(self, st: dict, text: str, db=None) -> dict:
        board_rows = _db_board_rows(db)
        deliv_flags = _db_delivery_flags(db)

        # Build set of (channel, number) that are closed (delivered/cancelled/returned) or FBS in CRM DB.
        active_board_keys: set[tuple[str, str]] = set()
        closed_or_fbs_board_keys: set[tuple[str, str]] = set()
        for r in board_rows:
            ch = str(r.get("channel") or "")
            pn = str(r.get("number") or "").strip()
            if not ch or not pn:
                continue
            if _row_is_closed(r) or r.get("fbs"):
                closed_or_fbs_board_keys.add((ch, pn))
            else:
                active_board_keys.add((ch, pn))
        excluded_keys: set[tuple[str, str]] = closed_or_fbs_board_keys - active_board_keys
        for key, drow in deliv_flags.items():
            if drow.get("fbs") or str(drow.get("status") or "").strip() in CLOSED_STATUSES:
                excluded_keys.add(key)

        hits = [
            k for k, o in st["orders"].items()
            if self._waiting(o)
            and o.get("items")
            and (channel_of(src_of(o)), str(k).strip()) not in excluded_keys
            and verify_cb(text, o["items"])["ok"]
        ]
        if len(hits) == 1:
            return {"posting": hits[0], "items": st["orders"][hits[0]]["items"], "src": src_of(st["orders"][hits[0]])}
        if len(hits) > 1:
            hs = self._hits_str(st, hits)
            multi = hs != ", ".join(hits)
            return {
                "error": f"ЦБ подходит сразу к нескольким заказам ({hs}), ответьте{' реплаем' if multi else ''} на сообщение нужного заказа"
            }

        forms: list[str] = []
        for c in cb_from_text(text):
            for f in cb_forms(c):
                if f not in forms:
                    forms.append(f)

        # Fallback: match against active (non-delivered, non-cancelled, non-FBS) Ozon & Yandex Market orders in CRM DB.
        if db is not None and board_rows:
            db_hits: list[dict] = []
            for r in board_rows:
                ch = r.get("channel")
                if ch not in ("Ozon", "Яндекс Маркет"):
                    continue
                if _row_is_closed(r) or r.get("fbs"):
                    continue
                pn = str(r.get("number") or "").strip()
                if not pn or (ch, pn) in excluded_keys:
                    continue
                st_o = st["orders"].get(pn)
                if st_o and (st_o.get("done") or st_o.get("cx") or st_o.get("fbs")):
                    continue
                items = r.get("items") or []
                if not items or not verify_cb(text, items)["ok"]:
                    continue
                existing_cb = cb_from_name(str(r.get("cb") or ""))
                if existing_cb:
                    existing_forms = set(cb_forms(existing_cb))
                    if forms and (existing_forms & set(forms)):
                        return {"dup": pn, "cb": existing_cb}
                    continue
                db_hits.append(r)
            trips = [r for r in db_hits if r.get("delivery") is True]
            pick = trips or db_hits
            uniq: dict[str, dict] = {}
            for r in pick:
                pn = str(r.get("number") or "").strip()
                if pn not in uniq:
                    uniq[pn] = r
            if len(uniq) == 1:
                r = next(iter(uniq.values()))
                pn = str(r.get("number") or "").strip()
                return {"posting": pn, "items": r["items"], "src": _src_for_board_row(r), "from_db": True}
            if len(uniq) > 1:
                hs = ", ".join(sorted(uniq.keys()))
                return {
                    "error": f"ЦБ подходит сразу к нескольким активным заказам ({hs}), ответьте реплаем на сообщение нужного заказа"
                }

        dups = [
            k for k, o in st["orders"].items()
            if o.get("done") and o.get("cb") in forms and verify_cb(text, o.get("items") or [])["ok"]
        ]
        if len(dups) == 1:
            return {"dup": dups[0], "cb": st["orders"][dups[0]]["cb"]}
        return {"error": "ЦБ не сошёлся ни с одним ждущим заказом (артикулы или упаковки не те), либо заказ уже в доставке"}

    def _cb_known(self, st: dict, cb: str) -> bool:
        forms = cb_forms(cb)
        return any(o.get("done") and o.get("cb") in forms for o in st["orders"].values())

    def _find_by_cb(self, db, st: dict, cb: str) -> dict | None:
        if not cb:
            return None
        forms = cb_forms(cb)
        ks = [k for k, o in st["orders"].items() if o.get("done") and o.get("cb") in forms]
        if len(ks) == 1:
            return {"posting": ks[0], "o": st["orders"][ks[0]]}
        if len(ks) > 1:
            return {"ambiguous": ks}
        rows = max_delivery.find_by_cb(db, forms)
        if len(rows) == 1:
            pn = rows[0]["number"]
            return {"posting": pn, "o": st["orders"].get(pn)}
        if len(rows) > 1:
            return {"ambiguous": [r["number"] for r in rows]}
        return None

    def _deliver(self, db, posting: str, cb: str, force: bool, doc: dict | None, src: str) -> dict:
        from api import courier_pool

        if courier_pool.enabled() and src not in ("ozon_almaly", "ym_remi"):
            return {"ok": False, "text": f"{posting}: кабинет не подключён к общей очереди."}
        src = src if src in SRC_CFG else SRC_DEFAULT
        p = self.market.get_order(src, posting)
        fbs_wh = fbs_warehouses_for(self.cfg, src)
        built = build_delivery_payload(p, cb, src, fbs_wh)
        parsed_items = posting_items(p)

        if built["excluded"]:
            if self.dry_run:
                return {"ok": True, "text": f"[проверка] {cb}: привязал бы ЦБ к FBS-заказу {posting} без курьера"}
            result = max_delivery.accept_cb(
                db,
                payload=built,
                pdf_bytes=doc["blob"] if doc else None,
                file_name=doc["name"] if doc else "",
                parsed_items=parsed_items,
                default_courier=self.cfg["MAX_DEFAULT_COURIER"],
            )
            if not result.get("ok"):
                return {"ok": False, "text": f"{posting}: накладная не принята. Проверьте номер и статус в CRM."}
            return {"ok": True, "text": f"ℹ️ {cb} привязан к заказу {posting} (FBS Ozon, курьеру не отправляю)."}

        if not force and is_pickup(p):
            return {
                "ok": False,
                "hold": True,
                "text": (
                    f"⚠️ {posting}: адрес — наш склад (Щитниково, 3ж), похоже на самовывоз. {cb} сверен, "
                    f"курьеру не отправил. Если это доставка — владелец пишет боту в личку: /send {posting}"
                ),
            }
        if built["missing"]:
            return {
                "ok": False,
                "text": f"⚠️ {posting}: нет данных — {', '.join(built['missing'])}. Курьеру не отправил.",
            }
        if self.dry_run:
            return {"ok": True, "text": f"[проверка] {cb}: передал бы заказ {posting} на сборку."}

        res = max_delivery.accept_cb(
            db,
            payload=built,
            pdf_bytes=doc["blob"] if doc else None,
            file_name=doc["name"] if doc else "",
            parsed_items=parsed_items,
            default_courier=self.cfg["MAX_DEFAULT_COURIER"],
        )
        if not res.get("ok") and res.get("conflict"):
            return {"ok": False, "text": f"⚠️ У {posting} в CRM уже {res['conflict']}, а пришёл {cb}. Ничего не менял."}
        if not res.get("ok"):
            return {"ok": False, "text": f"⚠️ Заказ {posting} не передан на сборку. Проверьте статус и накладную в CRM."}
        if res.get("already"):
            return {"ok": True, "text": f"ℹ️ {cb} / {posting} уже принят в CRM."}
        return {"ok": True, "text": f"✅ {cb} принят, заказ {posting}."}

    def _handle_change_text(self, st: dict, msg: dict) -> bool:
        b = msg.get("body") or {}
        text = str(b.get("text") or "")
        if not _RE_CHG_TEXT.search(text):
            return False
        cbs = cb_from_text(text)
        if len(cbs) != 1:
            return False
        cb = cbs[0]
        forms = cb_forms(cb)
        if not any(o.get("cb") in forms for o in st["orders"].values()):
            return False
        dm = _RE_CHG_DELTA.search(text)
        delta = (1 if dm.group(1) == "+" else -1) * int(dm.group(2)) if dm else None
        mid = b.get("mid") or ""
        if st["chg"].get(cb, {}).get("mid") == mid:
            return True
        st["chg"][cb] = {"at": self._now_ms(), "delta": delta, "mid": mid, "warned": False}
        return True

    def _check_change_reminders(self, st: dict):
        now = self._now_ms()
        for cb, c in list(st["chg"].items()):
            if not c or c.get("warned") or now - int(c.get("at") or 0) < CHG_WAIT_MIN * 60_000:
                continue
            c["warned"] = True
            d = "" if c.get("delta") is None else f" ({'+' if c['delta'] > 0 else ''}{c['delta']} уп)"
            self.max_api.notify(
                f"⏳ {cb}: в чате написали об изменении{d}, но нового файла ЦБ нет. В CRM пока без изменений. Пришлите исправленный PDF."
            )

    def _change_cb(self, db, st: dict, link: dict, cb: str, text: str, blob: bytes, file_name: str, via_reply: bool) -> str:
        posting = link["posting"]
        o = link.get("o") or {}
        src = src_of(o)
        channel = channel_of(src)
        chg = st["chg"].get(cb)
        old_items = o.get("cbItems") or o.get("items")

        if old_items and verify_cb(text, old_items)["ok"]:
            st["chg"].pop(cb, None)
            if chg:
                return f"ℹ️ {cb}: написали об изменении, но файл тот же, что принят ({items_total(old_items)} уп). Ничего не менял."
            return f"ℹ️ {cb} уже принят (заказ {posting}), повтор пропустил."

        parsed = parse_cb_items(text)
        if parsed.get("error"):
            return f"⚠️ {cb} (заказ {posting}): номер уже принят, а состав нового файла не разобрал ({parsed['error']}). Ничего не менял, проверьте вручную."

        rec = max_delivery.get_delivery(db, channel, posting)
        r_total = row_total(rec["packs"]) if rec else None
        old_total = items_total(old_items) if old_items else r_total
        diff = diff_items(old_items, parsed["items"], old_total)
        what = diff["head"] + (f" [{diff['detail']}]" if diff["detail"] else "")

        hint = ""
        if chg and chg.get("delta") is not None and diff["delta"] != chg["delta"]:
            cd, dd = chg["delta"], diff["delta"]
            hint = f" В тексте было {'+' if cd > 0 else ''}{cd} уп, в файле {'+' if dd > 0 else ''}{dd} уп: проверьте."
        market_label = "Маркета" if kind_of(src) == "ym" else "Ozon"
        ozon_note = (
            f" Отличается от заказа {market_label} (там {items_total(o['items'])} уп)."
            if (o.get("items") and not same_items(o["items"], parsed["items"]))
            else ""
        )

        if o.get("cx") or (rec and rec["status"] == "Отменён"):
            st["chg"].pop(cb, None)
            return f"⚠️ {cb}: пришло изменение ({what}), но заказ {posting} отменён. Ничего не менял. Юнус, что делать?"
        if rec and rec["status"] == "Доставлен":
            st["chg"].pop(cb, None)
            return f"⚠️ {cb}: пришло изменение ({what}), но заказ {posting} уже доставлен. В CRM ничего не менял — подтвердите, как поступить?{ozon_note}{hint}"
        if not rec:
            o["cbItems"] = parsed["items"]
            st["chg"].pop(cb, None)
            return f"ℹ️ {cb} изменён ({what}). Доставки по заказу {posting} в CRM нет.{ozon_note}{hint}"
        if r_total is not None and r_total != old_total and r_total != parsed["total"]:
            st["chg"].pop(cb, None)
            return f"⚠️ {cb}: пришло изменение ({what}), но в CRM по заказу {posting} сейчас {r_total} уп (ни как было, ни как стало). Ничего не менял. Юнус, подскажите, что верно.{ozon_note}{hint}"
        if self.dry_run:
            return f"[проверка] {cb}: обновил бы доставку в CRM ({what})"

        stamp = datetime.fromtimestamp(self._now_ms() / 1000, tz=MSK).strftime("%d.%m %H:%M")
        upd = max_delivery.update_cb(
            db,
            channel=channel,
            number=posting,
            cb=cb,
            pdf_bytes=blob,
            file_name=file_name,
            parsed_items=parsed["items"],
            diff_head=diff["head"],
            diff_detail=diff["detail"],
            stamp_text=stamp,
            source=src,
        )
        if upd["status"] == "delivered":
            st["chg"].pop(cb, None)
            return f"⚠️ {cb}: пришло изменение ({what}), но заказ {posting} уже доставлен. В CRM ничего не менял — подтвердите, как поступить?{ozon_note}{hint}"
        if upd["status"] != "updated":
            return f"⚠️ {cb} по заказу {posting} не изменён. Проверьте номер накладной и отгрузку в CRM."
        o["cbItems"] = parsed["items"]
        st["chg"].pop(cb, None)
        if upd.get("already_manual") and diff["delta"] != 0:
            return f"✅ {cb}: изменение ({what}) уже обновлено в CRM ({r_total} уп). Повторный пуш не отправлял.{ozon_note}{hint}"
        return f"✏️ {cb} изменён (заказ {posting}): {what}. В CRM обновлено.{ozon_note}{hint}"

    def handle_cb_message(self, db, st: dict, msg: dict, dm: str | None = None):
        body0 = msg.get("body") or {}
        mid = body0.get("mid")
        if not mid or mid in st["done"]:
            return
        src_body = self._source_body(msg)
        if not src_body:
            return
        att = self._pdf_attachment(src_body)
        if not att:
            return
        cb_name = cb_from_name(att["name"]) or (cb_from_text(src_body.get("text") or body0.get("text") or "")[:1] or [""])[0]
        link = msg.get("link") or {}
        to_order = link.get("type") == "reply" and link.get("message") and link["message"].get("mid") in st["mids"]
        if not cb_name and not to_order and not dm:
            return

        if not self.dry_run:
            st["done"][mid] = today_day(self._now_ms())
        try:
            who = None
            if link.get("type") == "reply" and link.get("message"):
                who = self._find_order_reply(st, msg)
                if who.get("error") and cb_name and self._cb_known(st, cb_name):
                    who = None
                elif who.get("error"):
                    self._say(dm, f"⚠️ {cb_name or att['name']}: {who['error']}. Курьеру не отправил.", mid)
                    return

            blob = self.max_api.download(att["url"])
            text = extract_text(blob)
            cb_early = cb_name or (cb_from_text(text)[:1] or [""])[0]
            linked = self._find_by_cb(db, st, cb_early) if cb_early else None
            if linked:
                if linked.get("ambiguous"):
                    self._say(dm, f"⚠️ {cb_early}: номер уже у нескольких заказов ({', '.join(linked['ambiguous'])}). Ничего не менял.", mid)
                    return
                st["pend"].pop(mid, None)
                reply = self._change_cb(db, st, linked, cb_early, text, blob, att["name"], bool(who))
                self._say(dm, reply, mid)
                return

            if not who:
                who = self._match_by_pdf(st, text, db=db)
                if who.get("error"):
                    is_uu = bool(re.match(r"^УУЦБ-", cb_name or cb_early or "", re.IGNORECASE))
                    as_reply = link.get("type") == "reply" and bool(link.get("message"))
                    if is_uu and not dm and not as_reply:
                        return
                    self._say(dm, f"⚠️ {cb_name or att['name']}: {who['error']}. Курьеру не отправил.", mid)
                    return
            if who.get("dup"):
                self._say(dm, f"ℹ️ {who['cb']} уже принят (заказ {who['dup']}), повтор пропустил.", mid)
                return

            posting = who["posting"]
            o = st["orders"].setdefault(posting, {"items": who["items"], "at": self._now_ms(), "src": who.get("src") or SRC_DEFAULT})
            if o.get("cx"):
                self._say(dm, f"⚠️ Заказ {posting} отменён, {cb_name or att['name']} не принят.", mid)
                return
            check = verify_cb(text, who["items"])
            cb = cb_name or (check["cbs"][0] if check["cbs"] else "")
            if cb_name and check["cbs"] and cb_name not in check["cbs"]:
                check["problems"].append(f"в файле {cb_name}, а внутри {', '.join(check['cbs'])}")
            if not cb:
                check["problems"].append("не нашёл номер ЦБ")
            if check["problems"]:
                self._say(
                    dm,
                    f"⚠️ {cb or att['name']} не сходится с заказом {posting}: {'; '.join(check['problems'])}. Курьеру не отправил. Пришлите верный ЦБ ответом на сообщение заказа.",
                    mid,
                )
                return

            o["cb"] = cb
            res = self._deliver(db, posting, cb, False, {"blob": blob, "name": att["name"]}, src_of(o))
            if not self.dry_run:
                if res["ok"]:
                    o["done"] = True
                    o.pop("hold", None)
                elif res.get("hold"):
                    o["hold"] = True
                st["pend"].pop(mid, None)

            # Group confirmation strictly without mentioning Rashad
            short_ok = f"✅ {cb} принят, заказ {posting}."
            ok_done = res["ok"] and res["text"].startswith("✅")
            self._say(dm, res["text"] if (dm or not ok_done) else short_ok, mid)
            if dm and ok_done:
                self.max_api.notify(short_ok)
        except Exception as err:
            n = int((st["pend"].get(mid) or {}).get("n") or 0) + 1
            LOG.error("CB error %s (try %d): %s", cb_name, n, mask(err))
            if not self.dry_run:
                if n < CB_TRIES:
                    st["pend"][mid] = {"m": msg, "dm": dm or "", "n": n}
                    st["done"].pop(mid, None)
                else:
                    st["pend"].pop(mid, None)
                    self._say(
                        dm,
                        f"⚠️ {cb_name or att['name']}: не получилось обработать ({mask(str(err)[:80])}). Курьеру не отправил, пришлите ЦБ ещё раз позже.",
                        mid,
                    )

    def handle_send_cmd(self, db, st: dict, user_id: str, text: str):
        owner = self.cfg.get("MAX_OWNER_ID", "").strip()
        say = lambda t: self.max_api.send({"user_id": user_id}, t)
        if not owner:
            say(f"Команда /send только для владельца. Задайте MAX_OWNER_ID={user_id}.")
            return
        if str(user_id) != owner:
            say("Команда /send только для владельца.")
            return
        m = _RE_SEND_CMD.search(text)
        if not m:
            say("Напишите: /send НОМЕР_ОТПРАВЛЕНИЯ")
            return
        posting = m.group(1)
        o = st["orders"].get(posting)
        if not o:
            say(f"Не знаю заказ {posting} (бот помнит заказы 30 дней).")
            return
        if o.get("cx"):
            say(f"Заказ {posting} отменён, не отправляю.")
            return
        if o.get("done"):
            say(f"Заказ {posting} уже в доставке.")
            return
        if not o.get("cb"):
            say(f"По заказу {posting} ещё нет принятого ЦБ.")
            return
        try:
            res = self._deliver(db, posting, o["cb"], True, None, src_of(o))
        except Exception as err:
            say(f"⚠️ Не вышло: {mask(str(err)[:100])}. Попробуйте позже.")
            return
        if res["ok"] and not self.dry_run:
            o["done"] = True
            o.pop("hold", None)
        say(res["text"])
        if res["ok"] and res["text"].startswith("✅"):
            self.max_api.notify(f"✅ {o['cb']} принят, заказ {posting}.")

    def poll_max(self, db, st: dict) -> int:
        marker = db_get_kv(db, "marker", "") or ""
        data = self.max_api.request(
            "GET",
            "/updates",
            {
                "marker": marker,
                "timeout": 0,
                "limit": 100,
                "types": "message_created,bot_added,bot_removed,bot_started",
            },
        )
        ups = data.get("updates") or []
        chat = self.cfg.get("MAX_CHAT_ID", "")
        me = str(db_get_kv(db, "bot_id", "") or "")

        for u in ups:
            utype = u.get("update_type")
            try:
                if utype == "bot_started" and (u.get("user") or {}).get("user_id"):
                    uid = str(u["user"]["user_id"])
                    self.max_api.send(
                        {"user_id": uid},
                        f"Здравствуйте! Ваш ID в Максе: {uid}. Пришлите сюда PDF с ЦБ (файл или пересланное сообщение), и бот сам найдёт заказ, сверит и передаст в доставку.",
                    )
                elif utype == "message_created" and u.get("message"):
                    m = u["message"]
                    rc = m.get("recipient") or {}
                    snd = m.get("sender") or {}
                    if snd.get("is_bot") or (me and str(snd.get("user_id")) == me):
                        continue
                    txt = str((m.get("body") or {}).get("text") or "")
                    if rc.get("chat_type") == "dialog":
                        uid = str(snd.get("user_id") or "")
                        if txt.startswith("/id"):
                            self.max_api.send({"user_id": uid}, f"Ваш ID в Максе: {uid}")
                        elif txt.lower().startswith("/send"):
                            self.handle_send_cmd(db, st, uid, txt)
                        elif self._source_body(m):
                            self.handle_cb_message(db, st, m, dm=uid)
                    elif chat and str(rc.get("chat_id")) == str(chat):
                        if not self._source_body(m):
                            self._handle_change_text(st, m)
                        self.handle_cb_message(db, st, m, dm=None)
            except Exception as err:
                LOG.error("Max update error (%s): %s", utype, mask(err))

        new_marker = data.get("marker")
        if new_marker is not None and not self.dry_run:
            db_set_kv(db, "marker", str(new_marker))
        return len(ups)

    def _with_fresh_delivering(self, st: dict, orders: list[dict], src: str) -> list[dict]:
        if kind_of(src) != "ozon":
            return orders
        now = self._now_ms()
        try:
            dl = self.market.list_delivering(src, now)
        except Exception as err:
            LOG.error("Ozon delivering %s error: %s", src, mask(err))
            return orders
        have = {p.get("posting_number") for p in orders if p.get("posting_number")}
        add = [
            p for p in dl
            if p.get("posting_number")
            and p["posting_number"] not in have
            and key_of(src, p["posting_number"]) not in st["seen"]
            and p["posting_number"] not in st["orders"]
            and fresh_delivering(p, now)
        ]
        return orders + add if add else orders

    def _post_new(self, db, st: dict, orders: list[dict], src: str) -> int:
        chat = self.cfg.get("MAX_CHAT_ID", "")
        td = today_day(self._now_ms())
        fresh = [p for p in orders if p.get("posting_number") and key_of(src, p["posting_number"]) not in st["seen"]]
        if not fresh or not chat:
            return 0
        offers = list(dict.fromkeys(x.get("offer_id") for p in fresh for x in (p.get("products") or []) if x.get("offer_id")))
        prices = self.market.get_prices_or_bids(src, offers)
        fbs_wh = fbs_warehouses_for(self.cfg, src)
        sent = 0
        for p in fresh:
            pn = p["posting_number"]
            full = p
            if kind_of(src) != "ym":
                try:
                    full = self.market.get_order(src, pn)
                except Exception:
                    pass
            text = order_text(full, prices, src, fbs_wh)
            mid = self.max_api.send({"chat_id": chat}, text)
            if self.dry_run:
                continue
            items = posting_items(full)
            addr_raw = str((((full.get("customer") or {}).get("address")) or {}).get("address_tail") or "").lower()
            addr = _RE_ADDR_NORM.sub(" ", addr_raw).strip()
            fp = f"{items_sig(items)}@{addr}" if addr else ""
            order_no = str(full.get("order_number") or "")
            dup = next(
                (
                    k for k, o in st["orders"].items()
                    if k != pn and src_of(o) == src and not o.get("cx")
                    and fp and o.get("fp") == fp
                    and (not order_no or o.get("on") != order_no)
                    and self._now_ms() - int(o.get("at") or 0) < 3 * DAY_MS
                ),
                "",
            )
            st["seen"][key_of(src, pn)] = td
            st["orders"][pn] = {
                "mid": mid,
                "items": items,
                "at": self._now_ms(),
                "fbs": is_fbs(full, src, fbs_wh),
                "fp": fp,
                "on": order_no,
                "src": src,
            }
            if mid:
                st["mids"][mid] = pn
            sent += 1
            save_state(db, st, self._now_ms())
            if dup:
                st["orders"][pn]["dup"] = dup
                try:
                    self.max_api.send(
                        {"chat_id": chat},
                        f"⚠️ Похоже на дубль заказа {dup}: тот же состав и адрес. Проверьте, не одна ли это покупка.",
                        mid,
                    )
                except Exception:
                    pass
        return sent

    def _watch_changes(self, db, st: dict, orders: list[dict], src: str) -> int:
        chat = self.cfg.get("MAX_CHAT_ID", "")
        n = 0
        for p in orders:
            pn = p.get("posting_number")
            o = st["orders"].get(pn)
            if not o or o.get("cx") or src_of(o) != src:
                continue
            now_items = posting_items(p)
            if not now_items or not o.get("items"):
                continue
            if items_sig(now_items) != items_sig(o["items"]):
                rec = max_delivery.get_delivery(db, channel_of(src), pn)
                cb = o.get("cb") or (rec["cb"] if rec else "") or "ЦБ не найден"
                ev = {"posting": pn, "was": o["items"], "now": now_items, "src": src}
                if chat:
                    self.max_api.send({"chat_id": chat}, change_text(ev, cb, bool(o.get("done"))), o.get("mid"))
                if not self.dry_run:
                    o["items"] = now_items
                    n += 1
                    save_state(db, st, self._now_ms())
        return n

    def _watch_cancels(self, db, st: dict, src: str) -> int:
        chat = self.cfg.get("MAX_CHAT_ID", "")
        td = today_day(self._now_ms())
        first = not (st.get("cxinit") if src == SRC_DEFAULT else st["init"].get(f"{src}:cx"))
        cancelled = self.market.list_cancelled(src, self._now_ms())
        n = 0
        for p in cancelled:
            pn = p.get("posting_number")
            if not pn or key_of(src, pn) in st["cx"]:
                continue
            o = st["orders"].get(pn)
            if o and o.get("cx"):
                continue
            rec = max_delivery.get_delivery(db, channel_of(src), pn)
            if not o and not rec and key_of(src, pn) not in st["seen"]:
                continue
            silent = not o and ((rec and rec["status"] == "Отменён") or (first and not (rec and rec["status"] != "Отменён")))
            if silent:
                if not self.dry_run:
                    st["cx"][key_of(src, pn)] = td
                continue
            if n >= MAX_EVENTS or not chat:
                continue
            cb = (o or {}).get("cb") or (rec["cb"] if rec else "") or "ЦБ не найден"
            reason = str(((p.get("cancellation") or {}).get("cancel_reason")) or "").strip()
            note = ""
            if rec:
                if rec["status"] == "Доставлен":
                    note = "⚠️ Уже доставлен, проверьте возврат."
                elif rec["status"] == "Отменён":
                    note = "В CRM уже «Отменён»."
                elif self.dry_run:
                    note = "[проверка] В CRM отмечено «Отменён»."
                else:
                    cres = max_delivery.cancel_order(db, channel=channel_of(src), number=pn, cb=cb, reason=reason)
                    if cres["status"] == "delivered":
                        note = "⚠️ Уже доставлен, проверьте возврат."
                    else:
                        note = "В CRM отмечено «Отменён»."
            elif not self.dry_run:
                max_delivery.cancel_order(db, channel=channel_of(src), number=pn, cb=cb, reason=reason)

            self.max_api.send({"chat_id": chat}, cancel_text({"posting": pn, "p": p, "src": src}, cb, note), (o or {}).get("mid"))
            if not self.dry_run:
                st["cx"][key_of(src, pn)] = td
                if o:
                    o["cx"] = td
                n += 1
                save_state(db, st, self._now_ms())
        if not self.dry_run:
            if src == SRC_DEFAULT:
                st["cxinit"] = td
            else:
                st["init"][f"{src}:cx"] = td
        return n

    def _watch_returns(self, db, st: dict, src: str) -> int:
        chat = self.cfg.get("MAX_CHAT_ID", "")
        now = self._now_ms()
        td = today_day(now)
        first = not (st.get("rinit") if src == SRC_DEFAULT else st["init"].get(f"{src}:r"))
        rets, errors = self.market.list_returns(src, now)
        by_pn: dict[str, list[dict]] = {}
        order_pns: list[str] = []
        for x in rets:
            pn = x.get("posting")
            if not pn or x["key"] in st["rets"]:
                continue
            rec = max_delivery.get_delivery(db, channel_of(src), pn)
            if pn not in st["orders"] and key_of(src, pn) not in st["seen"] and not rec:
                continue
            if first and pn not in st["orders"] and not (x.get("created") and now - x["created"] < 2 * DAY_MS):
                if not self.dry_run:
                    st["rets"][x["key"]] = td
                continue
            if pn not in by_pn:
                by_pn[pn] = []
                order_pns.append(pn)
            by_pn[pn].append(x)

        n = 0
        for pn in order_pns:
            if n >= MAX_EVENTS or not chat:
                break
            o = st["orders"].get(pn)
            rec = max_delivery.get_delivery(db, channel_of(src), pn)
            cb = (o or {}).get("cb") or (rec["cb"] if rec else "") or "ЦБ не найден"
            lst = by_pn[pn]
            ev = {"posting": pn, "list": lst, "cb": cb, "src": src}
            self.max_api.send({"chat_id": chat}, return_text(ev), (o or {}).get("mid"))
            if not self.dry_run:
                partial = any(x.get("partial") for x in lst)
                max_delivery.record_return(
                    db,
                    channel=channel_of(src),
                    number=pn,
                    partial=partial,
                    reason="; ".join(x.get("reason") or "" for x in lst if x.get("reason")),
                )
                for x in lst:
                    st["rets"][x["key"]] = td
                n += 1
                save_state(db, st, now)
        if not self.dry_run and not errors:
            if src == SRC_DEFAULT:
                st["rinit"] = td
            else:
                st["init"][f"{src}:r"] = td
        return n

    def poll_markets(self, db, st: dict) -> int:
        sent = 0
        now = self._now_ms()
        td = today_day(now)
        for src in enabled_sources(self.cfg):
            try:
                orders = self.market.list_orders(src, now)
            except Exception as err:
                LOG.error("Market list %s failed: %s", src, mask(err))
                continue
            if src != SRC_DEFAULT and src not in st["prime"]:
                if not self.dry_run:
                    for p in orders:
                        if p.get("posting_number"):
                            st["seen"][key_of(src, p["posting_number"])] = td
                    st["prime"][src] = td
            try:
                sent += self._post_new(db, st, self._with_fresh_delivering(st, orders, src), src)
            except Exception as err:
                LOG.error("Post new %s failed: %s", src, mask(err))
            for fn in (
                lambda: self._watch_changes(db, st, orders, src),
                lambda: self._watch_cancels(db, st, src),
                lambda: self._watch_returns(db, st, src),
            ):
                try:
                    fn()
                except Exception as err:
                    LOG.error("Watch %s failed: %s", src, mask(err))
        return sent

    def tick(self, db, *, force_markets: bool = False) -> dict:
        """Run one worker tick under PostgreSQL advisory lock."""
        max_delivery.initialize(db)
        got = db.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_ID,)).fetchone()["ok"]
        if not got:
            return {"skipped": True}
        try:
            st = load_state(db)
            # Retry pending CBs
            for mid, x in list(st["pend"].items()):
                if x and x.get("m"):
                    self.handle_cb_message(db, st, x["m"], dm=x.get("dm") or None)
                else:
                    st["pend"].pop(mid, None)

            ups = 0
            try:
                ups = self.poll_max(db, st)
            except Exception as err:
                LOG.error("poll_max error: %s", mask(err))

            self._check_change_reminders(st)

            every_ms = int(self.cfg.get("MAX_MARKET_EVERY_MIN") or 5) * 60_000
            last_ms = int(db_get_kv(db, "ozon_at", 0) or 0)
            now = self._now_ms()
            posted = 0
            if force_markets or (now - last_ms >= every_ms - 20_000):
                if not self.dry_run:
                    db_set_kv(db, "ozon_at", now)
                posted = self.poll_markets(db, st)

            if not self.dry_run:
                save_state(db, st, now)
            return {"ok": True, "updates": ups, "posted": posted, "dry_run": self.dry_run}
        finally:
            db.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))


def _touch_heartbeat():
    try:
        if DEFAULT_STATE_DIR.is_dir():
            (DEFAULT_STATE_DIR / "heartbeat").touch()
    except OSError:
        pass


def main(argv: list[str] | None = None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Almaly CRM MaxBot worker")
    parser.add_argument("--once", action="store_true", help="Run a single tick and exit")
    parser.add_argument("--force-markets", action="store_true", help="Force marketplace poll on --once")
    parser.add_argument("--import-state", metavar="FILE", help="Import GAS state JSON into PostgreSQL")
    parser.add_argument("--status", action="store_true", help="Print worker state counts from PostgreSQL")
    args = parser.parse_args(argv)

    os.umask(0o077)
    cfg = load_config()

    if args.import_state:
        raw = json.loads(Path(args.import_state).read_text(encoding="utf-8"))
        with connect() as db:
            with db.transaction():
                stats = import_gas_state(db, raw)
        print(json.dumps({"imported": True, **stats}, ensure_ascii=False))
        return

    if args.status:
        with connect() as db:
            st = load_state(db)
            marker = db_get_kv(db, "marker", "")
        print(json.dumps({
            "dry_run": is_dry_run(cfg),
            "sources": enabled_sources(cfg),
            "marker": bool(marker),
            "orders": len(st["orders"]),
            "mids": len(st["mids"]),
            "seen": len(st["seen"]),
            "done": len(st["done"]),
            "cx": len(st["cx"]),
            "rets": len(st["rets"]),
            "pend": len(st["pend"]),
        }, ensure_ascii=False))
        return

    worker = MaxBotWorker(cfg)
    if args.once:
        with connect() as db:
            res = worker.tick(db, force_markets=args.force_markets)
        _touch_heartbeat()
        print(json.dumps(res, ensure_ascii=False))
        return

    poll_sec = max(15, int(cfg.get("MAX_POLL_SEC") or 60))
    LOG.info("MaxBot worker started (dry_run=%s, sources=%s, poll=%ss)", worker.dry_run, enabled_sources(cfg), poll_sec)
    while True:
        try:
            with connect() as db:
                res = worker.tick(db)
            if res.get("updates") or res.get("posted"):
                LOG.info("tick: %s", json.dumps(res, ensure_ascii=False))
        except Exception as err:
            LOG.error("worker loop error: %s", mask(err))
        _touch_heartbeat()
        time.sleep(poll_sec)


if __name__ == "__main__":
    main()
