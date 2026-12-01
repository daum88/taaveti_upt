"""Deterministic Playwright coverage for the browser application.

The browser receives fixture responses at the HTTP boundary.  It therefore
runs by default without the local portfolio database, a running FastAPI
server, market-data providers, or LLM credentials.
"""

import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "ui" / "web"


@pytest.fixture(scope="module")
def browser_api():
    timestamp = "2026-07-28T12:00:00+00:00"
    later = "2026-07-29T12:00:00+00:00"
    latest = "2026-07-31T12:00:00+00:00"
    pnl_history = [
        {"time": timestamp, "pnl": 0, "pnl_pct": 0},
        {"time": later, "pnl": 100, "pnl_pct": 1},
        {"time": latest, "pnl": 250, "pnl_pct": 2.5},
    ]
    leaderboard = [
        {
            "user_id": 3,
            "username": "running-ai",
            "display_name": "Running AI",
            "user_type": "llm_agent",
            "decision_architecture": "single_model",
            "rank": 3,
            "total_value": 9_900,
            "holdings_value": 1_900,
            "cash_balance": 8_000,
            "pnl_percent": -1,
        },
        {
            "user_id": 1,
            "username": "taavet",
            "display_name": "Taavet",
            "user_type": "human",
            "decision_architecture": "single_model",
            "rank": 1,
            "total_value": 10_250,
            "holdings_value": 2_250,
            "cash_balance": 8_000,
            "pnl_percent": 2.5,
        },
        {
            "user_id": 2,
            "username": "indexer",
            "display_name": "Indexer",
            "user_type": "index_fund",
            "decision_architecture": "single_model",
            "rank": 2,
            "total_value": 10_100,
            "holdings_value": 2_100,
            "cash_balance": 8_000,
            "pnl_percent": 1,
        },
    ]
    portfolio_history = {
        "2": [
            {"time": timestamp, "value": 10_000, "pnl": 0, "pnl_percent": 0},
            {"time": latest, "value": 10_050, "pnl": 50, "pnl_percent": 0.5},
        ],
        "1": [
            {"time": timestamp, "value": 10_000, "pnl": 0, "pnl_percent": 0},
            {"time": later, "value": 10_100, "pnl": 100, "pnl_percent": 1},
            {"time": latest, "value": 10_200, "pnl": 200, "pnl_percent": 2},
        ],
        "3": [
            {"time": timestamp, "value": 9_900, "pnl": -100, "pnl_percent": -1},
            {"time": later, "value": 10_400, "pnl": 400, "pnl_percent": 4},
            {"time": latest, "value": 9_800, "pnl": -200, "pnl_percent": -2},
        ],
    }
    portfolio_users = {"2": "Indexer", "3": "Running AI", "1": "Taavet"}

    def detail(username):
        entry = next((row for row in leaderboard if row["username"] == username), leaderboard[0])
        return {
            "username": entry["username"],
            "display_name": entry["display_name"],
            "user_type": entry["user_type"],
            "decision_architecture": entry["decision_architecture"],
            "model_roster": {"provider": "test", "model": "fixture"},
            "strategy": {
                "label": "Balanced investor",
                "summary": "A measured approach.",
                "config": {
                    "sell_gain_pct": 12,
                    "sell_loss_pct": -8,
                    "min_move_pct": 1.5,
                    "max_positions": 7,
                    "max_allocation": 0.15,
                    "max_volatility_pct": 8,
                    "cash_reserve_pct": 5,
                    "prefer_dips": False,
                },
            },
            "portfolio": {
                "cash_balance": entry["cash_balance"],
                "holdings_value": entry["holdings_value"],
                "realized_pnl": 100,
                "holdings_count": 1,
                "total_value": entry["total_value"],
                "pnl_percent": entry["pnl_percent"],
                "holdings": [
                    {
                        "ticker": "AAPL",
                        "quantity": 10,
                        "average_cost": 200,
                        "current_price": 225,
                        "market_value": 2_250,
                        "pnl": 250,
                        "pnl_percent": 12.5,
                        "opened_at": timestamp,
                    }
                ],
            },
            "trades": [
                {"action": "BUY", "ticker": "AAPL", "quantity": 10, "price": 200, "total": 2_000, "time": timestamp}
            ],
            "sectors": {"Technology": 2_250},
            "stats": {
                "dividend_income": 0,
                "total_trades": 1,
                "buys": 1,
                "sells": 0,
                "win_rate": 0,
                "largest_trade": 2_000,
            },
            "analyses": [],
            "committee_steps": [],
            "no_trade_decision": None,
            "pnl_history": pnl_history,
        }

    watchlist = [
        {
            "ticker": "AAPL" if index == 0 else f"T{index:03d}",
            "company": "Apple Inc." if index == 0 else f"Test Instrument {index}",
            "company_name": "Apple Inc." if index == 0 else f"Test Instrument {index}",
            "instrument_type": "equity" if index % 2 == 0 else "etf",
            "sector": "Technology",
            "category": None,
            "price": 225 + index,
            "change_percent": 2.27,
            "volume": 10_000_000,
            "total": 75,
        }
        for index in range(75)
    ]

    stock = {
        "ticker": "AAPL",
        "company": "Apple Inc.",
        "sector": "Technology",
        "instrument_type": "equity",
        "exchange": "NASDAQ",
        "issuer": None,
        "category": None,
        "price": 225,
        "previous_close": 220,
        "change_percent": 2.27,
        "volume": 10_000_000,
        "chart_range": "1M",
        "ohlcv": [{"date": timestamp, "open": 200, "high": 205, "low": 199, "close": 202, "volume": 100}],
        "news": [{"title": "Apple fixture headline", "publisher": "Fixture News", "published_at": timestamp}],
        "research": {},
        "recent_trades": [
            {
                "transaction_type": "BUY",
                "username": "taavet",
                "quantity": 10,
                "price_per_share": 200,
                "executed_at": timestamp,
            }
        ],
        "holders": [
            {
                "username": "taavet",
                "display_name": "Taavet",
                "user_type": "human",
                "quantity": 10,
                "avg_cost": 200,
                "pnl_percent": 12.5,
            }
        ],
    }
    week = {
        "days": [
            {
                "weekday": "Tue",
                "date": "2026-07-28",
                "state": "not_due",
                "is_today": True,
                "due_at": None,
                "run_count": 0,
            }
        ],
        "latest_batch": {"status": "idle", "counts": {}, "agents": {}},
        "current_batch": None,
        "timezone": "UTC",
        "ai_account_count": 1,
    }

    decisions = [
        {
            "id": 21 - index,
            "time": latest,
            "decision": "BUY" if index % 3 == 0 else "HOLD",
            "ticker": "AAPL" if index % 3 == 0 else None,
            "allocation_percentage": 0.1 if index % 3 == 0 else None,
            "reasoning": f"Fixture reasoning {index}.",
            "response_status": "parsed",
            "execution_status": "executed" if index % 3 == 0 else "hold",
            "rejection": None,
            "provider": "test",
            "model_name": "fixture-model",
            "market_snapshot_at": latest,
        }
        for index in range(13)
    ]
    decisions[0].update(
        {
            "summary": "Bought Apple on a volume-backed breakout.",
            "trigger": "Breakout above resistance on triple volume.",
            "key_factors": ["Relative strength vs SPY", "Earnings momentum"],
            "blocker": "Position sizing capped by recent volatility.",
            "conviction": 7,
        }
    )
    decisions[1]["reasoning"] = "Fixture reasoning 1. Conviction 4/10."
    decisions[2].update(
        {
            "decision": "SELL",
            "ticker": "DDOG",
            "allocation_percentage": 0.02,
            "execution_status": "executed",
            "realized_pnl": -14.7,
        }
    )
    decisions[3]["execution_status"] = "rejected"
    decisions[3]["rejection"] = {"code": "position_cap", "message": "Position cap exceeded"}

    def monthly_report_fixture(entry):
        return {
            "account": {
                "user_id": entry["user_id"],
                "username": entry["username"],
                "display_name": entry["display_name"],
                "user_type": entry["user_type"],
                "strategy_label": "Balanced investor",
            },
            "period": {"start": "2026-07-01", "end": "2026-07-31"},
            "has_data": True,
            "value": {
                "start": 10_000,
                "end": entry["total_value"],
                "change": 250,
                "change_percent": 2.5,
                "high": 10_300,
                "low": 9_900,
            },
            "pnl": {"total_change": 250, "realized": 100, "unrealized_change": 151, "dividends": 25, "fees": 2},
            "trading": {
                "total_trades": 4,
                "buys": 3,
                "sells": 1,
                "bought_value": 3_000,
                "sold_value": 1_500,
                "turnover_percent": 45.0,
                "win_rate": 100.0,
                "avg_win": 100,
                "avg_loss": None,
                "best_trade": {"ticker": "AAPL", "executed_at": timestamp, "realized_pnl": 100},
                "worst_trade": {"ticker": "AAPL", "executed_at": timestamp, "realized_pnl": 100},
            },
            "per_ticker": [{"ticker": "AAPL", "trades": 2, "realized_pnl": 100, "bought": 1_000, "sold": 1_500}],
            "risk": {
                "max_drawdown_percent": 3.88,
                "best_day": {"date": "2026-07-29", "change_percent": 1.49},
                "worst_day": {"date": "2026-07-30", "change_percent": -2.0},
            },
            "cash": {"end": 8_000, "avg_percent": 79.5, "min": 7_900},
            "benchmarks": [
                {"username": "indexer", "display_name": "Indexer", "change_percent": 1.0, "alpha_percent": 1.5}
            ],
            "equity_curve": [
                {"time": timestamp, "value": 10_000, "pnl_percent": 0},
                {"time": later, "value": 10_100, "pnl_percent": 1},
                {"time": latest, "value": entry["total_value"], "pnl_percent": entry["pnl_percent"]},
            ],
        }

    def response(url):
        parsed = urlparse(url)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == "/api/leaderboard":
            return leaderboard
        if path == "/api/reports/accounts":
            return [
                {
                    "user_id": row["user_id"],
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "user_type": row["user_type"],
                    "is_benchmark": row["user_type"] == "index_fund",
                }
                for row in leaderboard
            ]
        if path == "/api/reports/monthly":
            username = query.get("user_id", ["1"])[0]
            entry = next((row for row in leaderboard if str(row["user_id"]) == username), leaderboard[0])
            return monthly_report_fixture(entry)
        if path == "/api/portfolio-history":
            return {"history": portfolio_history, "users": portfolio_users}
        if path.startswith("/api/agent-detail/"):
            return detail(path.rsplit("/", 1)[1])
        if path == "/api/agents/running-ai/decisions":
            before_id = int(query.get("before_id", ["0"])[0] or 0)
            remaining = [row for row in decisions if not before_id or row["id"] < before_id]
            return remaining[:10]
        if path == "/api/watchlist":
            offset = int(query.get("offset", ["0"])[0])
            limit = int(query.get("limit", ["50"])[0])
            return watchlist[offset : offset + limit]
        if path == "/api/instrument-suggestions":
            suggestion = query.get("query", [""])[0].lower()
            return {
                "suggestions": [
                    {
                        "ticker": "AAPL",
                        "company_name": "Apple Inc.",
                        "instrument_type": "equity",
                        "exchange": "NASDAQ",
                        "category": None,
                    }
                ]
                if suggestion == "apple"
                else []
            }
        if path.startswith("/api/stock/"):
            return {**stock, "chart_range": query.get("chart_range", ["1M"])[0]}
        if path == "/api/transactions":
            return [
                {
                    "username": "taavet",
                    "transaction_type": "BUY",
                    "ticker": "AAPL",
                    "quantity": 10,
                    "price_per_share": 200,
                    "total_value": 2_000,
                    "realized_pnl": None,
                    "executed_at": timestamp,
                    "execution_quote_source": "fixture",
                    "execution_market_state": "last_close",
                    "execution_quote_captured_at": timestamp,
                },
                {
                    "username": "taavet",
                    "transaction_type": "SELL",
                    "ticker": "NVDA",
                    "quantity": 5,
                    "price_per_share": 900,
                    "total_value": 4_500,
                    "realized_pnl": 1_234.56,
                    "trade_fee": 1,
                    "net_realized_pnl": 1_233.56,
                    "executed_at": timestamp,
                    "execution_quote_source": "fixture",
                    "execution_market_state": "regular",
                    "execution_quote_captured_at": timestamp,
                },
                {
                    "username": "running-ai",
                    "transaction_type": "SELL",
                    "ticker": "DDOG",
                    "quantity": 2,
                    "price_per_share": 95,
                    "total_value": 190,
                    "realized_pnl": -14.7,
                    "trade_fee": 1,
                    "net_realized_pnl": -15.7,
                    "executed_at": timestamp,
                    "execution_quote_source": "fixture",
                    "execution_market_state": "regular",
                    "execution_quote_captured_at": timestamp,
                },
            ]
        if path == "/api/decision-batches/week":
            return week
        if path == "/api/decision-batches":
            return {"status": "queued", "counts": {}, "agents": {}}
        if path == "/api/cycle/status":
            return {
                "running": True,
                "last_run": timestamp,
                "next_run": later,
                "in_progress": False,
                "last_result": {"stocks_processed": 1, "error": None},
            }
        if path == "/api/cycle":
            return {"ok": True, "message": "Cycle triggered"}
        if path == "/api/cycle/check":
            return {
                "triggered": False,
                "scheduler": {
                    "running": True,
                    "last_run": timestamp,
                    "next_run": later,
                    "in_progress": False,
                    "last_result": {"stocks_processed": 1, "error": None},
                },
            }
        return {}

    return response


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(WEB_DIR)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                break
        except OSError:
            if process.poll() is not None:
                pytest.fail("Static browser-test server exited early")
            time.sleep(0.1)
    else:
        process.terminate()
        pytest.fail("Static browser-test server did not start in time")
    yield base_url
    process.terminate()
    process.wait(timeout=10)


@pytest.fixture(scope="module")
def page(server, browser_api):
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as error:
        pytest.skip(f"Chromium unavailable: {error}")
    context = browser.new_context(has_touch=True)
    page = context.new_page()
    errors = []
    requests = []
    request_urls = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def fulfill_api(route):
        request_urls.append(route.request.url)
        requests.append(urlparse(route.request.url).path)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(browser_api(route.request.url)))

    page.route("**/api/**", fulfill_api)
    page.goto(server, wait_until="domcontentloaded")
    page._api_requests = requests  # type: ignore[attr-defined]
    page._api_request_urls = request_urls  # type: ignore[attr-defined]
    page._collected_errors = errors  # type: ignore[attr-defined]
    yield page
    context.close()
    browser.close()
    playwright.stop()


def test_archive_keeps_action_buttons_visible_but_disabled(page, server, browser_api):
    archive = page.context.new_page()
    requests = []
    errors = []
    archive.on("pageerror", lambda error: errors.append(str(error)))

    def fulfill_api(route):
        path = urlparse(route.request.url).path
        requests.append((route.request.method, path))
        route.fulfill(status=200, json=browser_api(route.request.url))

    archive.route("**/api/**", fulfill_api)
    archive.route(
        f"{server}/",
        lambda route: route.fulfill(
            content_type="text/html",
            body=(WEB_DIR / "index.html").read_text().replace("<body>", '<body data-archive-end-date="2026-11-30">', 1),
        ),
    )
    try:
        archive.goto(server)
        archive.wait_for_selector("#archive-notice")
        assert "2026-11-30" in archive.locator("#archive-notice").inner_text()
        archive.wait_for_function(
            """() => ['batch-decision-msg', 'funnel-refresh-msg', 'filing-warmup-msg']
                .every(id => document.getElementById(id).textContent.includes('disabled'))"""
        )
        for selector in (
            "#nav-add",
            "#nav-instruments",
            "#batch-decision-btn",
            "#funnel-refresh-btn",
            "#filing-warmup-btn",
        ):
            button = archive.locator(selector)
            assert button.is_visible()
            assert button.is_disabled()
            button.dispatch_event("click")

        for selector in ("#nav-add", "#batch-decision-btn"):
            button = archive.locator(selector)
            assert button.evaluate("(button) => getComputedStyle(button).borderTopStyle") == "dashed"
            assert "Locked" in button.evaluate("(button) => getComputedStyle(button, '::after').content")
        assert (
            archive.locator("#nav-reports").evaluate("(button) => getComputedStyle(button).borderTopStyle") != "dashed"
        )

        archive.locator("#lb-body tr[data-arg='taavet']").click()
        trade = archive.locator("#tab-btn-trade")
        trade.wait_for()
        assert trade.is_disabled()
        trade.dispatch_event("click")
        assert archive.locator("#tab-portfolio").is_visible()
        assert archive.locator("#trade-submit").is_disabled()
        assert archive.locator("#trade-confirm-submit").is_disabled()

        archive.locator("#tab-portfolio button.ticker-link").first.click()
        trade_instrument = archive.locator("button[data-action='trade-instrument']")
        trade_instrument.wait_for()
        assert trade_instrument.is_disabled()
        trade_instrument.dispatch_event("click")
        assert archive.locator("button[data-action='select-stock-range']").first.is_enabled()
        archive.locator("#stock-drawer button[data-action='close-stock-drawer']").click()
        archive.locator("#drawer button[data-action='close-drawer']").click()

        archive.locator("#nav-reports").click()
        archive.locator("#report-account option[value='3']").wait_for(state="attached")
        archive.locator("#report-account").select_option("3")
        assessment = archive.locator("button[data-action='report-ai-analysis']")
        assessment.wait_for()
        assert assessment.is_disabled()
        assessment.dispatch_event("click")
        assert archive.locator("#report-body .stat-grid").first.is_visible()

        archive.evaluate("window.dispatchEvent(new Event('focus'))")
        assert archive.locator("#nav-act").is_enabled()
        assert all(method == "GET" and path != "/api/reports/analysis" for method, path in requests)
        assert not errors
    finally:
        archive.close()


