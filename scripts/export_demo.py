#!/usr/bin/env python3
"""Export the running application's presentation data into a standalone HTML demo."""

import argparse
import base64
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import requests
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "ui" / "web"
ACTIVITY_LIMIT = 1_000
DECISION_PAGE_SIZE = 100
RELATIVE_IMPORT = re.compile(r"(?m)^(import\s+(?:[\w*$,\s{}]+?\s+from\s+)?)(['\"])(\.[^'\"\n]+)\2")


def _complete_trade_history(detail: dict, transactions: list[dict]) -> None:
    trades = [row for row in transactions if row["username"] == detail["username"]]
    detail["trades"] = [
        {
            "action": row["transaction_type"],
            "ticker": row["ticker"],
            "quantity": row["quantity"],
            "price": row["price_per_share"],
            "total": row["total_value"],
            "reasoning": row.get("llm_reasoning"),
            "time": row["executed_at"],
        }
        for row in trades
    ]
    buys = [row for row in trades if row["transaction_type"] == "BUY"]
    sells = [row for row in trades if row["transaction_type"] == "SELL"]
    closed = [row for row in sells if row.get("realized_pnl") is not None]
    bought = sum(row["total_value"] for row in buys)
    detail["stats"].update(
        total_trades=sum(row["transaction_type"] != "SIMULATION_REFUND" for row in trades),
        buys=len(buys),
        sells=len(sells),
        total_bought=round(bought, 2),
        total_sold=round(sum(row["total_value"] for row in sells), 2),
        win_rate=round(sum(row["realized_pnl"] > 0 for row in closed) / len(closed) * 100, 1) if closed else 0,
        avg_trade_size=round(bought / len(buys), 2) if buys else 0,
        largest_trade=max(
            (row["total_value"] for row in trades if row["transaction_type"] != "SIMULATION_REFUND"), default=0
        ),
    )


def capture_snapshot(read_json: Callable[[str], object], *, captured_at: str | None = None) -> dict:
    captured_at = captured_at or datetime.now(UTC).isoformat()
    leaderboard = read_json("/api/leaderboard")
    history = read_json("/api/portfolio-history")
    transactions = read_json(f"/api/transactions?limit={ACTIVITY_LIMIT}")
    activity_limited = len(transactions) == ACTIVITY_LIMIT
    details = {}
    decisions = {}
    for row in leaderboard:
        username = row["username"]
        encoded = quote(username, safe="")
        detail = read_json(f"/api/agent-detail/{encoded}")
        detail["portfolio"].update({key: value for key, value in row.items() if key in detail["portfolio"]})
        if not activity_limited:
            _complete_trade_history(detail, transactions)
        detail["pnl_history"] = [
            {"time": point["time"], "pnl": point["pnl"], "pnl_pct": point["pnl_percent"]}
            for point in history["history"].get(str(row["user_id"]), [])
        ]
        details[username] = detail
        if row["user_type"] != "llm_agent":
            continue
        items = []
        before_id = None
        while True:
            params = {"limit": DECISION_PAGE_SIZE}
            if before_id is not None:
                params["before_id"] = before_id
            page = read_json(f"/api/agents/{encoded}/decisions?{urlencode(params)}")
            ids = [item["id"] for item in page]
            if ids != sorted(set(ids), reverse=True) or (ids and before_id is not None and max(ids) >= before_id):
                raise ValueError(f"Invalid decision pagination for {username}; export aborted.")
            items.extend(page)
            if len(page) < DECISION_PAGE_SIZE:
                break
            before_id = page[-1]["id"]
        decisions[username] = items

    accounts = read_json("/api/reports/accounts")
    current_month = captured_at[:7]
    months = {current_month}
    months.update(point["time"][:7] for points in history["history"].values() for point in points)
    months.update(row["executed_at"][:7] for row in transactions)
    months = sorted(month for month in months if month <= current_month)
    reports = {
        str(account["user_id"]): {
            month: read_json(f"/api/reports/monthly?{urlencode({'user_id': account['user_id'], 'month': month})}")
            for month in months
        }
        for account in accounts
    }
    return {
        "version": 1,
        "captured_at": captured_at,
        "leaderboard": leaderboard,
        "portfolio_history": history,
        "transactions": transactions,
        "details": details,
        "decisions": decisions,
        "report_accounts": accounts,
        "report_months": months,
        "reports": reports,
        "activity_limited": activity_limited,
    }


