"""Standalone export tests run without the app, its database, or network access."""

import base64
import copy
import json
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from bs4 import BeautifulSoup

from scripts.export_demo import build_demo_html, capture_snapshot, export_demo

CAPTURED_AT = "2026-10-12T14:00:00+00:00"


@pytest.fixture
def source():
    calls = []
    leaderboard = [
        {
            "user_id": index,
            "username": username,
            "display_name": username.title(),
            "user_type": user_type,
            "decision_architecture": "single_model",
            "rank": index,
            "total_value": 10_250,
            "holdings_value": 2_250,
            "cash_balance": 8_000,
            "pnl_percent": 2.5,
        }
        for index, (username, user_type) in enumerate([("alpha", "llm_agent"), ("taavet", "human")], 1)
    ]
    history = {
        "history": {
            str(row["user_id"]): [
                {"time": "2026-09-01T14:00:00+00:00", "value": 10_000, "pnl": 0, "pnl_percent": 0},
                {"time": "2026-10-01T14:00:00+00:00", "value": 10_100, "pnl": 100, "pnl_percent": 1},
            ]
            for row in leaderboard
        },
        "users": {str(row["user_id"]): row["display_name"] for row in leaderboard},
        "market_closed_intervals": [],
    }
    transactions = [
        {
            "id": index,
            "username": "alpha",
            "ticker": "AAPL",
            "transaction_type": "BUY",
            "quantity": 1,
            "price_per_share": 200,
            "total_value": 200,
            "realized_pnl": None,
            "executed_at": "2026-09-01T14:00:00+00:00",
            "llm_reasoning": "A saved trade explanation.",
        }
        for index in range(120, 0, -1)
    ]
    decisions = [
        {
            "id": index,
            "time": CAPTURED_AT,
            "decision": "HOLD",
            "ticker": "AAPL",
            "execution_status": "hold",
            "reasoning": f"Saved decision {index}",
            "model_name": "saved-model",
        }
        for index in range(120, 0, -1)
    ]

    def detail(username):
        row = next(row for row in leaderboard if row["username"] == username)
        return {
            **row,
            "strategy": {
                "label": "Balanced investor",
                "summary": '</script><script>window.injected = true</script> from "./private.js"',
                "config": {},
            },
            "portfolio": {
                **row,
                "realized_pnl": 0,
                "holdings_count": 1,
                "holdings": [
                    {
                        "ticker": "AAPL",
                        "quantity": 10,
                        "average_cost": 200,
                        "current_price": 225,
                        "market_value": 2_250,
                        "pnl": 250,
                        "pnl_percent": 12.5,
                        "opened_at": "2026-09-01T14:00:00+00:00",
                    }
                ],
            },
            "trades": [],
            "sectors": {"Technology": 2_250},
            "stats": {"dividend_income": 0, "total_trades": 0, "win_rate": 0, "largest_trade": 0},
            "pnl_history": [],
            "committee_steps": [],
        }

    accounts = [
        {"user_id": row["user_id"], "display_name": row["display_name"], "is_benchmark": False} for row in leaderboard
    ]

    def read_json(path):
        calls.append(path)
        url = urlsplit(path)
        params = parse_qs(url.query)
        if url.path == "/api/leaderboard":
            return copy.deepcopy(leaderboard)
        if url.path == "/api/portfolio-history":
            return copy.deepcopy(history)
        if url.path == "/api/transactions":
            return copy.deepcopy(transactions)
        if url.path.startswith("/api/agent-detail/"):
            return detail(unquote(url.path.rsplit("/", 1)[1]))
        if url.path.endswith("/decisions"):
            before_id = int(params.get("before_id", [121])[0])
            return copy.deepcopy([item for item in decisions if item["id"] < before_id][:100])
        if url.path == "/api/reports/accounts":
            return accounts
        if url.path == "/api/reports/monthly":
            account = next(account for account in accounts if account["user_id"] == int(params["user_id"][0]))
            return {
                "account": {**account, "user_type": "llm_agent"},
                "period": {"start": params["month"][0] + "-01", "end": params["month"][0] + "-28"},
                "has_data": True,
                "strategy": None,
                "findings": [],
                "trade_verdicts": [],
                "value": {
                    "start": 10_000,
                    "end": 10_250,
                    "change": 250,
                    "change_percent": 2.5,
                    "high": 10_250,
                    "low": 10_000,
                },
                "pnl": {"total_change": 250, "realized": 0, "unrealized_change": 250, "dividends": 0, "fees": 0},
                "trading": {
                    "total_trades": 120,
                    "buys": 120,
                    "sells": 0,
                    "turnover_percent": 20,
                    "win_rate": None,
                    "avg_win": None,
                    "avg_loss": None,
                    "best_trade": None,
                    "worst_trade": None,
                },
                "risk": {"max_drawdown_percent": 0, "best_day": None, "worst_day": None},
                "cash": {"end": 8_000, "avg_percent": 80, "min": 8_000},
                "benchmarks": [],
                "per_ticker": [],
                "equity_curve": [{"time": CAPTURED_AT, "value": 10_250}],
            }
        raise AssertionError(f"Unexpected request: {path}")

    return read_json, calls