def _first_username(page):
    page.wait_for_selector("#lb-body tr td.rank", timeout=15000)
    return page.eval_on_selector_all(
        "#lb-body tr",
        "rows => rows.map(r => r.querySelector('.name-cell')?.textContent?.trim().slice(0,20))",
    )


def test_leaderboard_renders_rows(page):
    page.wait_for_selector("#lb-body tr td.rank", timeout=15000)
    rows = page.query_selector_all("#lb-body tr")
    assert len(rows) > 0
    # KPI header populated
    assert page.query_selector("#kpis .kpi") is not None
    # Invested + Cash columns present in header
    headers = page.eval_on_selector_all("#lb-table thead th", "ths => ths.map(t => t.textContent.trim())")
    assert "Invested" in headers
    assert "Cash" in headers
    # Portfolio-value chart canvas exists
    assert page.query_selector("#lbChart") is not None
    assert "/api/watchlist" not in page._api_requests
    assert not any(path.startswith("/api/agent-detail/") for path in page._api_requests)
    assert page.text_content("#popular-list") == "Open Markets to load instruments."


def test_simulation_accounts_do_not_display_legacy_provisional_warnings(page):
    result = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const rankings = await originalFetch('/api/leaderboard').then(response => response.json());
            const warning = 'PSKY: unverified execution <img src=x onerror=alert(1)>; return is provisional.';
            window.fetch = (url, options) => String(url) === '/api/leaderboard'
                ? Promise.resolve(new Response(JSON.stringify(rankings.map(row => ({
                    ...row, valuation_warnings: row.user_id === 3 ? [warning] : [],
                }))), {status: 200, headers: {'Content-Type': 'application/json'}}))
                : originalFetch(url, options);
            try {
                handleWebSocketMessage({type: 'LEADERBOARD_UPDATE'});
                await leaderboardRefreshInFlight;
                const row = document.querySelector('#lb-body tr[data-arg="running-ai"]');
                const badge = [...row.querySelectorAll('span')].find(span => span.textContent === '⚠ Provisional');
                return {
                    badgeAbsent: !badge,
                    warningAbsent: !row.textContent.includes('unverified execution'),
                    unsafeImages: row.querySelectorAll('img').length,
                    description: document.getElementById('lb-chart-description').textContent,
                };
            } finally {
                window.fetch = originalFetch;
                handleWebSocketMessage({type: 'LEADERBOARD_UPDATE'});
                await leaderboardRefreshInFlight;
            }
        }"""
    )
    assert result["badgeAbsent"] is True
    assert result["warningAbsent"] is True
    assert result["unsafeImages"] == 0
    assert "Provisional" not in result["description"]
    assert "Simulated portfolio values" in result["description"]
    assert "cached prices when current quotes are unavailable" in result["description"]


def test_markets_navigation_loads_the_watchlist_only_when_opened(page):
    initial_watchlist_requests = page._api_requests.count("/api/watchlist")
    try:
        page.click("#nav-markets")
        page.wait_for_selector("#popular-list .pop-row", timeout=15000)
        first_load_requests = page._api_requests.count("/api/watchlist")
        page.click("#nav-lb")
        page.click("#nav-markets")
        page.wait_for_timeout(100)
        second_open_requests = page._api_requests.count("/api/watchlist")
        state = {
            "marketsVisible": page.locator("#view-markets").is_visible(),
            "leaderboardHidden": not page.locator("#view-leaderboard").is_visible(),
            "marketsNavigationActive": page.locator("#nav-markets").evaluate(
                "element => element.classList.contains('active')"
            ),
        }
    finally:
        page.click("#nav-lb")

    assert initial_watchlist_requests == 0
    assert first_load_requests == 1
    assert second_open_requests == 1
    assert state == {
        "marketsVisible": True,
        "leaderboardHidden": True,
        "marketsNavigationActive": True,
    }


def test_reports_navigation_renders_monthly_report(page):
    try:
        page.click("#nav-reports")
        page.wait_for_selector("#report-body .stat-grid", timeout=15000)
        page.select_option("#report-account", value="1")
        page.wait_for_function(
            "() => document.querySelector('#report-body .section-title')?.textContent.includes('Taavet')"
        )
        state = {
            "reportsVisible": page.locator("#view-reports").is_visible(),
            "leaderboardHidden": not page.locator("#view-leaderboard").is_visible(),
            "reportsNavigationActive": page.locator("#nav-reports").evaluate(
                "element => element.classList.contains('active')"
            ),
            "accountOptions": page.eval_on_selector_all(
                "#report-account option", "options => options.map(o => o.textContent)"
            ),
            "heading": page.text_content("#report-body .section-title"),
            "benchmarkRow": page.text_content("#report-body table tbody tr"),
        }
        page.wait_for_function("() => !!Chart.getChart(document.querySelector('#reportChart'))")
        chart_rendered = page.evaluate("() => !!Chart.getChart(document.querySelector('#reportChart'))")
    finally:
        page.click("#nav-lb")

    assert state["reportsVisible"] is True
    assert state["leaderboardHidden"] is True
    assert state["reportsNavigationActive"] is True
    assert any("Taavet" in option for option in state["accountOptions"])
    assert any("Indexer (benchmark)" in option for option in state["accountOptions"])
    assert "Taavet" in state["heading"]
    assert "2026-07-01" in state["heading"]
    assert "Indexer" in state["benchmarkRow"]
    assert chart_rendered is True


def test_reports_custom_range_overrides_month(page):
    try:
        page.click("#nav-reports")
        page.wait_for_selector("#report-body .stat-grid", timeout=15000)
        before = len(page._api_request_urls)
        page.click(".report-custom summary")
        page.fill("#report-start", "2026-07-10")
        page.fill("#report-end", "2026-07-20")
        page.wait_for_timeout(300)
        monthly_urls = [url for url in page._api_request_urls[before:] if "/api/reports/monthly" in url]
    finally:
        page.click("#nav-lb")

    assert any("start=2026-07-10&end=2026-07-20" in url for url in monthly_urls)


def test_markets_loads_the_catalogue_in_pages_when_the_list_end_is_reached(page):
    try:
        page.click("#nav-markets")
        page.wait_for_function("() => document.querySelectorAll('#popular-list .pop-row').length === 50")
        page.locator("#market-load-sentinel").scroll_into_view_if_needed()
        page.wait_for_function("() => document.querySelectorAll('#popular-list .pop-row').length === 75")

        requests = [urlparse(url) for url in page._api_request_urls if urlparse(url).path == "/api/watchlist"]

        assert [(request.query, parse_qs(request.query)) for request in requests] == [
            ("limit=50&offset=0", {"limit": ["50"], "offset": ["0"]}),
            ("limit=50&offset=50", {"limit": ["50"], "offset": ["50"]}),
        ]
        assert page.text_content("#market-catalogue-status") == "Showing 75 of 75 active instruments."
    finally:
        page.click("#nav-lb")


def test_main_page_prioritizes_chart_and_table_over_automation_controls(page):
    hierarchy = page.evaluate(
        """() => {
            const main = document.querySelector('.lb-main');
            const automation = document.getElementById('automation-panel');
            return {
                childIds: [...main.children].map(child => child.id),
                legacyPanels: [
                    Boolean(document.getElementById('decision-panel')),
                    Boolean(document.getElementById('refresh-panel')),
                ],
                title: document.getElementById('automation-title').textContent,
                taskTitles: [...automation.querySelectorAll('.automation-task-title')]
                    .map(title => title.textContent),
                controlsInPanel: [
                    'batch-decision-btn',
                    'funnel-refresh-btn',
                    'filing-warmup-btn',
                    'batch-decision-msg',
                    'funnel-refresh-msg',
                    'filing-warmup-msg',
                ].every(id => automation.contains(document.getElementById(id))),
            };
        }"""
    )

    assert hierarchy == {
        "childIds": ["kpis", "portfolio-chart-panel", "lb-table", "automation-panel"],
        "legacyPanels": [False, False],
        "title": "Automation",
        "taskTitles": ["AI decisions", "Scheduled market, history & news refresh", "Filing briefs warmup"],
        "controlsInPanel": True,
    }


def test_automation_panel_stacks_before_the_sidebar_makes_the_main_column_narrow(page):
    viewport = page.viewport_size
    try:
        page.set_viewport_size({"width": 800, "height": 900})
        layout = page.evaluate(
            """() => {
                const panel = document.getElementById('automation-panel');
                const [decisions, refresh] = panel.querySelectorAll('.automation-task');
                const decisionDashboard = decisions.querySelector('.decision-dashboard');
                return {
                    refreshBelowDecisions: refresh.getBoundingClientRect().top > decisions.getBoundingClientRect().top,
                    panelFits: panel.scrollWidth <= panel.clientWidth,
                    decisionDashboardColumns: getComputedStyle(decisionDashboard).gridTemplateColumns.split(' ').length,
                };
            }"""
        )
    finally:
        page.set_viewport_size(viewport)

    assert layout == {
        "refreshBelowDecisions": True,
        "panelFits": True,
        "decisionDashboardColumns": 1,
    }


def test_activity_navigation_replaces_the_leaderboard(page):
    page.click("#nav-act")
    try:
        page.wait_for_selector("#view-activity:not([hidden])")
        page.wait_for_selector("#act-body tr")
        assert page.locator("#view-activity").is_visible()
        assert not page.locator("#view-leaderboard").is_visible()
        assert page.locator("#nav-act").evaluate("element => element.classList.contains('active')")
    finally:
        page.click("#nav-lb")

    assert page.locator("#view-leaderboard").is_visible()
    assert not page.locator("#view-activity").is_visible()


def test_activity_sell_rows_show_realized_gain_loss(page):
    page.click("#nav-act")
    try:
        page.wait_for_selector("#view-activity:not([hidden])")
        page.wait_for_selector("#act-body tr")
        cells = page.evaluate(
            """() => [...document.querySelectorAll('#act-body tr')]
                .filter((row) => row.querySelector('.txn-type'))
                .map((row) => {
                    const cells = [...row.querySelectorAll('td')];
                    const last = cells.at(-1);
                    return {
                        type: row.querySelector('.txn-type').textContent,
                        ticker: row.querySelector('.ticker-link').textContent,
                        pnl: last.textContent,
                        pnlClass: last.className,
                        fee: cells.at(-3).textContent,
                        gross: cells.at(-2).textContent,
                    };
                })"""
        )
    finally:
        page.click("#nav-lb")

    header = page.evaluate(
        "() => [...document.querySelectorAll('#view-activity thead th')].map((th) => th.textContent)"
    )
    assert header[-3:] == ["Fee", "Gross gain/loss", "After sell fee"]
    assert cells == [
        {"type": "BUY", "ticker": "AAPL", "pnl": "—", "pnlClass": "num", "fee": "—", "gross": "—"},
        {
            "type": "SELL",
            "ticker": "NVDA",
            "pnl": "+$1,233.56",
            "pnlClass": "num pos",
            "fee": "$1.00",
            "gross": "+$1,234.56",
        },
        {"type": "SELL", "ticker": "DDOG", "pnl": "-$15.70", "pnlClass": "num neg", "fee": "$1.00", "gross": "-$14.70"},
    ]


def test_activity_shows_pedro_negative_after_fee_and_does_not_invent_legacy_fees(page):
    sale = {
        "username": "pedro",
        "ticker": "PGR",
        "transaction_type": "SELL",
        "quantity": 0.01265927,
        "price_per_share": 235.03,
        "total_value": 2.97530823,
        "realized_pnl": 0.41421131,
        "trade_fee": 1,
        "net_realized_pnl": -0.58578869,
    }
    legacy = {**sale, "ticker": "LEGACY", "realized_pnl": None, "trade_fee": None, "net_realized_pnl": None}

    def respond(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps([sale, legacy]))

    page.route("**/api/transactions?*", respond)
    page.click("#nav-act")
    try:
        page.locator("#act-body .ticker-link", has_text="PGR").wait_for()
        rows = page.locator("#act-body tr").filter(has=page.locator(".txn-type"))
        assert rows.nth(0).locator("td").nth(7).inner_text() == "$1.00"
        assert rows.nth(0).locator("td").nth(8).inner_text() == "+$0.41"
        assert rows.nth(0).locator("td").nth(9).inner_text() == "-$0.59"
        assert "neg" in rows.nth(0).locator("td").nth(9).get_attribute("class")
        assert [rows.nth(1).locator("td").nth(i).inner_text() for i in (7, 8, 9)] == ["—", "—", "—"]
        assert "not the original buying fee" in page.locator("#view-activity p").inner_text()
    finally:
        page.click("#nav-lb")
        page.unroute("**/api/transactions?*", respond)


def test_activity_distinguishes_simulation_refunds_from_market_sales(page):
    refund = {
        "username": "core",
        "ticker": "PSKY",
        "transaction_type": "SIMULATION_REFUND",
        "quantity": 2,
        "price_per_share": 9.775,
        "total_value": 19.55,
        "realized_pnl": None,
        "executed_at": "2026-11-09T14:00:00+00:00",
    }

    def respond(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps([refund]))

    page.route("**/api/transactions?*", respond)
    page.click("#nav-act")
    try:
        page.locator("#act-body .txn-type", has_text="Simulation refund").wait_for()
        row = page.locator("#act-body tr").filter(has=page.locator(".txn-type", has_text="Simulation refund"))
        assert row.locator(".txn-type").inner_text() == "Simulation refund"
        assert not row.locator(".txn-type").evaluate("element => element.classList.contains('neg')")
        assert row.locator("td").first.inner_text().startswith("Correction ")
        assert "not a market sale" in row.locator("td").first.get_attribute("title")
        assert row.locator("td").nth(5).get_attribute("title") == "Recorded cost basis, not a market quote"
        assert row.locator("td").last.inner_text() == "—"
    finally:
        page.click("#nav-lb")
        page.unroute("**/api/transactions?*", respond)


def test_account_history_labels_simulation_refund_at_cost_basis(page):
    result = page.evaluate(
        """async () => {
            const {createAgentDrawer} = await import('/assets/modules/agent-drawer.js');
            const presentation = await import('/assets/modules/presentation.js');
            const base = await fetch('/api/agent-detail/taavet').then(response => response.json());
            const elements = new Map();
            const element = id => {
                if (!elements.has(id)) elements.set(id, document.createElement('div'));
                return elements.get(id);
            };
            const drawer = createAgentDrawer({
                requestJson: async () => ({...base, trades: [{
                    action: 'SIMULATION_REFUND', ticker: 'PSKY', quantity: 2, price: 9.775,
                    total: 19.55, time: '2026-11-09T14:00:00+00:00',
                    reasoning: 'Simulation correction; not a market sale.'
                }]}),
                ...presentation, element, getDecisionBatchStatus: () => ({}),
                renderTradeTab: () => {}, replaceChart: () => null, isTradeUser: () => false, readOnly: true,
            });
            await drawer.openDrawer('refund-account');
            return {html: element('tab-history').innerHTML, text: element('tab-history').textContent, error: element('tab-portfolio').innerHTML};
        }"""
    )
    assert "Simulation refund" in result["text"], result
    assert "at recorded cost basis" in result["text"]
    assert "not a market sale" in result["text"]
    assert "Failed to load" not in result["html"]


def _portfolio_timeline(page, observations, closed=None, excluded=None):
    return page.evaluate(
        """async ({observations, closed, excluded}) => {
            const {createMarketTimeAxis} = await import('/assets/modules/market-time.js');
            const {buildPortfolioTimeline} = await import('/assets/modules/portfolio-timeline.js');
            const intervals = values => values.map(({start, end}) => ({start: Date.parse(start), end: Date.parse(end)}));
            const calendarAxis = createMarketTimeAxis(intervals(closed));
            const timeAxis = createMarketTimeAxis([...intervals(closed), ...intervals(excluded)]);
            const input = new Map(Object.entries(observations).map(([id, entries]) => [id,
                entries.map(entry => ({...entry, time: Date.parse(entry.time)})),
            ]));
            const result = buildPortfolioTimeline(input, {calendarAxis, timeAxis});
            return Object.fromEntries(result.framesByPlayer);
        }""",
        {"observations": observations, "closed": closed or [], "excluded": excluded or []},
    )


def test_sparse_history_has_a_real_null_break_and_no_gap_return_comparison(page):
    frames = _portfolio_timeline(
        page,
        {
            "7": [
                {"time": "2026-10-16T20:00:00Z", "value": 8938.71, "provisional": True},
                {"time": "2026-10-30T14:58:00Z", "value": 10272.51, "provisional": True},
            ]
        },
    )["7"]
    assert [frame["y"] for frame in frames] == [8938.71, None, 10272.51]
    assert frames[-1]["gapBefore"] is True
    assert frames[-1]["change"] is None
    assert frames[-1]["changePercent"] is None
    assert frames[-1]["provisional"] is True


@pytest.mark.parametrize(
    ("before", "after", "closed"),
    [
        ("2026-10-30T20:00:00Z", "2026-11-02T21:00:00Z", []),
        ("2026-03-06T21:00:00Z", "2026-03-09T20:00:00Z", []),
        (
            "2026-09-04T20:00:00Z",
            "2026-09-08T20:00:00Z",
            [{"start": "2026-09-05T04:00:00Z", "end": "2026-09-08T04:00:00Z"}],
        ),
        ("2026-10-16T02:00:00Z", "2026-10-17T01:00:00Z", []),
    ],
)
def test_adjacent_ny_trading_days_do_not_create_false_gaps(page, before, after, closed):
    frames = _portfolio_timeline(
        page, {"1": [{"time": before, "value": 100}, {"time": after, "value": 105}]}, closed=closed
    )["1"]
    assert [frame["y"] for frame in frames] == [100, 105]
    assert frames[-1]["gapBefore"] is False
    assert frames[-1]["change"] == 5


def test_missing_dst_weekdays_are_not_hidden_by_a_weekend(page):
    frames = _portfolio_timeline(
        page,
        {
            "1": [
                {"time": "2026-10-30T20:00:00Z", "value": 100},
                {"time": "2026-11-04T21:00:00Z", "value": 105},
            ]
        },
    )["1"]
    assert [frame["y"] for frame in frames] == [100, None, 105]
    assert frames[-1]["gapBefore"] is True


@pytest.mark.parametrize("has_hidden_observations", [False, True])
def test_chart_exclusions_do_not_invent_or_conceal_missing_source_days(page, has_hidden_observations):
    observations = [{"time": "2026-10-23T20:00:00Z", "value": 100}]
    if has_hidden_observations:
        observations.extend({"time": f"2026-10-{day}T20:00:00Z", "value": 100 + day} for day in (26, 27, 28))
    observations.append({"time": "2026-10-29T20:00:00Z", "value": 105})
    frames = _portfolio_timeline(
        page, {"1": observations}, excluded=[{"start": "2026-10-26T04:00:00Z", "end": "2026-10-29T04:00:00Z"}]
    )["1"]
    assert frames[-1]["gapBefore"] is not has_hidden_observations
    assert any(frame["y"] is None for frame in frames) is not has_hidden_observations
    assert len([frame for frame in frames if frame["actual"]]) == 2


def test_dense_other_accounts_do_not_turn_missing_history_into_carried_values(page):
    days = (16, 19, 20, 21, 22, 23, 26, 27, 28, 29, 30)
    result = _portfolio_timeline(
        page,
        {
            "7": [
                {"time": "2026-10-16T20:00:00Z", "value": 8938.71},
                {"time": "2026-10-30T20:00:00Z", "value": 10272.51},
            ],
            "4": [{"time": f"2026-10-{day}T20:00:00Z", "value": 10000 + day} for day in days],
        },
    )
    assert all(frame["y"] is None for frame in result["7"][1:-1])
    assert [frame["y"] for frame in result["4"] if frame["actual"]] == [10000 + day for day in days]


def test_undated_trailing_history_stops_before_other_accounts_later_observations(page):
    result = _portfolio_timeline(
        page,
        {
            "7": [{"time": "2026-10-16T20:00:00Z", "value": 8938.71}],
            "4": [{"time": "2026-10-30T20:00:00Z", "value": 10500}],
        },
    )
    assert result["7"][-1]["y"] is None
    assert result["4"][-1]["y"] == 10500


def test_quality_transitions_and_current_markers_are_disconnected(page):
    frames = _portfolio_timeline(
        page,
        {
            "7": [
                {"time": "2026-10-13T06:00:00Z", "value": 9853, "provisional": False},
                {"time": "2026-10-13T20:00:00Z", "value": 9618, "provisional": True},
                {"time": "2026-10-14T20:00:00Z", "value": 8926, "provisional": True},
                {"time": "2026-10-14T21:00:00Z", "value": 8930, "provisional": True, "live": True},
            ]
        },
    )["7"]
    assert [frame["y"] for frame in frames] == [9853, None, 9618, 8926, None, 8930]
    observed = [frame for frame in frames if frame["actual"]]
    assert observed[1]["qualityChanged"] is True
    assert observed[1]["change"] is None
    assert observed[2]["change"] == -692
    assert observed[-1]["live"] is True
    assert observed[-1]["change"] is None


def test_weekend_current_marker_uses_the_last_open_axis_edge_without_changing_its_time(page):
    from datetime import datetime

    frames = _portfolio_timeline(
        page,
        {
            "7": [
                {"time": "2026-10-30T20:00:00Z", "value": 10272},
                {"time": "2026-10-31T09:00:00Z", "value": 10264, "live": True},
            ]
        },
        closed=[{"start": "2026-10-31T04:00:00Z", "end": "2026-11-02T05:00:00Z"}],
    )["7"]
    assert [frame["y"] for frame in frames] == [10272, None, 10264]
    assert frames[-1]["time"] == datetime.fromisoformat("2026-10-31T09:00:00+00:00").timestamp() * 1000
    assert frames[-1]["x"] == datetime.fromisoformat("2026-10-31T04:00:00+00:00").timestamp() * 1000 - 1
    assert frames[-1]["gapBefore"] is False


def test_carried_values_are_bounded_and_keep_their_original_as_of_time(page):
    result = _portfolio_timeline(
        page,
        {
            "1": [{"time": "2026-10-13T15:00:00Z", "value": 100}, {"time": "2026-10-14T16:00:00Z", "value": 105}],
            "2": [{"time": "2026-10-14T15:00:00Z", "value": 103}],
        },
    )
    target = next(frame["time"] for frame in result["2"] if frame["actual"])
    carried = next(frame for frame in result["1"] if frame["time"] == target)
    assert carried["y"] == 100
    assert carried["actual"] is False
    assert carried["observedAt"] == result["1"][0]["time"]


def test_empty_timeline_and_zero_balance_are_not_confused(page):
    assert _portfolio_timeline(page, {}) == {}
    frames = _portfolio_timeline(
        page, {"1": [{"time": "2026-10-13T15:00:00Z", "value": 0}, {"time": "2026-10-14T15:00:00Z", "value": 1}]}
    )["1"]
    assert frames[0]["y"] == 0
    assert frames[-1]["change"] == 1
    assert frames[-1]["changePercent"] is None


@pytest.mark.parametrize("dense_peer_history", [None, False, True], ids=["single-account", "sparse-peer", "dense-peer"])
@pytest.mark.parametrize("provisional", [False, True])
def test_chart_connects_missing_history_and_current_values_without_inventing_data(
    page, dense_peer_history, provisional
):
    from datetime import date

    from adapters.market_data.market_calendar import closed_intervals_between

    closed = [
        {"start": start.isoformat(), "end": end.isoformat()}
        for start, end in closed_intervals_between(date(2026, 10, 13), date(2026, 11, 3))
    ]
    result = page.evaluate(
        """async ({closed, densePeerHistory, provisional}) => {
            const originalFetch = window.fetch;
            const portfolio = {
                history: {
                    7: [
                        {time: '2026-10-12T20:00:00Z', value: 9900, provisional: false},
                        {time: '2026-10-13T06:00:00Z', value: 9853, provisional: false},
                        {time: '2026-10-13T20:00:00Z', value: 9618, provisional},
                        {time: '2026-10-14T20:00:00Z', value: 8926, provisional},
                        {time: '2026-10-15T20:00:00Z', value: 8957, provisional},
                        {time: '2026-10-16T20:00:00Z', value: 8938, provisional},
                        {time: '2026-10-30T14:58:00Z', value: 10272, provisional},
                        {time: '2026-10-20T20:00:00Z', value: null},
                    ],
                    4: (densePeerHistory ? [13,14,15,16,19,20,21,22,23,26,27,28,29,30] : [13,30]).map(day => ({
                        time: `2026-10-${day}T20:00:00Z`, value: 10000 + day, provisional: false,
                    })),
                },
                users: {7: 'breakout', 4: 'indexer'},
                market_closed_intervals: closed,
            };
            const rankings = [
                {user_id: 7, username: 'breakout', rank: 2, total_value: 10264, pnl_percent: 2.64,
                    valuation_warnings: provisional ? ['PSKY: unverified historical execution'] : []},
                {user_id: 4, username: 'indexer', rank: 1, total_value: 10500, pnl_percent: 5},
            ];
            if (densePeerHistory === null) {
                delete portfolio.history[4];
                delete portfolio.users[4];
                rankings.pop();
            }
            const response = body => new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
            window.fetch = url => String(url) === '/api/leaderboard' ? Promise.resolve(response(rankings))
                : String(url) === '/api/portfolio-history' ? Promise.resolve(response(portfolio)) : originalFetch(url);
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const index = chart.data.datasets.findIndex(dataset => dataset.portfolioUserId === '7');
                const dataset = chart.data.datasets[index];
                const frames = dataset.data;
                const before = frames.findIndex(frame => frame.time === Date.parse('2026-10-16T20:00:00Z'));
                const after = frames.findIndex(frame => frame.time === Date.parse('2026-10-30T14:58:00Z'));
                const line = chart.getDatasetMeta(index).dataset;
                const middle = chart.scales.x.getPixelForValue((frames[before].x + frames[after].x) / 2);
                const interpolated = line.interpolate({x: middle}, 'x');
                const tooltip = chart.options.plugins.tooltip;
                const context = {dataset, raw: frames[after], parsed: {x: frames[after].x, y: frames[after].y}};
                const player = document.getElementById('lb-chart-player');
                player.value = '7'; player.dispatchEvent(new Event('change', {bubbles: true}));
                const liveIndex = frames.findLastIndex(frame => frame.live && frame.actual);
                const sparklinePaths = [...document.querySelectorAll('#lb-body tr[data-arg="breakout"] svg.spark path')];
                const result = {
                    tension: dataset.tension,
                    spanGaps: dataset.spanGaps,
                    gapsAreNull: frames.slice(before + 1, after).every(frame => frame.y === null),
                    gapHasSamples: after > before + 1,
                    hasGapBridge: line.segments.some(segment => segment.start <= before && segment.end >= after),
                    hasInterpolatedGapLine: Number.isFinite(interpolated?.y),
                    liveValue: frames[liveIndex].y,
                    liveConnected: line.segments.some(segment => segment.start < liveIndex && segment.end >= liveIndex),
                    qualityConnected: line.segments.some(segment => segment.start <= 1 && segment.end >= 3),
                    missingTooltipExcluded: frames.slice(before + 1, after).every(raw => !tooltip.filter({raw})),
                    visualGuideDisclosed: document.getElementById('lb-chart-description').textContent.includes('visual guides'),
                    markerRadius: chart.getDatasetMeta(index).data[after].options.radius,
                    markerHoverRadius: chart.getDatasetMeta(index).data[after].options.hoverRadius,
                    hasDashedSegments: line.segments.some(segment => segment.style?.borderDash?.join() === '6,4'),
                    tooltip: tooltip.callbacks.label(context),
                    summary: document.getElementById('lb-chart-summary').textContent,
                    sparklinePaths: sparklinePaths.length,
                    sparklineConnected: sparklinePaths.slice(1).every((path, index) =>
                        path.getAttribute('d').slice(1).split(' L')[0] === sparklinePaths[index].getAttribute('d').split(' L').at(-1)),
                    sparklineSpansMissingHistory: sparklinePaths.some(path => path.getAttribute('d').split(' L').length >= 5),
                    sparklineIsolatedPoints: document.querySelectorAll('#lb-body tr[data-arg="breakout"] svg.spark circle').length,
                    sparklineDashed: Boolean(document.querySelector('#lb-body tr[data-arg="breakout"] svg.spark path[stroke-dasharray]')),
                    markerClipPadding: dataset.clip,
                    invalidZeroAbsent: !frames.some(frame => frame.y === 0),
                    sourceUnchanged: JSON.stringify(await fetch('/api/portfolio-history').then(response => response.json())) === JSON.stringify(portfolio),
                };
                chart.zoom(1.5); syncLbChartZoomState();
                chart.pan({x: 20}); syncLbChartZoomState();
                document.getElementById('lb-chart-reset').click();
                result.connectedAfterNavigation = chart.getDatasetMeta(index).dataset.segments.some(segment => segment.start <= before && segment.end >= after);
                await refreshLeaderboard();
                const refreshed = Chart.getChart('lbChart');
                result.connectedAfterRefresh = refreshed.getDatasetMeta(index).dataset.segments.some(segment => segment.start <= before && segment.end >= after);
                return result;
            } finally {
                window.fetch = originalFetch;
                const player = document.getElementById('lb-chart-player');
                player.value = ''; player.dispatchEvent(new Event('change', {bubbles: true}));
                await refreshLeaderboard();
            }
        }""",
        {"closed": closed, "densePeerHistory": dense_peer_history, "provisional": provisional},
    )
    assert result["tension"] == 0
    assert result["spanGaps"] is True
    assert result["gapsAreNull"] and result["gapHasSamples"]
    assert result["hasGapBridge"] and result["hasInterpolatedGapLine"]
    assert result["liveValue"] == 10264
    assert result["liveConnected"] is True
    assert result["qualityConnected"] is True
    assert result["missingTooltipExcluded"] is True
    assert result["visualGuideDisclosed"] is True
    assert result["markerRadius"] == 0
    assert result["markerHoverRadius"] == 0
    assert result["hasDashedSegments"] is False
    assert "Provisional" not in result["tooltip"][0]
    assert "Change unavailable across missing trading days" in result["tooltip"]
    assert "Provisional" not in result["summary"]
    assert "Current snapshot" in result["summary"]
    assert result["sparklinePaths"] == 1
    assert result["sparklineConnected"] is True
    assert result["sparklineSpansMissingHistory"] is True
    assert result["sparklineIsolatedPoints"] == 0
    assert result["sparklineDashed"] is False
    assert result["markerClipPadding"] >= 8
    assert result["invalidZeroAbsent"] and result["sourceUnchanged"]
    assert result["connectedAfterNavigation"] is True
    assert result["connectedAfterRefresh"] is True


@pytest.mark.parametrize(
    ("before", "after", "removed_hours"),
    [
        ("2026-09-18T03:14:21.048387Z", "2026-09-21T06:48:23.640233Z", 48),
        ("2026-09-18T16:00:00Z", "2026-09-21T16:00:00Z", 48),
        ("2026-09-04T16:00:00Z", "2026-09-08T16:00:00Z", 72),
        ("2026-10-30T16:00:00Z", "2026-11-02T17:00:00Z", 49),
    ],
    ids=["september-18-to-21-snapshots", "friday-to-monday", "labor-day-long-weekend", "dst-weekend"],
)
def test_weekends_and_long_weekends_have_zero_axis_width_and_no_line_break(page, before, after, removed_hours):
    from datetime import datetime, timedelta

    from adapters.market_data.market_calendar import NEW_YORK, closed_intervals_between

    start = datetime.fromisoformat(before)
    end = datetime.fromisoformat(after)
    intervals = closed_intervals_between(start.astimezone(NEW_YORK).date(), end.astimezone(NEW_YORK).date())
    closed = [{"start": left.isoformat(), "end": right.isoformat()} for left, right in intervals]
    weekend_at = (intervals[0][0] + timedelta(hours=1)).isoformat()
    result = page.evaluate(
        """async ({before, after, closed, weekendAt}) => {
            const {createMarketTimeAxis} = await import('/assets/modules/market-time.js');
            const axis = createMarketTimeAxis(closed.map(({start, end}) => ({start: Date.parse(start), end: Date.parse(end)})));
            const portfolio = {
                history: {1: [
                    {time: before, value: 10000},
                    {time: weekendAt, value: 10050},
                    {time: after, value: 10100},
                ]},
                users: {1: 'Weekend test'},
                market_closed_intervals: closed,
            };
            const originalFetch = window.fetch;
            const response = body => new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
            window.fetch = url => String(url) === '/api/leaderboard' ? Promise.resolve(response([]))
                : String(url) === '/api/portfolio-history' ? Promise.resolve(response(portfolio)) : originalFetch(url);
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const frames = chart.data.datasets[0].data;
                const first = frames.findIndex(frame => frame.time === Date.parse(before));
                const last = frames.findIndex(frame => frame.time === Date.parse(after));
                const elapsed = Date.parse(after) - Date.parse(before);
                const plotted = frames[last].x - frames[first].x;
                return {
                    removedHours: (elapsed - plotted) / 3600000,
                    plottedHours: plotted / 3600000,
                    connected: chart.getDatasetMeta(0).dataset.segments.some(segment => segment.start <= first && segment.end >= last),
                    weekendCoordinates: closed.map(({start, end}) => axis.compress(Date.parse(end)) - axis.compress(Date.parse(start))),
                    weekendTicks: chart.scales.x.ticks.some(tick => axis.isClosed(axis.decompress(tick.value))),
                    actualTimes: frames.filter(frame => frame.actual).map(frame => frame.time),
                    weekendValueAbsent: !frames.some(frame => frame.y === 10050),
                    sourceUnchanged: JSON.stringify(await fetch('/api/portfolio-history').then(response => response.json())) === JSON.stringify(portfolio),
                };
            } finally {
                window.fetch = originalFetch;
                await refreshLeaderboard();
            }
        }""",
        {"before": before, "after": after, "closed": closed, "weekendAt": weekend_at},
    )
    assert result["removedHours"] == removed_hours
    assert result["plottedHours"] == pytest.approx((end - start).total_seconds() / 3600 - removed_hours)
    assert result["connected"] is True
    assert result["weekendCoordinates"] == [0] * len(closed)
    assert result["weekendTicks"] is False
    assert result["actualTimes"] == [int(start.timestamp() * 1000), int(end.timestamp() * 1000)]
    assert result["weekendValueAbsent"] and result["sourceUnchanged"]


def test_leaderboard_chart_spaces_points_by_elapsed_time(page):
    result = page.evaluate(
        """() => {
            const scale = Chart.getChart('lbChart').scales.x;
            const start = Date.parse('2026-07-28T12:00:00+00:00');
            const oneDayLater = start + 86_400_000;
            const threeDaysLater = start + 259_200_000;
            const firstInterval = scale.getPixelForValue(oneDayLater) - scale.getPixelForValue(start);
            const thirdInterval = scale.getPixelForValue(threeDaysLater) - scale.getPixelForValue(oneDayLater);
            return { type: scale.type, ratio: firstInterval / thirdInterval };
        }"""
    )

    assert result["type"] == "linear"
    assert result["ratio"] == pytest.approx(0.5)


@pytest.mark.parametrize(
    ("start", "end", "closed", "expected"),
    [
        (
            "2026-07-28T16:00:00Z",
            "2026-07-31T16:00:00Z",
            [],
            ["2026-07-29T04:00:00.000Z", "2026-07-30T04:00:00.000Z", "2026-07-31T04:00:00.000Z"],
        ),
        (
            "2026-09-03T15:00:00Z",
            "2026-09-09T15:00:00Z",
            [{"start": "2026-09-05T04:00:00Z", "end": "2026-09-08T04:00:00Z"}],
            ["2026-09-04T04:00:00.000Z", "2026-09-08T04:00:00.000Z", "2026-09-09T04:00:00.000Z"],
        ),
        (
            "2026-10-29T15:00:00Z",
            "2026-11-03T15:00:00Z",
            [{"start": "2026-10-31T04:00:00Z", "end": "2026-11-02T05:00:00Z"}],
            ["2026-10-30T04:00:00.000Z", "2026-11-02T05:00:00.000Z", "2026-11-03T05:00:00.000Z"],
        ),
        (
            "2026-03-05T15:00:00Z",
            "2026-03-10T15:00:00Z",
            [{"start": "2026-03-07T05:00:00Z", "end": "2026-03-09T04:00:00Z"}],
            ["2026-03-06T05:00:00.000Z", "2026-03-09T04:00:00.000Z", "2026-03-10T04:00:00.000Z"],
        ),
        (
            "2026-07-28T15:00:00Z",
            "2026-07-28T16:00:00Z",
            [],
            ["2026-07-28T15:00:00.000Z"],
        ),
    ],
    ids=["weekdays", "holiday-weekend", "fall-dst", "spring-dst", "intraday"],
)
def test_market_time_axis_ticks_follow_whole_trading_days(page, start, end, closed, expected):
    result = page.evaluate(
        """async ({start, end, closed}) => {
            const {createMarketTimeAxis} = await import('/assets/modules/market-time.js');
            const axis = createMarketTimeAxis(closed.map(interval => ({
                start: Date.parse(interval.start), end: Date.parse(interval.end),
            })));
            const ticks = axis.ticks(axis.compress(Date.parse(start)), axis.compress(Date.parse(end)));
            return {
                dates: ticks.map(tick => new Date(axis.decompress(tick.value)).toISOString()),
                gaps: ticks.slice(1).map((tick, index) => tick.value - ticks[index].value),
            };
        }""",
        {"start": start, "end": end, "closed": closed},
    )

    assert result["dates"] == expected
    assert result["gaps"] == [86_400_000] * (len(expected) - 1)


def test_leaderboard_chart_uses_regular_trading_day_ticks_with_uneven_snapshot_density(page):
    from datetime import date

    from adapters.market_data.market_calendar import closed_intervals_between

    closed = [
        {"start": start.isoformat(), "end": end.isoformat()}
        for start, end in closed_intervals_between(date(2026, 8, 1), date(2026, 11, 1))
    ]
    result = page.evaluate(
        """async closed => {
            const {createMarketTimeAxis} = await import('/assets/modules/market-time.js');
            const axis = createMarketTimeAxis(closed.map(interval => ({
                start: Date.parse(interval.start), end: Date.parse(interval.end),
            })));
            const originalFetch = window.fetch;
            const times = [
                ...Array.from({length: 30}, (_, index) => new Date(Date.parse('2026-08-03T15:00:00Z')
                    + index * 60_000).toISOString()),
                '2026-08-04T15:00:00Z', '2026-08-15T15:00:00Z', '2026-09-03T15:00:00Z',
                '2026-09-04T15:00:00Z', '2026-09-07T15:00:00Z', '2026-09-08T15:00:00Z',
                '2026-10-16T15:00:00Z', '2026-10-30T15:00:00Z',
            ];
            const portfolio = {
                history: {1: times.map((time, index) => ({time, value: 10_000 + index * 10}))},
                users: {1: 'Taavet'},
                market_closed_intervals: closed,
            };
            const response = body => new Response(JSON.stringify(body), {
                status: 200, headers: {'Content-Type': 'application/json'},
            });
            window.fetch = url => {
                if (String(url) === '/api/leaderboard') return Promise.resolve(response([]));
                if (String(url) === '/api/portfolio-history') return Promise.resolve(response(portfolio));
                return originalFetch(url);
            };
            let result;
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const tickState = () => ({
                    gaps: chart.scales.x.ticks.slice(1).map((tick, index) =>
                        tick.value - chart.scales.x.ticks[index].value),
                    labels: chart.scales.x.ticks.map(tick => tick.label),
                    closed: chart.scales.x.ticks.some(tick => axis.isClosed(axis.decompress(tick.value))),
                });
                const scale = chart.scales.x;
                const frames = chart.data.datasets[0].data;
                const pixelAt = time => scale.getPixelForValue(frames.find(frame =>
                    frame.time === Date.parse(time)).x);
                result = {
                    initial: tickState(),
                    openDayWidth: pixelAt('2026-08-04T15:00:00Z') - pixelAt('2026-08-03T15:00:00Z'),
                    holidayWidth: pixelAt('2026-09-08T15:00:00Z') - pixelAt('2026-09-04T15:00:00Z'),
                    lastTwoWeeks: (pixelAt('2026-10-30T15:00:00Z') - pixelAt('2026-10-16T15:00:00Z'))
                        / (scale.right - scale.left),
                    closedSnapshotsDropped: ['2026-08-15T15:00:00Z', '2026-09-07T15:00:00Z']
                        .every(time => !frames.some(frame => frame.time === Date.parse(time))),
                    title: chart.options.scales.x.title.text,
                };
                chart.zoom(1.5);
                syncLbChartZoomState();
                result.zoomed = tickState();
                chart.pan({x: 40});
                syncLbChartZoomState();
                result.panned = tickState();
                document.getElementById('lb-chart-reset').click();
                result.reset = tickState();
                document.querySelector('[data-lb-chart-range="7D"]').click();
                result.sevenDays = tickState();
                document.querySelector('[data-lb-chart-range="30D"]').click();
                result.thirtyDays = tickState();
            } finally {
                window.fetch = originalFetch;
                document.querySelector('[data-lb-chart-range="ALL"]').click();
                await refreshLeaderboard();
            }
            return result;
        }""",
        closed,
    )

    assert result["initial"]["gaps"] == [9 * 86_400_000] * 6
    assert result["initial"]["labels"] == [
        "Aug 4, 2026",
        "Aug 17, 2026",
        "Aug 28, 2026",
        "Sep 11, 2026",
        "Sep 24, 2026",
        "Oct 7, 2026",
        "Oct 20, 2026",
    ]
    assert result["holidayWidth"] == pytest.approx(result["openDayWidth"])
    assert result["lastTwoWeeks"] == pytest.approx(7 / 60)
    assert result["closedSnapshotsDropped"] is True
    assert result["title"] == "Trading days · weekends and NYSE holidays excluded"
    assert result["reset"] == result["initial"]
    for state in ("initial", "zoomed", "panned", "reset", "sevenDays", "thirtyDays"):
        assert result[state]["closed"] is False
        assert result[state]["gaps"], (state, result[state])
        assert len(set(result[state]["gaps"])) == 1
        assert result[state]["gaps"][0] % 86_400_000 == 0


def test_leaderboard_chart_hides_only_october_26_to_28_without_changing_source_history(page):
    from datetime import date

    from adapters.market_data.market_calendar import closed_intervals_between

    closed = [
        {"start": start.isoformat(), "end": end.isoformat()}
        for start, end in closed_intervals_between(date(2026, 10, 19), date(2026, 11, 4))
    ]
    result = page.evaluate(
        """async closed => {
            const originalFetch = window.fetch;
            const visible = [
                '2026-10-19T15:00:00Z', '2026-10-20T15:00:00Z', '2026-10-21T15:00:00Z',
                '2026-10-22T15:00:00Z', '2026-10-23T15:00:00Z', '2026-10-24T03:59:59.999Z',
                '2026-10-29T04:00:00Z', '2026-10-29T15:00:00Z', '2026-10-30T15:00:00Z',
                '2026-11-02T16:00:00Z', '2026-11-03T16:00:00Z', '2026-11-04T16:00:00Z',
            ];
            const hidden = [
                '2026-10-26T04:00:00Z', '2026-10-26T15:00:00Z', '2026-10-27T15:00:00Z',
                '2026-10-28T15:00:00Z', '2026-10-29T03:59:59.999Z',
            ];
            const times = [...visible, ...hidden].sort();
            const portfolio = {
                history: {1: times.map((time, index) => ({time, value: 10_000 + index * 10}))},
                users: {1: 'Taavet'},
                market_closed_intervals: closed,
            };
            const response = body => new Response(JSON.stringify(body), {
                status: 200, headers: {'Content-Type': 'application/json'},
            });
            window.fetch = url => {
                if (String(url) === '/api/leaderboard') return Promise.resolve(response([]));
                if (String(url) === '/api/portfolio-history') return Promise.resolve(response(portfolio));
                return originalFetch(url);
            };
            let result;
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const frames = chart.data.datasets[0].data;
                const xAt = time => frames.find(frame => frame.time === Date.parse(time)).x;
                const description = () => document.getElementById('lb-chart-description').textContent;
                result = {
                    visible: visible.every(time => frames.some(frame => frame.time === Date.parse(time))),
                    hidden: hidden.every(time => !frames.some(frame => frame.time === Date.parse(time))),
                    normalGap: xAt('2026-10-23T15:00:00Z') - xAt('2026-10-22T15:00:00Z'),
                    collapsedGap: xAt('2026-10-29T15:00:00Z') - xAt('2026-10-23T15:00:00Z'),
                    description: description(),
                    labels: chart.scales.x.ticks.map(tick => tick.label),
                };
                const player = document.getElementById('lb-chart-player');
                player.value = '1';
                player.dispatchEvent(new Event('change', {bubbles: true}));
                document.querySelector('[data-lb-chart-range="7D"]').click();
                await refreshLeaderboard();
                result.focusedDescription = description();
                result.refreshedHidden = chart.data.datasets[0].data
                    .every(frame => !hidden.some(time => frame.time === Date.parse(time)));
                result.sourceUnchanged = JSON.stringify(await fetch('/api/portfolio-history')
                    .then(response => response.json())) === JSON.stringify(portfolio);
            } finally {
                window.fetch = originalFetch;
                const player = document.getElementById('lb-chart-player');
                player.value = '';
                player.dispatchEvent(new Event('change', {bubbles: true}));
                document.querySelector('[data-lb-chart-range="ALL"]').click();
                await refreshLeaderboard();
            }
            return result;
        }""",
        closed,
    )

    assert result["visible"] is True
    assert result["hidden"] is True
    assert result["normalGap"] == 86_400_000
    assert result["collapsedGap"] == result["normalGap"]
    assert "26–28 Oct 2026 hidden from this chart only; stored history is unchanged." in result["description"]
    assert "26–28 Oct 2026 hidden from this chart only; stored history is unchanged." in result["focusedDescription"]
    assert not {"Oct 26, 2026", "Oct 27, 2026", "Oct 28, 2026"}.intersection(result["labels"])
    assert result["refreshedHidden"] is True
    assert result["sourceUnchanged"] is True


def test_leaderboard_chart_date_labels_stay_on_market_dates_in_a_western_timezone(page):
    session = page.context.new_cdp_session(page)
    try:
        session.send("Emulation.setTimezoneOverride", {"timezoneId": "America/Los_Angeles"})
        result = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                const tick = chart.scales.x.ticks[0];
                return {
                    label: chart.options.scales.x.ticks.callback(tick.value),
                    localDate: new Date(tick.value).toLocaleDateString('en-US', {
                        year: 'numeric', month: 'short', day: 'numeric',
                    }),
                };
            }"""
        )
    finally:
        session.send("Emulation.setTimezoneOverride", {"timezoneId": ""})
        session.detach()

    assert result["label"] == "Jul 29, 2026"
    assert result["localDate"] == "Jul 28, 2026"