def _data_url(content: str, media_type: str) -> str:
    return f"data:{media_type};base64," + base64.b64encode(content.encode()).decode("ascii")


def _module_imports(snapshot: dict, web_dir: Path) -> dict[str, str]:
    assets = (web_dir / "assets").resolve()
    imports = {}
    snapshot_path = assets / "snapshot.js"

    def visit(path: Path) -> str:
        path = path.resolve()
        module_id = "upt/" + path.relative_to(assets).as_posix()
        if module_id in imports:
            return module_id
        imports[module_id] = ""
        source = (
            "export const snapshot = " + json.dumps(snapshot, ensure_ascii=True, allow_nan=False) + ";"
            if path == snapshot_path
            else path.read_text(encoding="utf-8")
        )

        def replace_import(match: re.Match) -> str:
            dependency = visit(path.parent / match[3])
            return f"{match[1]}{match[2]}{dependency}{match[2]}"

        source = RELATIVE_IMPORT.sub(replace_import, source)
        imports[module_id] = _data_url(source, "text/javascript")
        return module_id

    visit(assets / "demo.js")
    return imports


def build_demo_html(snapshot: dict, *, web_dir: Path = WEB_DIR) -> str:
    soup = BeautifulSoup((web_dir / "index.html").read_text(encoding="utf-8"), "html.parser")
    soup.title.string = "Taaveti UPT — Offline demo"
    for script in soup.find_all("script"):
        script.decompose()
    for selector in (
        "#nav-markets, #nav-add, #nav-instruments, #view-markets, #automation-panel, "
        "#agent-overlay, #agent-modal, #instrument-overlay, #instrument-modal, "
        "#trade-confirm-overlay, #trade-confirm-modal, #tab-btn-trade"
    ).split(", "):
        for element in soup.select(selector):
            element.decompose()
    stylesheet = soup.select_one('link[rel="stylesheet"]')
    style = soup.new_tag("style")
    style.string = (
        (web_dir / "assets" / "app.css").read_text(encoding="utf-8")
        + "\n"
        + (
            ".snapshot-banner { padding: 12px 20px; background: #fff8c5; color: #1f2328; border-bottom: 1px solid #d4a72c; }\n"
            ".snapshot-banner p { margin: 4px 0; font-size: 13px; }\n"
        )
    )
    stylesheet.replace_with(style)
    soup.select_one('link[rel="icon"]')["href"] = _data_url(
        (web_dir / "favicon.svg").read_text(encoding="utf-8"), "image/svg+xml"
    )
    csp = soup.new_tag("meta")
    csp["http-equiv"] = "Content-Security-Policy"
    csp["content"] = (
        "default-src 'none'; script-src 'unsafe-inline' data:; style-src 'unsafe-inline'; "
        "img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'"
    )
    soup.head.insert(1, csp)
    controls = soup.select_one(".report-controls")
    controls.clear()
    controls.append(
        BeautifulSoup(
            '<label for="report-account">Account</label>'
            '<select id="report-account" data-change-action="saved-report"></select>'
            '<label for="report-month">Saved month</label>'
            '<select id="report-month" data-change-action="saved-report"></select>',
            "html.parser",
        )
    )
    banner = soup.new_tag("section", attrs={"class": "snapshot-banner", "aria-label": "Snapshot information"})
    title = soup.new_tag("strong")
    title.string = "Read-only offline demo"
    banner.append(title)
    info = soup.new_tag("p")
    info.string = (
        f"Captured {snapshot['captured_at']} · {len(snapshot['leaderboard'])} portfolios · "
        f"{len(snapshot['transactions'])} activity records · "
        "No live prices, trading, AI execution, or server connection."
    )
    banner.append(info)
    if snapshot["activity_limited"]:
        warning = soup.new_tag("p")
        warning.string = (
            "Activity is limited to the latest 1,000 records; player trade histories show the latest 100 trades."
        )
        banner.append(warning)
    soup.select_one("header").insert_after(banner)
    soup.select_one("#view-activity .section-title").string = "Saved activity across all players"
    for name in ("chart.umd.min.js", "hammer.min.js", "chartjs-plugin-zoom.min.js"):
        script = soup.new_tag("script")
        script.string = re.sub(
            r"</script", r"<\\/script", (web_dir / "assets" / "vendor" / name).read_text(encoding="utf-8"), flags=re.I
        )
        soup.body.append(script)
    importmap = soup.new_tag("script", type="importmap")
    importmap.string = json.dumps({"imports": _module_imports(snapshot, web_dir)}, ensure_ascii=True)
    soup.body.append(importmap)
    entry = soup.new_tag("script", type="module")
    entry.string = 'import "upt/demo.js";'
    soup.body.append(entry)
    fallback = soup.new_tag("noscript")
    fallback.string = "Enable JavaScript in a current browser to view this offline demo."
    soup.body.append(fallback)
    return str(soup) + "\n"