def test_capture_preserves_full_trade_history_and_paginates_decisions(source):
    read_json, calls = source
    snapshot = capture_snapshot(read_json, captured_at=CAPTURED_AT)
    assert snapshot["captured_at"] == CAPTURED_AT
    assert len(snapshot["decisions"]["alpha"]) == 120
    assert snapshot["decisions"]["alpha"][-1]["id"] == 1
    assert "/api/agents/alpha/decisions?limit=100&before_id=21" in calls
    assert len(snapshot["details"]["alpha"]["trades"]) == 120
    assert snapshot["details"]["alpha"]["stats"]["total_trades"] == 120
    assert snapshot["details"]["alpha"]["stats"]["total_bought"] == 24_000
    assert snapshot["details"]["taavet"]["trades"] == []
    assert snapshot["details"]["alpha"]["pnl_history"][-1]["pnl_pct"] == 1
    assert snapshot["report_months"] == ["2026-09", "2026-10"]
    assert len(snapshot["reports"]["1"]) == 2
    assert all("analysis" not in path for path in calls)
    assert not snapshot["activity_limited"]


def test_invalid_decision_pagination_aborts(source):
    read_json, _ = source

    def invalid(path):
        if "before_id" in path:
            return [{"id": 120}]
        return read_json(path)

    with pytest.raises(ValueError, match="Invalid decision pagination"):
        capture_snapshot(invalid, captured_at=CAPTURED_AT)


def test_truncated_activity_is_explicit_and_keeps_original_player_history(source):
    read_json, _ = source

    def limited(path):
        if path.startswith("/api/transactions"):
            return read_json(path)[:1] * 1_000
        return read_json(path)

    snapshot = capture_snapshot(limited, captured_at=CAPTURED_AT)
    assert snapshot["activity_limited"]
    assert snapshot["details"]["alpha"]["trades"] == []
    assert "latest 1,000 records" in build_demo_html(snapshot)


def test_html_embeds_assets_safely_and_removes_server_controls(source):
    snapshot = capture_snapshot(source[0], captured_at=CAPTURED_AT)
    html = build_demo_html(snapshot)
    soup = BeautifulSoup(html, "html.parser")
    assert not soup.select("script[src], link[rel=stylesheet], #nav-add, #nav-markets, #automation-panel, #agent-modal")
    assert not soup.select("#tab-btn-trade, #trade-confirm-modal, #instrument-modal")
    assert soup.select_one('meta[http-equiv="Content-Security-Policy"]')["content"].find("connect-src 'none'") >= 0
    imports = json.loads(soup.select_one('script[type="importmap"]').string)["imports"]
    assert "upt/demo.js" in imports
    assert "upt/modules/market-time.js" in imports
    sources = {key: base64.b64decode(url.split(",", 1)[1]).decode() for key, url in imports.items()}
    assert all(
        'from "./' not in text and "from './" not in text for key, text in sources.items() if key != "upt/snapshot.js"
    )
    assert len(soup.find_all("script")) == 5
    assert "window.injected = true" not in html
    assert "window.injected = true" in sources["upt/snapshot.js"]
    assert "Read-only offline demo" in html
    assert CAPTURED_AT in html


def test_export_creates_only_shareable_files_using_get_requests(tmp_path, source, monkeypatch):
    read_json, calls = source

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, **kwargs):
            assert kwargs == {"timeout": 60, "allow_redirects": False}
            assert url.startswith("http://localhost:8080/api/")
            result = read_json(url.removeprefix("http://localhost:8080"))

            class Response:
                is_redirect = False

                def raise_for_status(self):
                    pass

                def json(self):
                    return result

            return Response()

    monkeypatch.setattr("scripts.export_demo.requests.Session", Session)
    folder = tmp_path / "share"
    snapshot = export_demo(folder, source_url="http://localhost:8080")
    assert {path.name for path in folder.iterdir()} == {"index.html", "README.md"}
    assert snapshot["leaderboard"][0]["username"] == "alpha"
    assert "No server, database" in (folder / "README.md").read_text()
    assert "http://localhost:8080" not in (folder / "index.html").read_text()
    assert calls
    export_demo(folder, source_url="http://localhost:8080")


def test_export_does_not_overwrite_unrelated_documentation(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("Unrelated documentation")
    with pytest.raises(ValueError, match="unrelated README"):
        export_demo(tmp_path)
    assert readme.read_text() == "Unrelated documentation"


def test_failed_export_does_not_replace_existing_snapshot(tmp_path, monkeypatch):
    existing = tmp_path / "index.html"
    existing.write_text("previous demo")

    def fail(_):
        raise ValueError("capture failed")

    monkeypatch.setattr("scripts.export_demo.capture_snapshot", fail)
    with pytest.raises(ValueError, match="capture failed"):
        export_demo(tmp_path)
    assert existing.read_text() == "previous demo"


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "http://user:secret@localhost:8080", "http://localhost:8080?token=secret"]
)
def test_source_url_rejects_credentials_and_non_http_urls(tmp_path, url):
    with pytest.raises(ValueError, match="without credentials"):
        export_demo(tmp_path, source_url=url)