def test_leaderboard_chart_collapses_market_closed_days(page):
    result = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const thursday = '2026-09-03T15:00:00+00:00';
            const friday = '2026-09-04T15:00:00+00:00';
            const saturday = '2026-09-05T15:00:00+00:00';
            const monday = '2026-09-07T15:00:00+00:00';
            const weekend = {
                start: '2026-09-05T04:00:00+00:00',
                end: '2026-09-07T04:00:00+00:00',
            };
            const rankings = [{
                user_id: 1,
                username: 'taavet',
                display_name: 'Taavet',
                user_type: 'human',
                decision_architecture: 'single_model',
                rank: 1,
                total_value: 10_300,
                holdings_value: 0,
                cash_balance: 10_300,
                pnl_percent: 3,
            }];
            const portfolio = {
                history: {
                    1: [
                        {time: thursday, value: 10_000, pnl: 0, pnl_percent: 0},
                        {time: friday, value: 10_100, pnl: 100, pnl_percent: 1},
                        {time: saturday, value: 10_100, pnl: 100, pnl_percent: 1},
                        {time: monday, value: 10_200, pnl: 200, pnl_percent: 2},
                    ],
                },
                users: {1: 'Taavet'},
                market_closed_intervals: [weekend],
            };
            const response = body => new Response(JSON.stringify(body), {
                status: 200,
                headers: {'Content-Type': 'application/json'},
            });
            let chartState;
            window.fetch = url => {
                if (String(url) === '/api/leaderboard') return Promise.resolve(response(rankings));
                if (String(url) === '/api/portfolio-history') return Promise.resolve(response(portfolio));
                return originalFetch(url);
            };
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const scale = chart.scales.x;
                const frames = chart.data.datasets[0].data;
                const compressedByTime = Object.fromEntries(frames.map(frame => [frame.time, frame.x]));
                const seam = Date.parse(weekend.start);
                const tickLabel = chart.options.scales.x.ticks.callback;
                chartState = {
                    saturdayDropped: compressedByTime[Date.parse(saturday)] === undefined,
                    openDayWidth: scale.getPixelForValue(compressedByTime[Date.parse(friday)])
                        - scale.getPixelForValue(compressedByTime[Date.parse(thursday)]),
                    weekendWidth: scale.getPixelForValue(compressedByTime[Date.parse(monday)])
                        - scale.getPixelForValue(compressedByTime[Date.parse(friday)]),
                    seamLabel: new Date(tickLabel(seam)).toLocaleDateString(),
                    expectedMondayLabel: new Date(Date.parse(weekend.end)).toLocaleDateString(),
                };
            } finally {
                window.fetch = originalFetch;
                await refreshLeaderboard();
            }
            return chartState;
        }"""
    )

    assert result["saturdayDropped"] is True
    assert result["weekendWidth"] == pytest.approx(result["openDayWidth"])
    assert result["seamLabel"] == result["expectedMondayLabel"]


def test_portfolio_chart_hides_native_legend_and_exposes_a_ranked_direct_focus_legend(page):
    result = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            return {
                leaderboardOrder: lbData.map(player => player.user_id),
                legendDisplayed: chart.options.plugins.legend.display,
                selectorOptions: [...document.getElementById('lb-chart-player').options]
                    .map(option => ({value: option.value, text: option.text})),
                directLegend: [...document.querySelectorAll('#lb-chart-legend button')].map(button => ({
                    value: button.dataset.lbChartPlayer,
                    text: button.textContent,
                    pressed: button.getAttribute('aria-pressed'),
                    colorIndex: button.querySelector('.portfolio-chart-legend-swatch')?.dataset.chartColor || null,
                })),
                datasetIds: chart.data.datasets.map(dataset => dataset.portfolioUserId),
                datasetColorIndexes: chart.data.datasets.map(dataset => dataset.portfolioColorIndex),
            };
        }"""
    )

    assert result == {
        "leaderboardOrder": [3, 1, 2],
        "legendDisplayed": False,
        "selectorOptions": [
            {"value": "", "text": "All players"},
            {"value": "1", "text": "#1 Taavet"},
            {"value": "2", "text": "#2 Indexer"},
            {"value": "3", "text": "#3 Running AI"},
        ],
        "directLegend": [
            {"value": "", "text": "All players", "pressed": "true", "colorIndex": None},
            {"value": "1", "text": "#1 Taavet", "pressed": "false", "colorIndex": "0"},
            {"value": "2", "text": "#2 Indexer", "pressed": "false", "colorIndex": "1"},
            {"value": "3", "text": "#3 Running AI", "pressed": "false", "colorIndex": "2"},
        ],
        "datasetIds": ["1", "2", "3"],
        "datasetColorIndexes": [0, 1, 2],
    }


