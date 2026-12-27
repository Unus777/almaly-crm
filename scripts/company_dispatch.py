"""Render Delivery's manager board with data supplied by the signed-in company UI.

Extract only presentation and pure functions. The legacy boot sequence reads
credentials and synchronises real orders, so never serve it in company mode.
"""

import re
from pathlib import Path


def _part(source: str, pattern: str) -> str:
    match = re.search(pattern, source, flags=re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError(
            f"Delivery template changed. Check dispatch integration: {pattern}"
        )
    return match.group()


def _functions(source: str, *names: str) -> str:
    return "\n".join(_part(source, rf"^function {name}\(.*?^\}}") for name in names)


def page(root: Path) -> str:
    manager = (root / "index.html").read_text(encoding="utf-8")
    config = (root / "config.js").read_text(encoding="utf-8")
    fbs = (root / "fbs.js").read_text(encoding="utf-8")
    native = "\n".join(
        [
            _part(manager, r"^const e = [^\n]+"),
            _part(manager, r"^const OTABS = .*?^const WD = [^\n]+"),
            _functions(
                manager, "dayTitle", "archivePeriod", "cardHeader", "cardFooter"
            ),
            _part(config, r"^const ICONS = \{.*?^\};\nconst ic = [^\n]+"),
            _functions(config, "mskDay", "orderMatcher"),
            _part(
                fbs,
                r"^const FBS_WAREHOUSE_ID = [^\n]+\nconst FBS_WAREHOUSE_NAME = [^\n]+",
            ),
            _functions(
                fbs,
                "isAlmalyFbs",
                "isOzonEarlyWork",
                "ozonConfirmsHandover",
                "orderTab",
            ),
        ]
    )
    head = _part(manager, r'<div class="o-head" id="ohead">.*?</form>\s*</div>')
    head = head.replace('role="search" hidden', 'role="search"')
    if re.search(
        r"localStorage|fetch\(|sheetApi|SCRIPT_URL|serviceWorker|</?script|https?://",
        native + head,
        re.IGNORECASE,
    ):
        raise ValueError("Unexpected external dependency in Delivery manager template")
    return f"""<!doctype html>
<html lang="ru" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self'; img-src data:; form-action 'none'; base-uri 'none'">
<title>Алмалы · Доставки по дням</title>
<link rel="stylesheet" href="/dispatch/style.css">
<link rel="stylesheet" href="/dispatch/manager.css">
<link rel="stylesheet" href="/company/dispatch.css">
</head>
<body class="mgr company" data-view="orders">
<main>
{head}
<div class="dispatch-tools">
  <select id="dispatchSource" aria-label="Источник заказа"></select>
  <select id="dispatchCourier" aria-label="Курьер"></select>
  <button id="dispatchMap" type="button" class="m-btn tint"><span data-ic="map"></span>Карта</button>
  <button id="dispatchClear" type="button" class="m-btn ghost" hidden>Сбросить</button>
</div>
<div id="orders" class="o-list" aria-live="polite"></div>
</main>
<script>{native}</script>
<script src="/dispatch/days.js"></script>
<script src="/company/dispatch.js"></script>
</body></html>"""
