import asyncio
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from adapters.web import app as web_app
from application.decision_batches import DecisionBatchRunner
from application.simulation_operations import SimulationOperations
from services.filing_briefs import FilingBriefRefresher
from services.scheduler import MarketRefreshScheduler
from services.trading_freeze import (
    TRADING_FROZEN_CODE,
    TradingFrozenError,
    ensure_trading_open,
    freeze_boundary,
    is_trading_frozen,
)
from settings import load_settings


def _settings(end_date: str = "2026-11-30"):
    return load_settings({"EXPERIMENT_END_DATE": end_date})


@pytest.mark.parametrize(
    ("now", "frozen"),
    [
        (datetime(2026, 11, 30, 20, 0, tzinfo=UTC), False),
        (datetime(2026, 12, 1, 4, 59, tzinfo=UTC), False),
        (datetime(2026, 12, 1, 5, 0, tzinfo=UTC), True),
        (datetime(2026, 12, 2, 12, 0, tzinfo=UTC), True),
    ],
)
def test_trading_freezes_at_the_start_of_the_day_after_the_experiment_end(now, frozen):
    assert is_trading_frozen(_settings(), now) is frozen


def test_freeze_boundary_is_end_of_the_final_day_in_new_york():
    assert freeze_boundary(_settings()).isoformat() == "2026-12-01T00:00:00-05:00"


def test_ensure_trading_open_raises_a_coded_error_when_frozen():
    with pytest.raises(TradingFrozenError, match="experiment period ended on 2026-11-30") as error:
        ensure_trading_open(_settings(), datetime(2026, 12, 2, tzinfo=UTC))
    assert error.value.code == TRADING_FROZEN_CODE


def test_ensure_trading_open_allows_trades_during_the_period():
    ensure_trading_open(_settings(), datetime(2026, 11, 29, 15, tzinfo=UTC))


def test_leaderboard_snapshots_are_not_written_after_the_freeze(monkeypatch):
    from services import leaderboard

    writes = []
    monkeypatch.setattr(leaderboard._store, "retain", lambda *a, **k: writes.append(a) or 0)
    monkeypatch.setattr(leaderboard, "get_leaderboard", lambda *a, **k: [])
    monkeypatch.setattr(leaderboard, "_current_prices_for_held_tickers", lambda *a, **k: {})
    monkeypatch.setattr(leaderboard._store, "user_ids", lambda: [])
    monkeypatch.setattr(leaderboard._store, "snapshot_user_ids_on", lambda *a, **k: set())

    settings = _settings("2000-01-01")
    assert leaderboard.persist_daily_leaderboard_snapshot(datetime(2026, 12, 2, tzinfo=UTC), settings=settings) is False
    leaderboard.persist_leaderboard_snapshots(settings=settings)
    assert writes == []


def test_frozen_services_do_not_dispatch_work():
    settings = _settings("2000-01-01")
    unexpected_work = Mock(side_effect=AssertionError("Background work must not start"))
    scheduler = MarketRefreshScheduler(
        settings=settings, interrupted_cycle_recoverer=unexpected_work, history_refresher=unexpected_work
    )
    batches = DecisionBatchRunner(
        settings=settings,
        agent_loader=unexpected_work,
        batch_starter=unexpected_work,
        store=Mock(spec_set=["recover_interrupted"]),
    )
    batches._store.recover_interrupted.side_effect = unexpected_work
    runtime = web_app.AppRuntime(settings=settings, scheduler=scheduler, decision_batch_runner=batches)

    async def verify_lifecycle():
        await runtime.start()
        try:
            assert runtime._background_tasks == ()
            assert scheduler.status()["running"] is False
            assert scheduler.status()["next_run"] is None
            assert scheduler.trigger_if_required() is False
            assert batches.start(datetime.now(UTC))["reason"] == TRADING_FROZEN_CODE
            assert FilingBriefRefresher(settings=settings, refresher=unexpected_work).trigger(["SPY"]) is False
        finally:
            await runtime.stop()

    asyncio.run(verify_lifecycle())
    unexpected_work.assert_not_called()


def test_frozen_app_keeps_history_available_but_never_runs_mutations_or_llm(monkeypatch):
    unexpected_work = Mock(side_effect=AssertionError("Archive must not write or run LLM calls"))
    monkeypatch.setattr(web_app, "init_db", unexpected_work)
    monkeypatch.setattr(web_app.reports.report_narrative, "build_analysis", unexpected_work)
    settings = _settings("2000-01-01")
    scheduler = MarketRefreshScheduler(settings=settings)
    operations = SimulationOperations(
        scheduler, settings=settings, provider_health=unexpected_work, quote_fetcher=unexpected_work
    )
    runtime = web_app.AppRuntime(settings=settings, scheduler=scheduler)
    app = web_app.create_app(runtime=runtime, settings=settings, simulation_operations=operations)
    monkeypatch.setattr(
        app.state.portfolio_queries,
        "history",
        lambda: {"history": {}, "users": {}, "market_closed_intervals": []},
    )
    with TestClient(app) as client:
        assert '<body data-archive-end-date="2000-01-01">' in client.get("/").text
        for path in (
            "/api/trade",
            "/api/reset",
            "/api/cycle",
            "/api/cycle/check",
            "/api/filing-briefs/refresh",
            "/api/decision-batches",
            "/api/build-portfolio/test",
            "/api/analyze/test",
            "/api/chat/test",
        ):
            response = client.post(path)
            assert response.status_code == 409, path
            assert response.json()["code"] == TRADING_FROZEN_CODE
        assert client.get("/api/reports/analysis", params={"user_id": 1, "month": "1999-12"}).status_code == 409
        assert client.get("/api/portfolio-history").status_code == 200
        assert client.get("/api/health").json()["provider"]["reachable"] is False
    with pytest.raises(TradingFrozenError):
        operations.reset()
    unexpected_work.assert_not_called()