def test_portfolio_chart_ranked_legend_focuses_one_player_and_restores_all_players(page):
    try:
        page.click('#lb-chart-legend button[data-lb-chart-player="2"]')
        focused = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                return {
                    visibleIds: chart.data.datasets
                        .filter((_, index) => chart.isDatasetVisible(index))
                        .map(dataset => dataset.portfolioUserId),
                    selectorValue: document.getElementById('lb-chart-player').value,
                    pressedValues: [...document.querySelectorAll('#lb-chart-legend button')]
                        .filter(button => button.getAttribute('aria-pressed') === 'true')
                        .map(button => button.dataset.lbChartPlayer),
                    announcement: document.getElementById('lb-chart-announcements').textContent,
                };
            }"""
        )
        page.click('#lb-chart-legend button[data-lb-chart-player=""]')
        restored = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                return {
                    visibleIds: chart.data.datasets
                        .filter((_, index) => chart.isDatasetVisible(index))
                        .map(dataset => dataset.portfolioUserId),
                    selectorValue: document.getElementById('lb-chart-player').value,
                    pressedValues: [...document.querySelectorAll('#lb-chart-legend button')]
                        .filter(button => button.getAttribute('aria-pressed') === 'true')
                        .map(button => button.dataset.lbChartPlayer),
                    announcement: document.getElementById('lb-chart-announcements').textContent,
                };
            }"""
        )
    finally:
        page.select_option("#lb-chart-player", "")

    assert focused == {
        "visibleIds": ["2"],
        "selectorValue": "2",
        "pressedValues": ["2"],
        "announcement": "Showing Indexer only.",
    }
    assert restored == {
        "visibleIds": ["1", "2", "3"],
        "selectorValue": "",
        "pressedValues": [""],
        "announcement": "Showing all players.",
    }