def export_demo(output: Path, *, source_url: str = "http://127.0.0.1:8080") -> dict:
    if output.resolve() == PROJECT_ROOT:
        raise ValueError("Choose a separate output folder, not the project root.")
    readme = output / "README.md"
    if readme.exists() and not readme.read_text(encoding="utf-8").startswith("# Taaveti UPT — Offline demo\n"):
        raise ValueError("The output folder contains an unrelated README.md; choose a separate folder.")
    url = urlsplit(source_url)
    if (
        url.scheme not in {"http", "https"}
        or not url.netloc
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Source URL must be an HTTP(S) server address without credentials, query, or fragment.")
    with requests.Session() as session:

        def read_json(path: str) -> object:
            response = session.get(source_url.rstrip("/") + path, timeout=60, allow_redirects=False)
            if response.is_redirect:
                raise ValueError(f"Unexpected redirect while capturing {path}.")
            response.raise_for_status()
            return response.json()

        snapshot = capture_snapshot(read_json)
    html = build_demo_html(snapshot)
    output.mkdir(parents=True, exist_ok=True)
    temporary = output / "index.html.tmp"
    temporary.write_text(html, encoding="utf-8")
    temporary.replace(output / "index.html")
    (output / "README.md").write_text(
        "# Taaveti UPT — Offline demo\n\n"
        "Open **index.html** in a current Chrome, Edge, Firefox, or Safari browser. "
        "No server, database, installation, or internet connection is required.\n\n"
        "Share this folder, zip it, or send index.html alone. It contains all required assets and data. "
        "You can also serve it from a static website.\n\n"
        f"Captured: {snapshot['captured_at']}\n\n"
        "Includes the leaderboard, interactive history charts, portfolios, trade history, "
        "saved AI decisions, and monthly reports. Tickers open saved holdings and activity, not live market data. "
        "Monthly reports only cover the months included in the snapshot; custom ranges and AI generation are unavailable.\n\n"
        "This is read-only. Prices and chart endpoints remain frozen at capture time. "
        "Browser network access is blocked by the page's Content Security Policy.\n\n"
        "**Before sharing:** this file exposes the included account names, holdings, strategies, "
        "persona prompts, and trade/AI explanations. It does not include the database, .env, or credentials. "
        "Review the demo before publishing it publicly.\n\n"
        + (
            "Activity was capped at the latest 1,000 records; per-player trade history is capped at 100.\n\n"
            if snapshot["activity_limited"]
            else "The complete available trade ledger was captured (fewer than 1,000 records).\n\n"
        )
        + "To refresh, run `.venv/bin/python scripts/export_demo.py` from the project while the app is running. "
        "Avoid exporting while trades or an AI decision batch are running: capture uses sequential read requests, "
        "not a transactional database snapshot.\n",
        encoding="utf-8",
    )
    return snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=PROJECT_ROOT / "demo", help="Shareable output folder (default: demo/)"
    )
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Running application's base URL")
    args = parser.parse_args()
    try:
        snapshot = export_demo(args.output, source_url=args.url)
    except (requests.RequestException, ValueError, OSError) as error:
        parser.exit(1, f"Export failed: {error}\n")
    print(
        f"Saved {args.output / 'index.html'} ({len(snapshot['leaderboard'])} portfolios, "
        f"{len(snapshot['transactions'])} activity records). Share the folder or index.html alone."
    )


if __name__ == "__main__":
    main()