@pytest.fixture(scope="module")
def offline_browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_api.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        yield browser
        browser.close()


@pytest.fixture
def offline_page(tmp_path, source, offline_browser):
    path = tmp_path / "index.html"
    path.write_text(build_demo_html(capture_snapshot(source[0], captured_at=CAPTURED_AT)), encoding="utf-8")
    context = offline_browser.new_context(offline=True)
    page = context.new_page()
    errors = []
    requests = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.on("request", lambda request: requests.append(request.url))
    page.add_init_script("Date.now = () => Date.UTC(2030, 0, 1);")
    page.goto(path.as_uri())
    page.wait_for_function("document.querySelectorAll('#lb-body tr[data-action]').length === 2")
    page.wait_for_function("Boolean(Chart.getChart(document.getElementById('lbChart')))")
    yield page, errors, requests
    context.close()


def test_offline_demo_navigation_charts_history_and_reports(offline_page):
    page, errors, requests = offline_page
    assert page.locator("#lb-body tr").count() == 2
    assert page.locator(".snapshot-banner").inner_text().startswith("Read-only offline demo")
    assert page.evaluate("Chart.getChart(document.getElementById('lbChart')).data.datasets.length") == 2
    assert (
        page.evaluate("Chart.getChart(document.getElementById('lbChart')).data.datasets[0].data.at(-1).time")
        == 1_791_813_600_000
    )
    page.locator("#lb-chart-player").select_option("1")
    assert not page.locator("#lb-chart-summary").is_hidden()
    page.locator('th[data-sort="username"]').click()
    assert "Alpha" in page.locator("#lb-body tr").first.inner_text()
    page.locator('#lb-body tr[data-arg="alpha"]').click()
    page.wait_for_selector("#decision-history .decision-item")
    assert page.locator("#decision-history .decision-item").count() == 10
    page.locator('[data-action="load-more-decisions"]').click()
    page.wait_for_function("document.querySelectorAll('#decision-history .decision-item').length === 20")
    page.keyboard.press("Escape")
    page.locator('#lb-body tr[data-arg="alpha"]').click()
    page.wait_for_selector("#decision-history .decision-item")
    assert page.locator("#decision-history .decision-item").count() == 20
    assert page.locator("#account-decision-status").inner_text().startswith("Read-only snapshot")
    assert page.evaluate("window.injected") is None
    page.locator('[data-tab="history"]').click()
    assert page.locator("#tab-history .history-item").count() == 120
    page.locator('#tab-history [data-arg="SELL"]').click()
    assert page.locator("#tab-history").inner_text().endswith("No trades.")
    page.locator('[data-tab="performance"]').click()
    assert page.evaluate("Boolean(Chart.getChart(document.getElementById('perfChart')))")
    page.keyboard.press("Escape")
    page.locator("#nav-act").click()
    page.wait_for_selector("#act-body .ticker-link")
    assert page.locator("#act-body .ticker-link").count() == 120
    page.locator("#act-body .ticker-link").first.click()
    assert page.locator("#stock-drawer").get_attribute("class") == "drawer open"
    assert "Saved trades (120)" in page.locator("#stock-body").text_content()
    page.keyboard.press("Escape")
    page.locator("#nav-reports").click()
    assert "Saved monthly report" in page.locator("#report-status").inner_text()
    assert page.evaluate("Boolean(Chart.getChart(document.getElementById('reportChart')))")
    assert not page.locator('[data-action="report-ai-analysis"]').count()
    page.locator("#report-month").select_option("2026-09")
    assert "2026-09-01" in page.locator("#report-body").inner_text()
    assert not errors
    assert not [url for url in requests if url.startswith(("http:", "https:", "ws:", "wss:"))]


def test_empty_offline_demo_is_displayable(tmp_path, source, offline_browser):
    read_json, _ = source

    def empty(path):
        if path in {"/api/leaderboard", "/api/reports/accounts"}:
            return []
        if path == "/api/portfolio-history":
            return {"history": {}, "users": {}, "market_closed_intervals": []}
        if path.startswith("/api/transactions"):
            return []
        return read_json(path)

    snapshot = capture_snapshot(empty, captured_at=CAPTURED_AT)
    assert snapshot["leaderboard"] == []
    assert snapshot["reports"] == {}
    html = build_demo_html(snapshot)
    assert "0 portfolios" in html
    path = tmp_path / "empty.html"
    path.write_text(html, encoding="utf-8")
    page = offline_browser.new_page(offline=True)
    try:
        page.goto(path.as_uri())
        page.wait_for_function("document.getElementById('kpis').textContent.includes('No portfolios')")
        assert "No portfolios" in page.locator("#kpis").inner_text()
        page.locator("#nav-reports").click()
        assert "No saved report" in page.locator("#report-status").inner_text()
    finally:
        page.close()