def test_portfolio_chart_hover_emphasizes_the_nearest_line_and_restores_all_lines(page):
    page.wait_for_function("() => Chart.getChart('lbChart')?.data.datasets.length === 3")
    canvas = page.locator("#lbChart")
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    assert box is not None
    target = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const rect = chart.canvas.getBoundingClientRect();
            const datasetIndex = chart.data.datasets.findIndex(dataset => dataset.portfolioUserId === '3');
            const firstDataIndex = chart.data.datasets[datasetIndex].data.findIndex(point =>
                point.x === Date.parse('2026-07-28T12:00:00+00:00'));
            const laterDataIndex = chart.data.datasets[datasetIndex].data.findIndex(point =>
                point.x === Date.parse('2026-07-29T12:00:00+00:00'));
            const points = chart.getDatasetMeta(datasetIndex).data;
            const x = (points[firstDataIndex].x + points[laterDataIndex].x) / 2;
            // Mouse events arrive at integer client coordinates. Interpolate at that actual x.
            const clientX = Math.round(rect.left + x / chart.width * rect.width);
            const pixelX = (clientX - rect.left) / rect.width * chart.width;
            const point = chart.getDatasetMeta(datasetIndex).dataset.interpolate({x: pixelX}, 'x');
            const clientY = Math.round(rect.top + point.y / chart.height * rect.height);
            return {x: clientX, y: clientY};
        }"""
    )

    page.mouse.move(target["x"], target["y"])
    page.wait_for_function(
        """() => {
            const datasets = Chart.getChart('lbChart').data.datasets;
            const highlighted = datasets.find(dataset => dataset.portfolioUserId === '3');
            return highlighted.borderWidth === 4
                && datasets.filter(dataset => dataset !== highlighted).every(dataset => dataset.borderWidth === 1);
        }"""
    )
    highlighted = page.evaluate(
        """() => Chart.getChart('lbChart').data.datasets.map(dataset => ({
            playerId: dataset.portfolioUserId,
            borderWidth: dataset.borderWidth,
            borderColor: dataset.borderColor,
        }))"""
    )

    page.mouse.move(box["x"] + box["width"] + 20, box["y"] + 20)
    page.wait_for_function(
        """() => Chart.getChart('lbChart').data.datasets
            .every(dataset => dataset.borderWidth === 2 && /^#[0-9a-f]{6}$/i.test(dataset.borderColor))"""
    )
    restored = page.evaluate(
        """() => Chart.getChart('lbChart').data.datasets.map(dataset => ({
            playerId: dataset.portfolioUserId,
            borderWidth: dataset.borderWidth,
            borderColor: dataset.borderColor,
        }))"""
    )

    assert next(dataset for dataset in highlighted if dataset["playerId"] == "3") == {
        "playerId": "3",
        "borderWidth": 4,
        "borderColor": "#9a6700",
    }
    assert all(dataset["borderWidth"] == 1 for dataset in highlighted if dataset["playerId"] != "3")
    assert all(dataset["borderWidth"] == 2 for dataset in restored)
    assert (
        page.text_content("#lb-chart-hint")
        == "Hover a line to highlight it · Ctrl/⌘ + scroll or pinch to zoom · drag to pan"
    )


def test_portfolio_chart_has_no_point_markers_when_idle_hovered_focused_or_refreshed(page):
    result = page.evaluate(
        """async () => {
            const chart = Chart.getChart('lbChart');
            const player = document.getElementById('lb-chart-player');
            const hasNoMarkers = () => chart.data.datasets.every((dataset, index) =>
                dataset.pointRadius === 0 && dataset.pointHoverRadius === 0
                && chart.getDatasetMeta(index).data.every(point => point.options.radius === 0 && point.options.hoverRadius === 0));
            const result = {idle: hasNoMarkers()};
            try {
                const index = chart.data.datasets[0].data.findIndex(point => point.actual);
                const point = chart.getDatasetMeta(0).data[index];
                const active = [{datasetIndex: 0, index}];
                chart.setActiveElements(active);
                chart.tooltip.setActiveElements(active, {x: point.x, y: point.y});
                chart.update('none');
                result.hovered = hasNoMarkers();
                result.tooltipAvailable = chart.tooltip.dataPoints.length > 0;
                player.value = '2';
                player.dispatchEvent(new Event('change', {bubbles: true}));
                result.focused = hasNoMarkers();
                await refreshLeaderboard();
                result.refreshed = hasNoMarkers();
                return result;
            } finally {
                chart.setActiveElements([]);
                chart.tooltip.setActiveElements([], {x: 0, y: 0});
                player.value = '';
                player.dispatchEvent(new Event('change', {bubbles: true}));
                chart.update('none');
            }
        }"""
    )
    assert result == {"idle": True, "hovered": True, "tooltipAvailable": True, "focused": True, "refreshed": True}


def test_portfolio_chart_uses_unique_colour_matched_legend_entries_for_a_large_league(page):
    result = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const at = '2026-08-01T12:00:00+00:00';
            const rankings = Array.from({length: 12}, (_, index) => ({
                user_id: 100 + index,
                username: `player-${index + 1}`,
                display_name: `Player ${index + 1}`,
                user_type: 'llm_agent',
                decision_architecture: 'single_model',
                rank: index + 1,
                total_value: 10_000 + index,
                holdings_value: 0,
                cash_balance: 10_000 + index,
                pnl_percent: index / 10,
            })).reverse();
            const orderedRankings = [...rankings].reverse();
            const portfolio = {
                history: Object.fromEntries(orderedRankings.map(player => [String(player.user_id), [{
                    time: at,
                    value: player.total_value,
                    pnl: player.total_value - 10_000,
                    pnl_percent: player.pnl_percent,
                }]])),
                users: Object.fromEntries(orderedRankings.map(player => [String(player.user_id), player.display_name])),
            };
            const response = body => new Response(JSON.stringify(body), {
                status: 200,
                headers: {'Content-Type': 'application/json'},
            });
            let chartState;
            window.fetch = url => {
                if (String(url) === '/api/leaderboard') return Promise.resolve(response(rankings));
                if (String(url) === '/api/portfolio-history') return Promise.resolve(response(portfolio));
                return originalFetch(url);
            };
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                const datasetIndexes = Object.fromEntries(chart.data.datasets.map(dataset => [
                    dataset.portfolioUserId,
                    dataset.portfolioColorIndex,
                ]));
                const legend = [...document.querySelectorAll('#lb-chart-legend button')].map(button => ({
                    playerId: button.dataset.lbChartPlayer,
                    label: button.textContent,
                    colorIndex: button.querySelector('.portfolio-chart-legend-swatch')?.dataset.chartColor || null,
                }));
                chartState = {
                    legendLabels: legend.map(entry => entry.label),
                    uniqueDatasetColours: new Set(Object.values(datasetIndexes)).size,
                    datasetCount: chart.data.datasets.length,
                    legendColoursMatch: legend.slice(1).every(entry =>
                        Number(entry.colorIndex) === datasetIndexes[entry.playerId]),
                };
            } finally {
                window.fetch = originalFetch;
                await refreshLeaderboard();
            }
            return chartState;
        }"""
    )

    assert result == {
        "legendLabels": ["All players", *[f"#{rank} Player {rank}" for rank in range(1, 13)]],
        "uniqueDatasetColours": 12,
        "datasetCount": 12,
        "legendColoursMatch": True,
    }


def test_leaderboard_chart_keeps_all_accounts_in_the_visible_y_range(page):
    result = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const values = chart.data.datasets.flatMap(dataset => dataset.data.map(point => point.y).filter(Number.isFinite));
            return {
                datasetCount: chart.data.datasets.length,
                visibleDatasetCount: chart.data.datasets.filter((_, index) => chart.isDatasetVisible(index)).length,
                renderedSeriesCount: chart.data.datasets.filter((_, index) => chart.getDatasetMeta(index).data.some(point => !point.skip)).length,
                valueMin: Math.min(...values),
                valueMax: Math.max(...values),
                axisMin: chart.scales.y.min,
                axisMax: chart.scales.y.max,
            };
        }"""
    )

    assert result["datasetCount"] == len(page.evaluate("() => lbData"))
    assert result["visibleDatasetCount"] == result["datasetCount"]
    assert result["renderedSeriesCount"] == result["datasetCount"]
    assert result["axisMin"] < result["valueMin"]
    assert result["axisMax"] > result["valueMax"]


def test_portfolio_chart_player_focus_fits_visible_y_axis_and_can_restore_all_players(page):
    try:
        page.select_option("#lb-chart-player", "2")
        focused = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                const visible = chart.data.datasets.filter((_, index) => chart.isDatasetVisible(index));
                return {
                    visibleIds: visible.map(dataset => dataset.portfolioUserId),
                    focusedValues: visible.flatMap(dataset => dataset.data.map(point => point.y).filter(Number.isFinite)),
                    allValues: chart.data.datasets.flatMap(dataset => dataset.data.map(point => point.y).filter(Number.isFinite)),
                    axisMin: chart.scales.y.min,
                    axisMax: chart.scales.y.max,
                    summary: document.getElementById('lb-chart-summary').textContent,
                    canvasLabel: document.getElementById('lbChart').getAttribute('aria-label'),
                };
            }"""
        )

        page.select_option("#lb-chart-player", "")
        restored = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                const values = chart.data.datasets.flatMap(dataset => dataset.data.map(point => point.y).filter(Number.isFinite));
                return {
                    visibleIds: chart.data.datasets
                        .filter((_, index) => chart.isDatasetVisible(index))
                        .map(dataset => dataset.portfolioUserId),
                    axisMin: chart.scales.y.min,
                    axisMax: chart.scales.y.max,
                    valueMin: Math.min(...values),
                    valueMax: Math.max(...values),
                    summaryHidden: document.getElementById('lb-chart-summary').hidden,
                };
            }"""
        )
    finally:
        page.select_option("#lb-chart-player", "")

    assert focused["visibleIds"] == ["2"]
    assert focused["summary"] == "Indexer: $10,100.00 · +1.00% · #2 · Current snapshot"
    assert focused["canvasLabel"] == "Portfolio value chart for Indexer"
    assert focused["axisMin"] < min(focused["focusedValues"])
    assert focused["axisMax"] > max(focused["focusedValues"])
    assert focused["axisMin"] > min(focused["allValues"])
    assert focused["axisMax"] < max(focused["allValues"])
    assert restored["visibleIds"] == ["1", "2", "3"]
    assert restored["axisMin"] < restored["valueMin"]
    assert restored["axisMax"] > restored["valueMax"]
    assert restored["summaryHidden"] is True


def test_portfolio_chart_tooltip_ranks_observed_values_and_excludes_missing_history(page):
    result = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const tooltip = chart.options.plugins.tooltip;
            const at = Date.parse('2026-07-29T12:00:00+00:00');
            const initialAt = Date.parse('2026-07-28T12:00:00+00:00');
            const contextsAt = time => chart.data.datasets.map((dataset, datasetIndex) => {
                const raw = dataset.data.find(point => point.x === time);
                return {dataset, datasetIndex, raw, parsed: {x: raw.x, y: raw.y}};
            });
            const rows = contextsAt(at).filter(tooltip.filter).sort(tooltip.itemSort);
            const initialRows = contextsAt(initialAt).filter(tooltip.filter).sort(tooltip.itemSort);
            return {
                expectedTitle: new Date(at).toLocaleString(),
                title: tooltip.callbacks.title(rows),
                labels: rows.map(tooltip.callbacks.label),
                labelColors: rows.map(tooltip.callbacks.labelTextColor),
                initialOrder: initialRows.map(row => row.dataset.label),
                observedAt: new Date(initialAt).toLocaleString(),
            };
        }"""
    )

    assert result["title"] == result["expectedTitle"]
    assert result["labels"] == [
        "#1 Running AI: $10,400.00 (+$500.00 +5.05%)",
        "#2 Taavet: $10,100.00 (+$100.00 +1.00%)",
    ]
    assert result["labelColors"] == ["#1a7f37", "#1a7f37"]
    assert result["initialOrder"] == ["Taavet", "Indexer", "Running AI"]


def test_leaderboard_chart_ends_at_the_table_valuation(page):
    page.wait_for_function("() => Chart.getChart('lbChart')?.data.datasets.length === lbData.length")
    result = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const valuesByUsername = Object.fromEntries(lbData.flatMap(row => [
                [row.username, Number(row.total_value)],
                [row.display_name, Number(row.total_value)],
            ]));
            const values = chart.data.datasets.map(dataset => ({
                username: dataset.label,
                chartValue: dataset.data.at(-1).y,
                tableValue: valuesByUsername[dataset.label],
            }));
            return {values, mismatches: values.filter(row => row.chartValue !== row.tableValue)};
        }"""
    )

    assert result["values"]
    assert result["mismatches"] == []


