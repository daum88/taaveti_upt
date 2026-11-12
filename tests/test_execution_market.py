"""Fresh execution-quote seam behaviour."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from services import execution_market
from services.execution_market import refresh_execution_market
from settings import load_settings

NOW = datetime(2026, 10, 30, 15, tzinfo=UTC)


def quote(price, at=NOW):
    return {"price": price, "quoted_at": at.isoformat()}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Clock:
        @classmethod
        def now(cls, _):
            return NOW

    monkeypatch.setattr(execution_market, "datetime", Clock)


def test_refreshes_proposed_and_held_symbols_once(monkeypatch):
    requests = []
    monkeypatch.setattr(
        execution_market,
        "fetch_prices_batch",
        lambda tickers: requests.append(tickers) or {"AAPL": quote(175), "MSFT": quote(420)},
    )
    monkeypatch.setattr(execution_market, "fetch_current_prices", lambda _: {})

    market = refresh_execution_market(
        decision={"ticker": "aapl", "decision": "BUY"},
        holdings=[{"ticker": "MSFT"}, {"ticker": "AAPL"}],
        market_open=True,
    )

    assert requests == [["AAPL", "MSFT"]]
    assert market.prices == {"AAPL": 175.0, "MSFT": 420.0}
    assert market.quotes["AAPL"].source == "yfinance"
    assert market.quotes["AAPL"].market_state == "live_market"
    assert datetime.fromisoformat(market.quotes["AAPL"].captured_at) <= datetime.now(UTC)
    assert market.quotes["AAPL"].quoted_at == NOW.isoformat()


def test_falls_back_only_for_missing_symbols(monkeypatch):
    close = datetime(2026, 10, 29, 20, tzinfo=UTC)
    monkeypatch.setattr(execution_market, "fetch_prices_batch", lambda _: {"AAPL": quote(175, close)})
    fallback_requests = []
    monkeypatch.setattr(
        execution_market,
        "fetch_current_prices",
        lambda tickers: fallback_requests.append(tickers) or {"MSFT": quote(420, close)},
    )

    market = refresh_execution_market(
        decision={"ticker": "AAPL", "decision": "BUY"}, holdings=[{"ticker": "MSFT"}], market_open=False
    )

    assert fallback_requests == [["MSFT"]]
    assert market.rejection is None
    assert market.quotes["MSFT"].market_state == "last_close"
    assert market.quotes["MSFT"].quoted_at == close.isoformat()


def test_rejects_missing_or_invalid_fresh_decision_quote(monkeypatch):
    monkeypatch.setattr(execution_market, "fetch_prices_batch", lambda _: {"AAPL": quote(float("nan"))})
    monkeypatch.setattr(execution_market, "fetch_current_prices", lambda _: {})

    market = refresh_execution_market(decision={"ticker": "AAPL", "decision": "SELL"}, holdings=[], market_open=True)

    assert market.prices == {}
    assert market.rejection == {
        "code": "execution_quote_unavailable",
        "message": "Fresh execution quote unavailable for AAPL",
    }


@pytest.mark.parametrize("at", [None, "invalid", "2026-10-30T15:00:00", "2026-10-13T13:54:00+00:00"])
def test_rejects_undated_or_stale_fallback_instead_of_relabelling_it_fresh(monkeypatch, at):
    monkeypatch.setattr(execution_market, "fetch_prices_batch", lambda _: {})
    monkeypatch.setattr(execution_market, "fetch_current_prices", lambda _: {"PSKY": {"price": 9.775, "quoted_at": at}})

    market = refresh_execution_market(decision={"ticker": "PSKY", "decision": "SELL"}, holdings=[], market_open=True)

    assert market.prices == {}
    assert market.rejection["code"] == "execution_quote_unavailable"


def test_rejects_old_close_for_held_symbol_even_if_proposed_quote_is_fresh(monkeypatch):
    monkeypatch.setattr(execution_market, "fetch_prices_batch", lambda _: {"AAPL": quote(175)})
    monkeypatch.setattr(
        execution_market, "fetch_current_prices", lambda _: {"PSKY": quote(9.775, NOW - timedelta(days=14))}
    )

    market = refresh_execution_market(
        decision={"ticker": "AAPL", "decision": "BUY"}, holdings=[{"ticker": "PSKY"}], market_open=True
    )

    assert market.rejection["code"] == "execution_guardrail_quote_unavailable"
    assert "PSKY" not in market.prices


def test_rejects_quotes_older_than_configured_maximum(monkeypatch):
    class Clock:
        calls = 0

        @classmethod
        def now(cls, _):
            cls.calls += 1
            return NOW + timedelta(seconds=31 if cls.calls > 1 else 0)

    monkeypatch.setattr(execution_market, "datetime", Clock)
    monkeypatch.setattr(execution_market, "fetch_prices_batch", lambda _: {"AAPL": quote(175)})

    market = refresh_execution_market(
        decision={"ticker": "AAPL", "decision": "BUY"},
        holdings=[],
        market_open=True,
        settings=load_settings({"EXECUTION_QUOTE_MAX_AGE_SECONDS": "30"}),
    )

    assert market.rejection["code"] == "execution_quote_stale"
