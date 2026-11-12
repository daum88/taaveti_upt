"""Scheduler integration for immutable decision snapshots and fresh simulated fills."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import application.decision_batches as decision_batches
from adapters.market_data.market_calendar import is_market_open
from services import execution_market
from services.decision_input import capture_decision_input
from services.execution_market import ExecutionMarket, ExecutionQuote


def _now():
    return datetime.now(UTC).isoformat()


def test_scheduler_uses_later_execution_quote_and_audits_both_facts(monkeypatch, tmp_path):
    from adapters.sqlite.connection import close_db, get_db, init_db

    close_db()
    monkeypatch.setattr("config.DB_PATH", tmp_path / "portfolio.db")
    init_db()
    agent = SimpleNamespace(id=1, username="agent", strategy_config=None)
    monkeypatch.setattr(decision_batches, "auto_enforce_risk_rules", lambda *_: [])
    monkeypatch.setattr(
        decision_batches,
        "refresh_execution_market",
        lambda **_: ExecutionMarket(
            MappingProxyType(
                {
                    "AAPL": ExecutionQuote(
                        "AAPL",
                        175.0,
                        "2026-08-01T12:05:00+00:00",
                        "test-yfinance",
                        "live_market",
                        "2026-08-01T12:04:00+00:00",
                    )
                }
            ),
            requested_tickers=("AAPL",),
        ),
    )

    def run_agent(**kwargs):
        kwargs["decision_audit"](
            {
                "provider": "test",
                "model_name": "test-model",
                "prompt_hash": "prompt",
                "context_hash": "context",
                "raw_response": '{"ticker":"AAPL","decision":"BUY"}',
                "parsed_decision": {"ticker": "AAPL", "decision": "BUY", "allocation_percentage": 0.1},
                "response_status": "parsed",
            }
        )
        return {"ticker": "AAPL", "decision": "BUY", "allocation_percentage": 0.1, "reasoning": "Buy"}

    monkeypatch.setattr(decision_batches, "run_agent", run_agent)
    with get_db() as conn:
        conn.execute("INSERT INTO users (id, username, user_type) VALUES (1, 'agent', 'llm_agent')")
        conn.execute("INSERT INTO accounts (user_id) VALUES (1)")
        conn.execute("INSERT INTO funnel_cycles (id, status) VALUES (9, 'completed')")
        conn.execute("INSERT INTO decision_batches (id, triggered_at, status) VALUES (1, ?, 'running')", (_now(),))
        conn.execute("INSERT INTO decision_batch_agents (batch_id, user_id, status) VALUES (1, 1, 'running')")

    decision_input = capture_decision_input(
        {"stocks": [{"ticker": "AAPL", "price": 150}], "cycle_id": 9, "market_open": True},
        quote_fetcher=lambda _: {},
        captured_at=datetime(2026, 8, 1, 12, tzinfo=UTC),
    )
    from adapters.sqlite.decision_batches import DecisionBatchStore

    DecisionBatchStore().record_input(1, decision_input)
    decision_batches.AgentDecisionProcessor().process(agent, decision_input, 1)

    with get_db() as conn:
        transaction = conn.execute(
            "SELECT price_per_share_e8, execution_quote_audit_id FROM transactions WHERE transaction_type='BUY'"
        ).fetchone()
        audit = conn.execute(
            "SELECT market_snapshot_at, execution_quote_captured_at, execution_status FROM decision_audits"
        ).fetchone()
        quote = conn.execute(
            "SELECT price, captured_at, source, quoted_at FROM execution_quote_audits WHERE id=?",
            (transaction["execution_quote_audit_id"],),
        ).fetchone()
    assert transaction["price_per_share_e8"] == 17_500_000_000
    assert audit["market_snapshot_at"] == "2026-08-01T12:00:00+00:00"
    assert audit["execution_quote_captured_at"] == "2026-08-01T12:05:00+00:00"
    assert audit["execution_status"] == "executed"
    assert tuple(quote) == (175.0, "2026-08-01T12:05:00+00:00", "test-yfinance", "2026-08-01T12:04:00+00:00")
    close_db()


@pytest.mark.parametrize(
    ("snapshot_at", "execution_at", "quoted_at", "rejection"),
    [
        ("2026-11-09T14:17:00+00:00", "2026-11-09T14:44:00+00:00", "2026-11-09T14:43:00+00:00", None),
        ("2026-11-09T20:55:00+00:00", "2026-11-09T21:05:00+00:00", "2026-11-09T21:00:00+00:00", None),
        (
            "2026-11-09T14:17:00+00:00",
            "2026-11-09T14:44:00+00:00",
            "2026-11-06T21:00:00+00:00",
            "execution_quote_unavailable",
        ),
        (
            "2026-11-09T20:55:00+00:00",
            "2026-11-09T21:05:00+00:00",
            "2026-11-06T21:00:00+00:00",
            "execution_quote_unavailable",
        ),
    ],
)
@pytest.mark.parametrize("transition_during_decision", [False, True])
def test_scheduler_rechecks_market_status_for_risk_and_execution(
    monkeypatch, tmp_path, snapshot_at, execution_at, quoted_at, rejection, transition_during_decision
):
    from adapters.sqlite.connection import close_db, get_db, init_db
    from adapters.sqlite.decision_batches import DecisionBatchStore

    close_db()
    monkeypatch.setattr("config.DB_PATH", tmp_path / "portfolio.db")
    init_db()
    tickers = ["CVX", "DUK", "HD", "JNJ", "KO", "PEP", "VOO"]
    snapshot_time = datetime.fromisoformat(snapshot_at)
    execution_time = datetime.fromisoformat(execution_at)
    live = is_market_open(execution_time)
    current_time = snapshot_time if transition_during_decision else execution_time

    class Clock:
        @classmethod
        def now(cls, _):
            return current_time

    monkeypatch.setattr(execution_market, "datetime", Clock)
    monkeypatch.setattr(decision_batches, "is_market_open", lambda: is_market_open(current_time))
    requested = []

    def fetch(tickers):
        requested.append(tickers)
        timestamp = quoted_at
        if current_time == snapshot_time:
            timestamp = (
                (snapshot_time - timedelta(minutes=1)).isoformat()
                if is_market_open(snapshot_time)
                else "2026-11-06T21:00:00+00:00"
            )
        return {ticker: {"price": 100.0, "quoted_at": timestamp} for ticker in tickers}

    monkeypatch.setattr(execution_market, "fetch_prices_batch", fetch)
    monkeypatch.setattr(execution_market, "fetch_current_prices", lambda _: {})
    decision = {"ticker": "CVX", "decision": "BUY", "allocation_percentage": 0.019, "reasoning": "Add on dip"}
    prompts, risk_prices = [], []

    def run_agent(**kwargs):
        nonlocal current_time
        current_time = execution_time
        prompts.append(kwargs["market_open"])
        kwargs["decision_audit"](
            {"provider": "test", "model_name": "test", "parsed_decision": decision, "response_status": "parsed"}
        )
        return decision

    with get_db() as conn:
        conn.execute("INSERT INTO users (id, username, user_type) VALUES (1, 'agent', 'llm_agent')")
        conn.execute("INSERT INTO accounts (user_id) VALUES (1)")
        conn.executemany(
            "INSERT INTO holdings (user_id, ticker, quantity_e8, average_cost_per_share_e8)"
            " VALUES (1, ?, 100000000, 10000000000)",
            [(ticker,) for ticker in tickers],
        )
        conn.execute("INSERT INTO funnel_cycles (id, status) VALUES (9, 'completed')")
        conn.execute("INSERT INTO decision_batches (id, triggered_at, status) VALUES (1, ?, 'running')", (snapshot_at,))
        conn.execute("INSERT INTO decision_batch_agents (batch_id, user_id, status) VALUES (1, 1, 'running')")

    snapshot = capture_decision_input(
        {"cycle_id": 9, "stocks": [{"ticker": "CVX", "price": 99}]},
        quote_fetcher=lambda _: {},
        captured_at=snapshot_time,
    )
    DecisionBatchStore().record_input(1, snapshot)
    try:
        decision_batches.AgentDecisionProcessor(
            market_refresher=execution_market.refresh_execution_market,
            risk_enforcer=lambda _, prices, __: risk_prices.append(prices) or [],
            agent_runner=run_agent,
        ).process(SimpleNamespace(id=1, username="agent", strategy_config=None), snapshot, 1)

        with get_db() as conn:
            trades = conn.execute("SELECT * FROM transactions WHERE transaction_type='BUY'").fetchall()
            audit = conn.execute("SELECT * FROM decision_audits").fetchone()
            quote_audits = conn.execute(
                "SELECT * FROM execution_quote_audits WHERE decision_audit_id=?", (audit["id"],)
            ).fetchall()

        assert requested == [tickers, tickers]
        assert prompts == [is_market_open(snapshot_time)]
        assert snapshot.market_open is not live
        assert audit["market_snapshot_at"] == snapshot_at
        expected_risk_prices = dict.fromkeys(tickers, 100.0) if transition_during_decision or not rejection else {}
        assert risk_prices == [expected_risk_prices]
        if rejection:
            assert trades == []
            assert audit["execution_status"] == "rejected"
            assert rejection in audit["execution_rejection_reason"]
            assert {quote["ticker"] for quote in quote_audits} == set(tickers)
            assert {quote["market_state"] for quote in quote_audits} == {"unavailable"}
            assert all(quote["price"] is None and quote["transaction_id"] is None for quote in quote_audits)
        else:
            assert len(trades) == 1
            assert trades[0]["market_closed"] == int(not live)
            assert trades[0]["price_per_share_e8"] == 10_000_000_000
            assert audit["execution_status"] == "executed"
            assert {quote["ticker"] for quote in quote_audits} == set(tickers)
            assert {quote["market_state"] for quote in quote_audits} == {"live_market" if live else "last_close"}
            assert {quote["quoted_at"] for quote in quote_audits} == {quoted_at}
    finally:
        close_db()