def test_unchanged_websocket_messages_preserve_chart_instance_and_zoom(page):
    result = page.evaluate(
        """async () => {
            const chart = Chart.getChart('lbChart');
            chart.zoom(1.5);
            syncLbChartZoomState();
            const before = {chart, min: chart.scales.x.min, max: chart.scales.x.max};
            handleWebSocketMessage({type: 'LEADERBOARD_UPDATE'});
            await leaderboardRefreshInFlight;
            const result = {
                sameInstance: Chart.getChart('lbChart') === before.chart,
                min: chart.scales.x.min,
                max: chart.scales.x.max,
                beforeMin: before.min,
                beforeMax: before.max,
            };
            document.getElementById('lb-chart-reset').click();
            return result;
        }"""
    )

    assert result["sameInstance"] is True
    assert result["min"] == pytest.approx(result["beforeMin"])
    assert result["max"] == pytest.approx(result["beforeMax"])


def test_leaderboard_chart_zoom_pan_and_reset(page):
    result = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const reset = document.getElementById('lb-chart-reset');
            const configured = Boolean(chart.options.plugins.zoom?.zoom.wheel.enabled)
                && Boolean(chart.options.plugins.zoom?.zoom.pinch.enabled)
                && Boolean(chart.options.plugins.zoom?.pan.enabled);
            const wheelModifier = chart.options.plugins.zoom?.zoom.wheel.modifierKey;
            const initiallyDisabled = reset.disabled;
            chart.zoom(1.5);
            syncLbChartZoomState();
            const zoomed = {min: chart.scales.x.min, max: chart.scales.x.max};
            chart.pan({x: 40});
            syncLbChartZoomState();
            const panned = Math.abs(chart.scales.x.min - zoomed.min) > 1
                || Math.abs(chart.scales.x.max - zoomed.max) > 1;
            const enabledAfterNavigation = !reset.disabled && chart.isZoomedOrPanned();
            reset.click();
            return {
                configured,
                wheelModifier,
                initiallyDisabled,
                panned,
                enabledAfterNavigation,
                disabledAfterReset: reset.disabled,
                zoomedAfterReset: chart.isZoomedOrPanned(),
            };
        }"""
    )

    assert result == {
        "configured": True,
        "wheelModifier": "ctrl",
        "initiallyDisabled": True,
        "panned": True,
        "enabledAfterNavigation": True,
        "disabledAfterReset": True,
        "zoomedAfterReset": False,
    }


def test_portfolio_chart_preserves_focus_range_and_colours_during_websocket_refresh(page):
    result = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const [rankings, portfolio] = await Promise.all([
                originalFetch('/api/leaderboard').then(response => response.json()),
                originalFetch('/api/portfolio-history').then(response => response.json()),
            ]);
            const player = document.getElementById('lb-chart-player');
            const allRange = document.querySelector('[data-lb-chart-range="ALL"]');
            const thirtyDayRange = document.querySelector('[data-lb-chart-range="30D"]');
            player.value = '2';
            player.dispatchEvent(new Event('change', {bubbles: true}));
            thirtyDayRange.click();
            const before = Chart.getChart('lbChart');
            const beforeColors = Object.fromEntries(
                before.data.datasets.map(dataset => [dataset.portfolioUserId, dataset.borderColor]),
            );
            const legendColors = () => Object.fromEntries(
                [...document.querySelectorAll('#lb-chart-legend button[data-lb-chart-player]')]
                    .filter(button => button.dataset.lbChartPlayer)
                    .map(button => [
                        button.dataset.lbChartPlayer,
                        button.querySelector('.portfolio-chart-legend-swatch').dataset.chartColor,
                    ]),
            );
            const beforeLegendColors = legendColors();
            const response = body => new Response(JSON.stringify(body), {
                status: 200,
                headers: {'Content-Type': 'application/json'},
            });
            window.fetch = (url, options) => {
                if (String(url) === '/api/leaderboard') return Promise.resolve(response([...rankings].reverse()));
                if (String(url) === '/api/portfolio-history') {
                    return Promise.resolve(response({
                        history: Object.fromEntries([...Object.entries(portfolio.history)].reverse()),
                        users: Object.fromEntries([...Object.entries(portfolio.users)].reverse()),
                    }));
                }
                return originalFetch(url, options);
            };
            let result;
            try {
                handleWebSocketMessage({type: 'LEADERBOARD_UPDATE'});
                await leaderboardRefreshInFlight;
                const chart = Chart.getChart('lbChart');
                result = {
                    sameInstance: chart === before,
                    beforeColors,
                    afterColors: Object.fromEntries(
                        chart.data.datasets.map(dataset => [dataset.portfolioUserId, dataset.borderColor]),
                    ),
                    beforeLegendColors,
                    afterLegendColors: legendColors(),
                    activeLegendIds: [...document.querySelectorAll('#lb-chart-legend button[aria-pressed="true"]')]
                        .map(button => button.dataset.lbChartPlayer),
                    playerValue: player.value,
                    selectedRange: document.querySelector('[data-lb-chart-range][aria-pressed="true"]').dataset.lbChartRange,
                    visibleIds: chart.data.datasets
                        .filter((_, index) => chart.isDatasetVisible(index))
                        .map(dataset => dataset.portfolioUserId),
                    datasetIds: chart.data.datasets.map(dataset => dataset.portfolioUserId),
                };
            } finally {
                window.fetch = originalFetch;
                player.value = '';
                player.dispatchEvent(new Event('change', {bubbles: true}));
                allRange.click();
                await refreshLeaderboard();
            }
            return result;
        }"""
    )

    assert result["sameInstance"] is True
    assert result["beforeColors"] == result["afterColors"]
    assert result["beforeLegendColors"] == result["afterLegendColors"]
    assert result["activeLegendIds"] == ["2"]
    assert result["playerValue"] == "2"
    assert result["selectedRange"] == "30D"
    assert result["visibleIds"] == ["2"]
    assert result["datasetIds"] == ["1", "2", "3"]


def test_portfolio_chart_resets_focus_when_the_selected_player_disappears(page):
    result = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const [rankings, portfolio] = await Promise.all([
                originalFetch('/api/leaderboard').then(response => response.json()),
                originalFetch('/api/portfolio-history').then(response => response.json()),
            ]);
            const player = document.getElementById('lb-chart-player');
            player.value = '2';
            player.dispatchEvent(new Event('change', {bubbles: true}));
            const response = body => new Response(JSON.stringify(body), {
                status: 200,
                headers: {'Content-Type': 'application/json'},
            });
            window.fetch = (url, options) => {
                if (String(url) === '/api/leaderboard') {
                    return Promise.resolve(response(rankings.filter(ranking => ranking.user_id !== 2)));
                }
                if (String(url) === '/api/portfolio-history') {
                    return Promise.resolve(response({
                        history: Object.fromEntries(
                            Object.entries(portfolio.history).filter(([playerId]) => playerId !== '2'),
                        ),
                        users: Object.fromEntries(
                            Object.entries(portfolio.users).filter(([playerId]) => playerId !== '2'),
                        ),
                    }));
                }
                return originalFetch(url, options);
            };
            let result;
            try {
                await refreshLeaderboard();
                const chart = Chart.getChart('lbChart');
                result = {
                    playerValue: player.value,
                    optionValues: [...player.options].map(option => option.value),
                    visibleIds: chart.data.datasets
                        .filter((_, index) => chart.isDatasetVisible(index))
                        .map(dataset => dataset.portfolioUserId),
                    summaryHidden: document.getElementById('lb-chart-summary').hidden,
                    canvasLabel: document.getElementById('lbChart').getAttribute('aria-label'),
                    announcement: document.getElementById('lb-chart-announcements').textContent,
                };
            } finally {
                window.fetch = originalFetch;
                await refreshLeaderboard();
            }
            return result;
        }"""
    )

    assert result == {
        "playerValue": "",
        "optionValues": ["", "1", "3"],
        "visibleIds": ["1", "3"],
        "summaryHidden": True,
        "canvasLabel": "Portfolio value comparison chart for all players",
        "announcement": "The selected player is no longer available. Showing all players.",
    }


def test_portfolio_chart_has_loading_empty_error_and_retry_states(page):
    page.evaluate(
        """() => {
            const originalFetch = window.fetch;
            window.portfolioHistoryMode = 'pending';
            window.fetch = async (url, options) => {
                if (String(url) !== '/api/portfolio-history') return originalFetch(url, options);
                if (window.portfolioHistoryMode === 'empty') {
                    return new Response(JSON.stringify({history: {}, users: {}}), {
                        status: 200,
                        headers: {'Content-Type': 'application/json'},
                    });
                }
                if (window.portfolioHistoryMode === 'error') {
                    return new Response(JSON.stringify({error: 'History is unavailable'}), {
                        status: 503,
                        headers: {'Content-Type': 'application/json'},
                    });
                }
                if (window.portfolioHistoryMode === 'pending') {
                    return new Promise(resolve => {
                        window.resolvePortfolioHistory = () => resolve(originalFetch(url, options));
                    });
                }
                return originalFetch(url, options);
            };
            window.restorePortfolioHistoryFetch = async () => {
                window.portfolioHistoryMode = 'normal';
                window.resolvePortfolioHistory?.();
                await window.pendingPortfolioChartRefresh?.catch(() => {});
                window.fetch = originalFetch;
                delete window.portfolioHistoryMode;
                delete window.resolvePortfolioHistory;
                delete window.pendingPortfolioChartRefresh;
                if (!Chart.getChart('lbChart')) await refreshLeaderboard();
            };
        }"""
    )
    try:
        page.evaluate("() => { window.pendingPortfolioChartRefresh = refreshLeaderboard(); }")
        page.wait_for_function(
            "() => document.getElementById('lb-chart-status').textContent === 'Refreshing portfolio history…'"
        )
        loading = page.evaluate(
            """() => ({
                busy: document.getElementById('lbChart').getAttribute('aria-busy'),
                playerDisabled: document.getElementById('lb-chart-player').disabled,
                rangesDisabled: [...document.querySelectorAll('[data-lb-chart-range]')].every(button => button.disabled),
            })"""
        )

        page.evaluate(
            """async () => {
                window.portfolioHistoryMode = 'normal';
                window.resolvePortfolioHistory();
                await window.pendingPortfolioChartRefresh;
            }"""
        )
        page.wait_for_function("() => !document.getElementById('lb-chart-status').textContent")

        empty = page.evaluate(
            """async () => {
                window.portfolioHistoryMode = 'empty';
                await refreshLeaderboard();
                return {
                    chartExists: Boolean(Chart.getChart('lbChart')),
                    status: document.getElementById('lb-chart-status').textContent,
                    state: document.getElementById('lb-chart-status').dataset.state,
                    retryHidden: document.getElementById('lb-chart-retry').hidden,
                    playerDisabled: document.getElementById('lb-chart-player').disabled,
                    rangesDisabled: [...document.querySelectorAll('[data-lb-chart-range]')].every(button => button.disabled),
                    resetDisabled: document.getElementById('lb-chart-reset').disabled,
                };
            }"""
        )

        error = page.evaluate(
            """async () => {
                window.portfolioHistoryMode = 'error';
                await refreshLeaderboard();
                return {
                    status: document.getElementById('lb-chart-status').textContent,
                    state: document.getElementById('lb-chart-status').dataset.state,
                    retryVisible: !document.getElementById('lb-chart-retry').hidden,
                    playerDisabled: document.getElementById('lb-chart-player').disabled,
                    rangesDisabled: [...document.querySelectorAll('[data-lb-chart-range]')].every(button => button.disabled),
                    resetDisabled: document.getElementById('lb-chart-reset').disabled,
                };
            }"""
        )

        page.evaluate("() => { window.portfolioHistoryMode = 'normal'; }")
        page.click("#lb-chart-retry")
        page.wait_for_function(
            """() => Boolean(Chart.getChart('lbChart'))
                && !document.getElementById('lb-chart-status').textContent
                && document.getElementById('lb-chart-retry').hidden"""
        )
        recovered = page.evaluate(
            """() => ({
                busy: document.getElementById('lbChart').getAttribute('aria-busy'),
                playerDisabled: document.getElementById('lb-chart-player').disabled,
                rangesDisabled: [...document.querySelectorAll('[data-lb-chart-range]')].every(button => button.disabled),
            })"""
        )
    finally:
        page.evaluate("() => window.restorePortfolioHistoryFetch?.()")

    assert loading == {"busy": "true", "playerDisabled": False, "rangesDisabled": False}
    assert empty == {
        "chartExists": False,
        "status": "No portfolio history is available yet. Check back after the first valuation.",
        "state": "empty",
        "retryHidden": True,
        "playerDisabled": True,
        "rangesDisabled": True,
        "resetDisabled": True,
    }
    assert error == {
        "status": "Couldn’t load portfolio history. Please try again.",
        "state": "error",
        "retryVisible": True,
        "playerDisabled": True,
        "rangesDisabled": True,
        "resetDisabled": True,
    }
    assert recovered == {"busy": "false", "playerDisabled": False, "rangesDisabled": False}


def test_portfolio_chart_controls_work_by_keyboard_and_announce_changes(page):
    try:
        assert not page.locator("#lb-chart-player").is_disabled()
        page.focus("#lb-chart-player")
        assert page.evaluate("() => document.activeElement.id") == "lb-chart-player"
        page.select_option("#lb-chart-player", "1")
        focused = page.evaluate(
            """() => ({
                visibleDatasets: Chart.getChart('lbChart').data.datasets
                    .filter((_, index) => Chart.getChart('lbChart').isDatasetVisible(index)).length,
                announcement: document.getElementById('lb-chart-announcements').textContent,
            })"""
        )

        page.focus('[data-lb-chart-range="7D"]')
        page.keyboard.press("Space")
        ranged = page.evaluate(
            """() => ({
                pressed: document.querySelector('[data-lb-chart-range="7D"]').getAttribute('aria-pressed'),
                announcement: document.getElementById('lb-chart-announcements').textContent,
            })"""
        )

        page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                chart.zoom(1.5);
                syncLbChartZoomState();
            }"""
        )
        page.wait_for_function("() => !document.getElementById('lb-chart-reset').disabled")
        page.focus("#lb-chart-reset")
        page.keyboard.press("Enter")
        reset = page.evaluate(
            """() => ({
                disabled: document.getElementById('lb-chart-reset').disabled,
                announcement: document.getElementById('lb-chart-announcements').textContent,
            })"""
        )
    finally:
        page.select_option("#lb-chart-player", "")
        page.click('[data-lb-chart-range="ALL"]')

    assert focused == {"visibleDatasets": 1, "announcement": "Showing Taavet only."}
    assert ranged == {"pressed": "true", "announcement": "Showing the last 7 days."}
    assert reset == {"disabled": True, "announcement": "View reset to the last 7 days."}


def test_portfolio_chart_tooltip_uses_touch_events_and_high_contrast_colours(page):
    tooltip = page.evaluate(
        """() => {
            const chart = Chart.getChart('lbChart');
            const options = chart.options.plugins.tooltip;
            return {
                events: chart.options.events,
                interactionAxis: chart.options.interaction.axis,
                backgroundColor: options.backgroundColor,
                titleColor: options.titleColor,
                bodyColor: options.bodyColor,
                borderColor: options.borderColor,
                borderWidth: options.borderWidth,
                activeTransitionDuration: chart.options.transitions.active.animation.duration,
            };
        }"""
    )

    assert tooltip == {
        "events": ["mousemove", "mouseout", "click", "touchstart", "touchmove"],
        "interactionAxis": "x",
        "backgroundColor": "#ffffff",
        "titleColor": "#1f2328",
        "bodyColor": "#1f2328",
        "borderColor": "#d0d7de",
        "borderWidth": 1,
        "activeTransitionDuration": 0,
    }


def test_portfolio_chart_tooltip_is_contained_after_tap_at_mobile_width(page):
    viewport = page.viewport_size
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        canvas = page.locator("#lbChart")
        canvas.scroll_into_view_if_needed()
        page.wait_for_timeout(100)
        point = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                const point = chart.data.datasets[0].data[0];
                return {
                    x: chart.scales.x.getPixelForValue(point.x),
                    y: chart.scales.y.getPixelForValue(point.y),
                    width: chart.width,
                    height: chart.height,
                };
            }"""
        )
        box = canvas.bounding_box()
        assert box is not None
        page.touchscreen.tap(
            box["x"] + point["x"] * box["width"] / point["width"],
            box["y"] + point["y"] * box["height"] / point["height"],
        )
        page.wait_for_function("() => Chart.getChart('lbChart').tooltip.opacity > 0")
        tooltip = page.evaluate(
            """() => {
                const chart = Chart.getChart('lbChart');
                const tooltip = chart.tooltip;
                return {
                    activeElements: tooltip.getActiveElements().length,
                    left: tooltip.x,
                    top: tooltip.y,
                    right: tooltip.x + tooltip.width,
                    bottom: tooltip.y + tooltip.height,
                    chartWidth: chart.width,
                    chartHeight: chart.height,
                };
            }"""
        )
    finally:
        page.set_viewport_size(viewport)

    assert tooltip["activeElements"] > 0
    assert 0 <= tooltip["left"] <= tooltip["right"] <= tooltip["chartWidth"], tooltip
    assert 0 <= tooltip["top"] <= tooltip["bottom"] <= tooltip["chartHeight"], tooltip


def test_no_page_errors_on_load(page):
    assert page._collected_errors == [], f"JS errors on load: {page._collected_errors}"


def test_transaction_types_have_correct_visual_direction(page):
    assert page.evaluate("() => ['BUY', 'DIVIDEND', 'SELL', 'DIVIDEND_REVERSAL'].map(transactionClass)") == [
        "pos",
        "pos",
        "neg",
        "neg",
    ]


def _open_and_assert_drawer(page, username):
    # Click the leaderboard row whose name-cell starts with username.
    page.eval_on_selector_all(
        "#lb-body tr",
        """(rows, name) => {
            const row = rows.find(r => (r.querySelector('.name-cell')?.textContent || '').toLowerCase().includes(name));
            if (row) row.click();
        }""",
        username,
    )
    page.wait_for_selector("#drawer.open", timeout=5000)
    # d-sub must leave the "Loading..." state and show a dollar value.
    page.wait_for_function(
        "() => { const s = document.getElementById('d-sub'); return s && /\\$/.test(s.textContent); }",
        timeout=8000,
    )
    # Portfolio tab must not be stuck on the Loading spinner.
    portfolio_html = page.inner_html("#tab-portfolio")
    assert "Loading" not in portfolio_html, f"{username} drawer stuck loading"
    assert "Failed to load" not in portfolio_html, f"{username} drawer failed: {portfolio_html[:200]}"
    # Stat cards should be present.
    assert page.query_selector("#tab-portfolio .stat") is not None


def test_ai_strategy_uses_plain_language_decision_criteria(page):
    html = page.evaluate(
        """() => strategyHtml({strategy: {
            label: 'Balanced investor',
            summary: 'A measured approach.',
            config: {
                sell_gain_pct: 12,
                sell_loss_pct: -8,
                min_move_pct: 1.5,
                max_positions: 7,
                max_allocation: 0.15,
                max_volatility_pct: 8,
                cash_reserve_pct: 5,
                prefer_dips: false,
            },
        }})"""
    )

    assert "How this AI makes decisions" in html
    assert "When it sells" in html
    assert "Sell a holding after it gains more than 12%." in html
    assert "Look for a clear price move of at least 1.5% before buying." in html
    assert "Put no more than 15% of the portfolio into one investment." in html
    assert "TP%" not in html
    assert "SL%" not in html
    assert "Max pos" not in html


def test_committee_no_trade_reason_is_shown_as_text(page):
    content = page.evaluate(
        """() => {
            renderPortfolio({
                decision_architecture: 'multi_model',
                user_type: 'llm_agent',
                strategy: {},
                committee_steps: [],
                no_trade_decision: {
                    decision: 'HOLD',
                    execution_status: 'hold',
                    reasoning: '<b>Wait for a lower-volatility setup.</b>',
                    summary: 'Patience while volatility is elevated.',
                    key_factors: ['Elevated 5-day range volatility', 'No clear catalysts'],
                    conviction: 4,
                },
                portfolio: {cash_balance: 10000, holdings_value: 0, realized_pnl: 0, holdings_count: 0, total_value: 10000, holdings: []},
                stats: {win_rate: 0, total_trades: 0, largest_trade: 0},
                sectors: {},
            });
            const decision = document.querySelector('.committee-decision');
            const outcome = document.getElementById('committee-no-trade-outcome');
            const summary = decision.querySelector('.reason-summary');
            const factors = [...decision.querySelectorAll('.reason-factors li')].map(li => li.textContent);
            const chip = decision.querySelector('.reason-chip');
            const reason = decision.querySelector('.committee-rationale .reason');
            return {decisionLabel: decision.querySelector('.committee-decision-eyebrow').textContent, outcome: outcome.textContent, summary: summary.textContent, factors, chip: chip.textContent, text: reason.textContent, html: reason.innerHTML};
        }"""
    )

    assert content["decisionLabel"] == "Today’s committee decision"
    assert content["outcome"] == "The chair chose to hold rather than place a trade."
    assert content["summary"] == "Patience while volatility is elevated."
    assert content["factors"] == ["Elevated 5-day range volatility", "No clear catalysts"]
    assert content["chip"] == "Conviction 4/10"
    assert content["text"] == "<b>Wait for a lower-volatility setup.</b>"
    assert "&lt;b&gt;" in content["html"]


def test_committee_audit_displays_all_five_steps_when_risk_fallback_was_used(page):
    content = page.evaluate(
        """() => {
            renderPortfolio({
                decision_architecture: 'multi_model', user_type: 'llm_agent', strategy: {},
                committee_steps: [
                    {sequence: 5, phase: 'judge', role: 'chair', model_name: 'chair-model', response_status: 'parsed', estimated_cost_usd: 0.01},
                    {sequence: 4, phase: 'advisor', role: 'risk', model_name: 'fallback-risk', response_status: 'parsed', estimated_cost_usd: 0.01},
                    {sequence: 3, phase: 'advisor', role: 'risk', model_name: 'failed-risk', response_status: 'provider_failed'},
                    {sequence: 2, phase: 'advisor', role: 'momentum', model_name: 'momentum-model', response_status: 'parsed', estimated_cost_usd: 0.01},
                    {sequence: 1, phase: 'advisor', role: 'quality', model_name: 'quality-model', response_status: 'parsed', estimated_cost_usd: 0.01},
                ],
                portfolio: {cash_balance: 10000, holdings_value: 0, realized_pnl: 0, holdings_count: 0, total_value: 10000, holdings: []},
                stats: {win_rate: 0, total_trades: 0, largest_trade: 0}, sectors: {},
            });
            return document.getElementById('tab-portfolio').textContent;
        }"""
    )
    for model in ("chair-model", "fallback-risk", "failed-risk", "momentum-model", "quality-model"):
        assert model in content
    assert "$0.0400" in content


def test_open_index_fund_drawer(page):
    """Regression: clicking the index fund used to open an empty stuck drawer."""
    names = [n.lower() for n in _first_username(page) if n]
    if not any("indexer" in n for n in names):
        pytest.skip("No 'indexer' player in current DB")
    _open_and_assert_drawer(page, "indexer")
    # Index fund is NOT human -> no Trade tab.
    trade_btn = page.query_selector("#tab-btn-trade")
    assert trade_btn is not None
    assert not trade_btn.is_visible(), "Index fund must not expose the Trade tab"
    page.click("#drawer .close")


def test_open_first_player_drawer(page):
    names = [n for n in _first_username(page) if n]
    assert names, "No players on leaderboard"
    target = names[0].split()[0].lower()
    _open_and_assert_drawer(page, target)


def test_human_has_trade_tab(page):
    """Human accounts must expose the Trade tab; non-humans must not."""
    names = [n.lower() for n in _first_username(page) if n]
    if not any("taavet" in n for n in names):
        pytest.skip("No human 'taavet' in current DB")
    _open_and_assert_drawer(page, "taavet")
    trade_btn = page.query_selector("#tab-btn-trade")
    assert trade_btn is not None and trade_btn.is_visible(), "Human must expose the Trade tab"
    page.click('.tabs button[data-tab="trade"]')
    assert page.is_visible("#tab-trade")
    assert page.query_selector("#trade-submit") is not None
    page.click("#drawer .close")


def test_leaderboard_refresh_preserves_manual_trade_draft(page):
    names = [n.lower() for n in _first_username(page) if n]
    if not any("taavet" in n for n in names):
        pytest.skip("No human 'taavet' in current DB")
    _open_and_assert_drawer(page, "taavet")
    page.click('.tabs button[data-tab="trade"]')
    page.fill("#trade-ticker", "AAPL")
    page.fill("#trade-amount", "100")
    page.click("#seg-sell")
    page.focus("#trade-amount")

    state = page.evaluate(
        """async () => {
            const form = document.getElementById('tab-trade').firstElementChild;
            handleWebSocketMessage({type: 'LEADERBOARD_UPDATE'});
            await leaderboardRefreshInFlight;
            return {
                sameForm: document.getElementById('tab-trade').firstElementChild === form,
                ticker: document.getElementById('trade-ticker').value,
                amount: document.getElementById('trade-amount').value,
                action: tradeAction,
                focused: document.activeElement.id,
            };
        }"""
    )

    assert state == {
        "sameForm": True,
        "ticker": "AAPL",
        "amount": "100",
        "action": "SELL",
        "focused": "trade-amount",
    }
    page.click("#drawer .close")


def test_trade_requires_review_and_cancel_has_no_execution_side_effect(page):
    names = [n.lower() for n in _first_username(page) if n]
    if not any("taavet" in n for n in names):
        pytest.skip("No human 'taavet' in current DB")
    _open_and_assert_drawer(page, "taavet")
    page.click('.tabs button[data-tab="trade"]')
    page.evaluate(
        """() => {
            window.tradeRequests = [];
            const originalFetch = window.fetch;
            window.fetch = async (url, options) => {
                window.tradeRequests.push(String(url));
                if (String(url) === '/api/trade/preview') {
                    return new Response(JSON.stringify({
                        instrument: { ticker: 'AAPL', company: 'Apple', instrument_type: 'equity' },
                        quote: { price: 100 }, action: 'BUY', requested_amount: 100,
                        estimated_executable_amount: 100, estimated_quantity: 1, fee: 1,
                        estimated_cash_after: 9899, estimated_holding_quantity: 1,
                        estimated_holding_weight: .01, warnings: []
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return originalFetch(url, options);
            };
        }"""
    )
    page.fill("#trade-ticker", "AAPL")
    page.fill("#trade-amount", "100")
    page.click("#trade-submit")
    page.wait_for_selector("#trade-confirm-modal.open")
    assert "/api/trade" not in page.evaluate("() => window.tradeRequests")
    page.click("#trade-confirm-modal .decision-btn")
    assert not page.is_visible("#trade-confirm-modal")
    assert "/api/trade" not in page.evaluate("() => window.tradeRequests")
    page.click("#drawer .close")


def test_trade_retry_reuses_the_original_client_order_id(page):
    names = [name.lower() for name in _first_username(page) if name]
    if not any("taavet" in name for name in names):
        pytest.skip("No human 'taavet' in current DB")
    _open_and_assert_drawer(page, "taavet")
    page.click('.tabs button[data-tab="trade"]')
    page.evaluate(
        """() => {
            window.tradeRetryRequests = [];
            const originalFetch = window.fetch;
            window.fetch = async (url, options = {}) => {
                const path = String(url);
                if (path === '/api/trade/preview') {
                    return new Response(JSON.stringify({
                        instrument: { ticker: 'AAPL', company: 'Apple', instrument_type: 'equity' },
                        quote: { price: 100 }, action: 'BUY', requested_amount: 100,
                        estimated_executable_amount: 100, estimated_quantity: 1, fee: 1,
                        estimated_cash_after: 9899, estimated_holding_quantity: 1,
                        estimated_holding_weight: .01, warnings: []
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (path === '/api/trade') {
                    window.tradeRetryRequests.push(JSON.parse(options.body));
                    if (window.tradeRetryRequests.length === 1) throw new TypeError('connection lost');
                    return new Response(JSON.stringify({
                        ok: true,
                        transaction: { action: 'BUY', quantity: 1, ticker: 'AAPL', price: 100, total: 100, fee: 1 }
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return originalFetch(url, options);
            };
            window.restoreTradeRetryFetch = () => { window.fetch = originalFetch; };
        }"""
    )
    try:
        page.fill("#trade-ticker", "AAPL")
        page.fill("#trade-amount", "100")
        page.click("#trade-submit")
        page.wait_for_selector("#trade-confirm-modal.open")
        page.click("#trade-confirm-submit")
        page.wait_for_function("() => document.getElementById('trade-confirm-submit').textContent.startsWith('Retry')")
        page.click("#trade-confirm-submit")
        page.wait_for_function("() => window.tradeRetryRequests.length === 2")
        requests = page.evaluate("() => window.tradeRetryRequests")
    finally:
        page.evaluate("() => window.restoreTradeRetryFetch?.()")
        page.click("#drawer .close")

    assert requests[0]["client_order_id"] == requests[1]["client_order_id"]
    assert requests[0]["client_order_id"]


def test_scheduled_news_refresh_status_is_visible_on_dashboard(page):
    status = page.evaluate(
        """() => {
            renderFunnelStatus({
                running: true,
                last_run: '2026-08-04T09:00:00+00:00',
                next_run: '2026-08-04T12:00:00+00:00',
                in_progress: false,
                last_result: {stocks_processed: 3, error: null},
            });
            return {
                title: document.getElementById('refresh-title').textContent,
                message: document.getElementById('funnel-refresh-msg').textContent,
                times: document.getElementById('funnel-refresh-times').textContent,
            };
        }"""
    )

    assert status["title"] == "Scheduled market, history & news refresh"
    assert status["message"] == "Refresh complete"
    assert "Last run:" in status["times"]
    assert "Next scheduled:" in status["times"]


def test_history_warning_is_shown_in_refresh_task_and_discloses_missing_sessions(page):
    page.evaluate("""() => renderFunnelStatus({
        running: true, in_progress: false, history_in_progress: false,
        last_run: '2026-09-24T06:00:00Z', next_run: '2026-09-24T09:00:00Z',
        last_result: {stocks_processed: 300, error: null},
        history: {status: 'degraded', checked_at: '2026-09-24T06:01:00Z', required_session: '2026-09-23',
            ready: 68, total: 519, issues: [
                {ticker: 'ACN', reason: 'incomplete', last_session: '2026-09-23', missing_sessions: ['2026-09-22']},
                {ticker: '<img src=x onerror=alert(1)>', reason: 'missing', last_session: null, missing_sessions: []},
            ]}
    })""")
    task = page.locator("#refresh-task")
    assert task.locator("#data-health-summary").is_visible()
    assert "Data quality warning — 68/519" in task.locator("#data-health-summary").inner_text()
    assert "451 unavailable" in task.locator("#data-health-summary").inner_text()
    assert "warning" in task.locator("#data-health-summary").get_attribute("class")
    assert "Last checked:" in task.locator("#data-health-times").inner_text()
    assert "2026-09-23" in task.locator("#data-health-times").inner_text()
    assert "Next scheduled:" in task.locator("#funnel-refresh-times").inner_text()
    assert task.locator("#funnel-refresh-msg").inner_text() == "Refresh complete"
    task.locator("#data-health-issues summary").click()
    assert "missing sessions: 2026-09-22" in task.locator("#data-health-issue-list").inner_text()
    assert task.locator("#data-health-issue-list img").count() == 0
    assert "withheld" in task.locator("#data-health-effect").inner_text()


def test_history_warning_updates_on_failure_recovery_and_refresh_progress(page):
    page.evaluate(
        """() => renderFunnelStatus({in_progress: false, history: {status: 'failed', error: 'Yahoo unavailable'}})"""
    )
    assert "Yahoo unavailable" in page.locator("#data-health-summary").inner_text()
    assert "error" in page.locator("#data-health-summary").get_attribute("class")
    page.evaluate("""() => renderFunnelStatus({in_progress: true, history_in_progress: true, history: null})""")
    assert page.locator("#funnel-refresh-btn").is_disabled()
    assert page.locator("#funnel-refresh-btn").inner_text() == "Refresh running…"
    assert page.locator("#data-health-summary").inner_text() == "Checking and refreshing historical data…"
    assert "running" in page.locator("#data-health-summary").get_attribute("class")
    page.evaluate("""() => renderFunnelStatus({in_progress: false, history: {
        status: 'healthy', ready: 519, total: 519, checked_at: '2026-09-24T06:00:00Z', required_session: '2026-09-23', issues: []
    }})""")
    assert "Historical data ready — 519/519" in page.locator("#data-health-summary").inner_text()
    assert "warning" not in page.locator("#data-health-summary").get_attribute("class")
    assert "error" not in page.locator("#data-health-summary").get_attribute("class")
    assert "running" not in page.locator("#data-health-summary").get_attribute("class")
    assert page.locator("#data-health-issues").is_hidden()
    assert page.locator("#funnel-refresh-btn").is_enabled()
    assert page.locator("#funnel-refresh-btn").inner_text() == "Refresh now"


def test_history_status_fetch_failure_is_not_silently_hidden(page):
    page.evaluate("""async () => {
        const { createOperations } = await import('/assets/modules/operations.js');
        const operations = createOperations({
            requestJson: async () => { throw new Error('Connection lost'); },
            element: id => document.getElementById(id),
        });
        await operations.loadFunnelStatus();
    }""")
    assert "Status unavailable: Connection lost" in page.locator("#data-health-summary").inner_text()
    assert "error" in page.locator("#data-health-summary").get_attribute("class")


def test_history_refresh_button_triggers_data_only_not_decisions(page):
    requests = []
    page.on("request", lambda request: requests.append((request.method, request.url)))
    with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/api/cycle")):
        page.locator("#funnel-refresh-btn").click()
    assert not any(method == "POST" and "/api/decision-batches" in url for method, url in requests)


def test_history_refresh_button_reports_already_in_progress(page):
    result = page.evaluate("""async () => {
        const { createOperations } = await import('/assets/modules/operations.js');
        const calls = [];
        const operations = createOperations({
            requestJson: async (path, options) => {
                calls.push({path, method: options?.method || 'GET'});
                if (path === '/api/cycle') return {ok: false, message: 'Already in progress'};
                return {running: true, in_progress: true, history_in_progress: true,
                    history: null, last_run: null, next_run: null, last_result: null};
            },
            element: id => document.getElementById(id),
        });
        try {
            const pending = operations.triggerManualRefresh();
            const optimistic = document.getElementById('data-health-summary').textContent;
            const optimisticBtn = document.getElementById('funnel-refresh-btn').textContent;
            await pending;
            return {
                calls,
                optimistic,
                optimisticBtn,
                summary: document.getElementById('data-health-summary').textContent,
                summaryRunning: document.getElementById('data-health-summary').classList.contains('running'),
                buttonText: document.getElementById('funnel-refresh-btn').textContent,
                buttonDisabled: document.getElementById('funnel-refresh-btn').disabled,
            };
        } finally {
            renderFunnelStatus({running: true, in_progress: false, history: null, last_result: null});
        }
    }""")
    assert result["optimistic"] == "Starting refresh…"
    assert result["optimisticBtn"] == "Starting refresh…"
    assert {"path": "/api/cycle", "method": "POST"} in result["calls"]
    assert {"path": "/api/cycle/status", "method": "GET"} in result["calls"]
    assert "Refresh already in progress." in result["summary"]
    assert result["summaryRunning"] is True
    assert result["buttonText"] == "Refresh running…"
    assert result["buttonDisabled"] is True


def test_operations_polling_accelerates_while_refresh_in_progress(page):
    call_count = page.evaluate("""async () => {
        const { createOperations } = await import('/assets/modules/operations.js');
        let statusCalls = 0;
        const operations = createOperations({
            requestJson: async (path) => {
                if (path === '/api/cycle/status') {
                    statusCalls += 1;
                    return {running: true, in_progress: true, history: null, last_result: null};
                }
                return {};
            },
            element: id => document.getElementById(id),
        });
        const stop = operations.start();
        try {
            await new Promise(resolve => setTimeout(resolve, 10_000));
            return statusCalls;
        } finally {
            stop();
            renderFunnelStatus({running: true, in_progress: false, history: null, last_result: null});
        }
    }""")
    assert call_count >= 3


def test_scheduled_news_refresh_can_be_triggered_manually(page):
    status = page.evaluate(
        """async () => {
            const originalFetch = window.fetch;
            const requests = [];
            window.fetch = async (url, options) => {
                requests.push({url: String(url), method: options?.method || 'GET'});
                return new Response(JSON.stringify({
                    in_progress: false,
                    last_run: '2026-08-04T09:00:00+00:00',
                    next_run: '2026-08-04T12:00:00+00:00',
                    last_result: {stocks_processed: 3, error: null},
                }), {status: 200, headers: {'Content-Type': 'application/json'}});
            };
            try {
                await triggerManualRefresh();
                return {
                    requests,
                    disabled: document.getElementById('funnel-refresh-btn').disabled,
                };
            } finally {
                window.fetch = originalFetch;
            }
        }"""
    )

    assert {"url": "/api/cycle", "method": "POST"} in status["requests"]
    assert {"url": "/api/cycle/status", "method": "GET"} in status["requests"]
    assert status["disabled"] is False


def test_stock_drawer_opens(page):
    """Clicking a watchlist stock opens the stock detail drawer with a price chart."""
    try:
        page.click("#nav-markets")
        page.wait_for_selector("#popular-list .pop-row", timeout=15000)
        page.click("#popular-list .pop-row:first-child")
        page.wait_for_selector("#stock-drawer.open", timeout=5000)
        page.wait_for_function(
            "() => { const s = document.getElementById('s-sub'); return s && /\\$/.test(s.textContent); }",
            timeout=8000,
        )
        body = page.inner_html("#stock-body")
        assert "Failed to load" not in body
        assert "Holders" in body and "News" in body
        ranges = page.eval_on_selector_all(
            "[data-stock-range]", "buttons => buttons.map(button => button.dataset.stockRange)"
        )
        assert ranges == ["1D", "1W", "1M", "3M", "6M", "1Y"]
        assert page.query_selector("[data-stock-range].active").get_attribute("data-stock-range") == "1M"
        page.click("#stock-drawer .close")
    finally:
        page.click("#nav-lb")


def test_drawer_tabs_switch(page):
    names = [n for n in _first_username(page) if n]
    target = names[0].split()[0].lower()
    _open_and_assert_drawer(page, target)
    page.click('.tabs button[data-tab="history"]')
    assert page.is_visible("#tab-history")
    page.click('.tabs button[data-tab="performance"]')
    assert page.is_visible("#tab-performance")
    page.wait_for_timeout(500)
    assert "Failed to load" not in page.inner_html("#drawer")
    assert page._collected_errors == [], f"JS errors: {page._collected_errors}"


def test_decision_indicator_tracks_running_llm_and_websocket_updates(page):
    result = page.evaluate(
        """() => {
            const account = (username, user_type, rank) => ({
                username, user_type, rank, total_value: 1000, holdings_value: 500,
                cash_balance: 500, pnl_percent: 0,
            });
            lbData = [
                account('running-ai', 'llm_agent', 1),
                account('queued-ai', 'llm_agent', 2),
                account('completed-ai', 'llm_agent', 3),
                account('human', 'human', 4),
                account('index', 'index_fund', 5),
            ];
            sortKey = 'rank';
            sortDir = 1;
            renderDecisionBatchStatus({
                status: 'running', counts: {}, agents: {
                    'running-ai': {status: 'running'},
                    'queued-ai': {status: 'queued'},
                    'completed-ai': {status: 'completed'},
                },
            });
            const initialIndicators = [...document.querySelectorAll('.ai-decision-indicator')]
                .map(indicator => indicator.closest('.name-cell').textContent.trim());
            const initialLabel = document.querySelector('.ai-decision-indicator')?.getAttribute('aria-label');

            const originalFetch = window.fetch;
            const fetches = [];
            window.fetch = (...args) => { fetches.push(args[0]); return originalFetch(...args); };
            handleWebSocketMessage({
                type: 'DECISION_BATCH_UPDATED', data: {
                    status: 'running', counts: {}, agents: {
                        'running-ai': {status: 'completed'},
                        'queued-ai': {status: 'running'},
                        'completed-ai': {status: 'completed'},
                    },
                },
            });
            const updatedIndicators = [...document.querySelectorAll('.ai-decision-indicator')]
                .map(indicator => indicator.closest('.name-cell').textContent.trim());
            window.fetch = originalFetch;
            return {initialIndicators, initialLabel, updatedIndicators, fetches};
        }"""
    )

    assert result == {
        "initialIndicators": ["RUrunning-aiAI"],
        "initialLabel": "AI is analyzing",
        "updatedIndicators": ["QUqueued-aiAI"],
        "fetches": [],
    }


def test_decision_message_marks_only_todays_batch_as_completed_today(page):
    result = page.evaluate(
        """() => {
            const day = (date, overrides = {}) => ({
                weekday: 'Thursday', date, state: 'not_due', is_today: false,
                due_at: null, run_count: 0, ...overrides,
            });
            const batch = (id, triggered, completed, nextEligible) => ({
                batch_id: id, status: 'completed',
                last_triggered_at: triggered,
                last_completed_at: completed,
                next_eligible_at: nextEligible,
                counts: {total: 8, completed: 8, failed: 0},
                agents: {},
            });
            const render = (week) => {
                renderDecisionBatchStatus({timezone: 'UTC', ai_account_count: 8, current_batch: null, ...week});
                return {
                    message: document.getElementById('batch-decision-msg').textContent,
                    times: document.getElementById('batch-decision-times').textContent,
                };
            };
            const yesterday = batch(37, '2026-09-03T09:43:00+00:00', '2026-09-03T09:47:00+00:00', '2026-09-03T09:44:00+00:00');
            const stale = render({
                latest_batch: yesterday,
                days: [
                    day('2026-09-03', {state: 'completed', run_count: 1, batch: yesterday}),
                    day('2026-09-04', {is_today: true}),
                ],
            });
            const todayBatch = batch(38, '2026-09-04T09:43:00+00:00', '2026-09-04T09:47:00+00:00', '2126-09-05T09:44:00+00:00');
            const fresh = render({
                latest_batch: todayBatch,
                days: [
                    day('2026-09-03', {state: 'completed', run_count: 1, batch: yesterday}),
                    day('2026-09-04', {is_today: true, state: 'completed', run_count: 1, batch: todayBatch}),
                ],
            });
            return {stale, fresh};
        }"""
    )

    assert result == {
        "stale": {"message": "Ready to run", "times": "Last run: Sep 3, 2026, 9:47 AM"},
        "fresh": {
            "message": "Completed today · 8 completed",
            "times": "Last run: Sep 4, 2026, 9:47 AM · Available again: Sep 5, 2126, 9:44 AM",
        },
    }


def test_instrument_suggestions_support_company_search_selection_and_direct_tickers(page):
    def fulfill_suggestions(route):
        query = route.request.url.split("query=", 1)[1].split("&", 1)[0]
        payload = {
            "suggestions": [
                {
                    "ticker": "AAPL",
                    "company_name": "Apple Inc.",
                    "instrument_type": "equity",
                    "exchange": "NASDAQ",
                    "category": None,
                }
            ]
            if query.lower() == "apple"
            else []
        }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    page.route("**/api/instrument-suggestions**", fulfill_suggestions)
    try:
        page.evaluate("() => { closeDrawer(); closeStockDrawer(); }")
        page.click("#nav-markets")
        page.evaluate("""() => {
            window.openedSuggestionTickers = [];
            window.originalOpenDrawerTicker = window.openDrawerTicker;
            window.openDrawerTicker = ticker => window.openedSuggestionTickers.push(ticker);
        }""")
        page.fill("#stock-search-input", "Apple")
        page.wait_for_selector("#instrument-suggestions [role=option]")
        assert "AAPL" in page.text_content("#instrument-suggestions")
        assert "Apple Inc." in page.text_content("#instrument-suggestions")
        page.press("#stock-search-input", "ArrowDown")
        page.press("#stock-search-input", "Enter")
        assert page.evaluate("() => window.openedSuggestionTickers") == ["AAPL"]

        page.fill("#stock-search-input", "Apple")
        page.wait_for_selector("#instrument-suggestions [role=option]")
        page.click("#instrument-suggestion-0")
        assert page.evaluate("() => window.openedSuggestionTickers") == ["AAPL", "AAPL"]

        page.fill("#stock-search-input", "MSFT")
        page.wait_for_function(
            "() => document.querySelector('#instrument-suggestions').textContent.includes('No matching')"
        )
        page.press("#stock-search-input", "Enter")
        assert page.evaluate("() => window.openedSuggestionTickers") == ["AAPL", "AAPL", "MSFT"]
    finally:
        page.unroute("**/api/instrument-suggestions**")
        page.evaluate("() => closeDrawer()")
        page.click("#nav-lb")
        page.evaluate(
            "() => { if (window.originalOpenDrawerTicker) window.openDrawerTicker = window.originalOpenDrawerTicker; }"
        )


def test_websocket_refreshes_only_affected_views(page):
    refreshes = page.evaluate(
        """() => {
            const original = {
                applyLeaderboardUpdate,
                refreshLeaderboard,
                loadActivity,
                renderDecisionBatchStatus,
            };
            const calls = { liveLeaderboard: 0, leaderboardRefresh: 0, activity: 0, decisionBatch: 0 };
            window.applyLeaderboardUpdate = () => calls.liveLeaderboard++;
            window.refreshLeaderboard = () => calls.leaderboardRefresh++;
            window.loadActivity = () => calls.activity++;
            window.renderDecisionBatchStatus = () => calls.decisionBatch++;
            document.getElementById('view-leaderboard').hidden = false;
            document.getElementById('view-activity').hidden = false;

            for (const message of [
                { type: 'ACCOUNT_STATE_UPDATE' },
                { type: 'NEWS_UPDATE' },
                { type: 'DECISION_BATCH_UPDATED', data: {} },
                { type: 'GATEKEEPER_ALERT', status: 'REJECTED' },
                { type: 'TRANSACTION_UPDATE' },
                { type: 'LEADERBOARD_UPDATE', data: [] },
                { type: 'PORTFOLIO_RESET' },
                { type: 'GATEKEEPER_ALERT', status: 'EXECUTED' },
            ]) handleWebSocketMessage(message);

            Object.assign(window, original);
            return calls;
        }"""
    )

    assert refreshes == {"liveLeaderboard": 1, "leaderboardRefresh": 0, "activity": 3, "decisionBatch": 1}


def test_agent_drawer_lists_decision_history_with_load_more(page):
    _first_username(page)
    _open_and_assert_drawer(page, "running")
    page.wait_for_selector("#decision-history .decision-item", timeout=15000)
    assert len(page.query_selector_all("#decision-history .decision-item")) == 10

    first = page.query_selector("#decision-history .decision-item")
    first_text = first.text_content()
    assert "BUY" in first_text
    assert "AAPL" in first_text
    assert "Executed" in first_text
    assert "fixture-model" in first_text
    assert "Bought Apple on a volume-backed breakout." in first_text
    assert "Breakout above resistance on triple volume." in first_text
    assert "Relative strength vs SPY" in first_text
    assert "Conviction 7/10" in first_text
    assert "What limited this" in first_text
    assert "Position sizing capped by recent volatility." in first_text
    assert first.query_selector(".reason-blocker") is None

    second = page.query_selector_all("#decision-history .decision-item")[1]
    assert "No trade" in second.text_content()
    assert "Conviction 4/10" in second.text_content()
    assert "Conviction 4/10" not in second.query_selector(".reason").text_content()

    sold = page.query_selector_all("#decision-history .decision-item")[2]
    pnl_block = sold.query_selector(".decision-pnl.neg")
    assert pnl_block is not None
    assert "▼" in pnl_block.text_content()
    assert "Realized loss" in pnl_block.text_content()
    assert "-$14.70" in pnl_block.text_content()

    rejected = page.query_selector_all("#decision-history .decision-item")[3]
    blocker = rejected.query_selector(".reason-blocker")
    assert blocker is not None
    assert "Position cap exceeded" in blocker.text_content()

    page.click("#decision-history .decision-item .decision-reason summary")
    assert "Fixture reasoning 0." in page.text_content("#decision-history")

    page.click(".load-more-btn")
    page.wait_for_function(
        "() => document.querySelectorAll('#decision-history .decision-item').length === 13",
        timeout=8000,
    )
    assert page.query_selector(".load-more-btn") is None
    assert page._collected_errors == [], f"JS errors: {page._collected_errors}"
    page.click("#drawer .close")
