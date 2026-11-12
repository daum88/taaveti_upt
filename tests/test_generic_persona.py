"""Generic persona prompt/context rendering for position caps and rejection feedback."""

import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from services.personas.generic import (
    build_experiment_context,
    build_generic_context,
    build_generic_system_prompt,
    build_rotation_note,
)


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch, tmp_path):
    from adapters.sqlite.connection import close_db, init_db

    close_db()
    monkeypatch.setattr("config.DB_PATH", tmp_path / "portfolio.db")
    init_db()
    yield
    close_db()


def _decision_input(tickers):
    return SimpleNamespace(
        funnel_stocks=[{"ticker": ticker, "price": 100, "change_percent": 0} for ticker in tickers],
        market_open=True,
        prices={ticker: {"price": 100, "change_percent": 0} for ticker in tickers},
        features={},
        spy_quote=None,
        captured_at="2026-10-12T14:00:00+00:00",
    )


def _holdings(count):
    return [{"ticker": f"T{index}", "quantity": 1, "average_cost_per_share": 100} for index in range(count)]


@pytest.mark.parametrize("autonomous", [False, True])
def test_system_prompt_explains_fee_efficient_sizing_and_explicit_exits(autonomous):
    prompt = build_generic_system_prompt("agent", {"autonomous": autonomous})

    assert "at least 100 times the per-trade fee" in prompt
    assert "at most 1% fee" in prompt
    assert "not a rounded portfolio weight" in prompt
    assert "allocation_percentage 1.0" in prompt


def test_context_warns_when_exactly_at_position_cap():
    holdings = _holdings(7)
    tickers = [holding["ticker"] for holding in holdings]

    context = build_generic_context(
        "agent", {"max_positions": 7}, [], holdings, 3_000, 10_000, decision_input=_decision_input(tickers)
    )

    assert "AT POSITION CAP (7/7)" in context
    assert "new-position BUYs are rejected" in context
    assert "OVER 7 POSITIONS" not in context


def test_context_does_not_warn_below_position_cap():
    holdings = _holdings(6)
    tickers = [holding["ticker"] for holding in holdings]

    context = build_generic_context(
        "agent", {"max_positions": 7}, [], holdings, 3_000, 10_000, decision_input=_decision_input(tickers)
    )

    assert "POSITION CAP" not in context


def test_context_renders_recently_blocked_decisions_with_rotation_guidance():
    rejections = [
        {
            "ticker": "AAPL",
            "action": "BUY",
            "code": "max_positions_reached",
            "message": "Maximum open positions (7) reached",
            "created_at": "2026-08-01T12:00:00Z",
        }
    ]

    context = build_generic_context(
        "agent", {}, [], [], 10_000, 10_000, decision_input=_decision_input([]), recent_rejections=rejections
    )

    assert "RECENTLY BLOCKED DECISIONS (1) — NOT EXECUTED" in context
    assert "✖ BUY AAPL — Maximum open positions (7) reached (2026-08-01)" in context
    assert "rotation offer" in context


def test_context_renders_generic_guidance_for_other_rejections():
    rejections = [
        {
            "ticker": "AAPL",
            "action": "BUY",
            "code": "execution_quote_unavailable",
            "message": "Fresh execution quote unavailable for AAPL",
            "created_at": "2026-08-01T12:00:00Z",
        }
    ]

    context = build_generic_context(
        "agent", {}, [], [], 10_000, 10_000, decision_input=_decision_input([]), recent_rejections=rejections
    )

    assert "RECENTLY BLOCKED DECISIONS" in context
    assert "Do not retry the same action unless its blocker is resolved." in context
    assert "rotation offer" not in context


def test_context_without_rejections_omits_the_blocked_section():
    context = build_generic_context("agent", {}, [], [], 10_000, 10_000, decision_input=_decision_input([]))

    assert "BLOCKED" not in context


def test_rotation_note_restricts_the_followup_to_a_full_sell_or_hold():
    note = build_rotation_note(
        {"ticker": "AAPL", "allocation_percentage": 0.5},
        "Maximum open positions (7) reached",
        ["MSFT", "TSLA"],
    )

    assert "ROTATION OFFER" in note
    assert "BUY AAPL (50% of portfolio) was rejected: Maximum open positions (7) reached" in note
    assert "MSFT, TSLA" in note
    assert "allocation_percentage 1.0" in note
    assert "HOLD" in note


def test_rotation_note_replaces_the_default_final_instruction():
    context = build_generic_context(
        "agent",
        {},
        [],
        [],
        10_000,
        10_000,
        decision_input=_decision_input([]),
        rotation_note="ROTATION OFFER — test",
    )

    assert "ROTATION OFFER — test" in context
    assert "Pick ONE action" not in context


@pytest.mark.parametrize("autonomous", [False, True])
def test_context_includes_the_shared_snapshot_horizon_without_changing_strategy(autonomous):
    context = build_generic_context(
        "agent",
        {"autonomous": autonomous},
        [],
        [],
        10_000,
        10_000,
        decision_input=_decision_input([]),
        experiment_end_date=date(2026, 11, 30),
        rotation_note="ROTATION OFFER — test",
    )

    assert "Experiment end date: 2026-11-30 (inclusive, America/New_York)" in context
    assert "Context date: 2026-10-12 (America/New_York)" in context
    assert "Remaining horizon: 49 calendar days" in context
    assert "final mark-to-market portfolio value" in context
    assert "does not require selling holdings or taking extra risk" in context
    assert "ROTATION OFFER — test" in context


@pytest.mark.parametrize(
    ("as_of", "context_date", "remaining", "status"),
    [
        ("2026-10-12T02:00:00+00:00", "2026-10-11", 50, ""),
        ("2026-11-30T04:59:59+00:00", "2026-11-29", 1, ""),
        ("2026-11-30T05:00:00+00:00", "2026-11-30", 0, "Today is the final evaluation date."),
        ("2026-12-01T04:59:59+00:00", "2026-11-30", 0, "Today is the final evaluation date."),
        ("2026-12-01T05:00:00+00:00", "2026-12-01", 0, "evaluation date has passed"),
    ],
)
def test_experiment_horizon_respects_new_york_dates_and_inclusive_deadline(as_of, context_date, remaining, status):
    context = build_experiment_context(date(2026, 11, 30), as_of=datetime.fromisoformat(as_of))

    assert f"Context date: {context_date}" in context
    assert f"Remaining horizon: {remaining} calendar days" in context
    if status:
        assert status in context
    else:
        assert "final evaluation date." not in context
        assert "evaluation date has passed" not in context


def test_experiment_horizon_uses_current_time_for_interactive_context(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is UTC
            return datetime(2026, 10, 12, 14, tzinfo=UTC)

    monkeypatch.setattr("services.personas.generic.datetime", FixedDatetime)

    context = build_generic_context("agent", {}, [], [], 10_000, 10_000, experiment_end_date=date(2026, 11, 30))

    assert "Context date: 2026-10-12" in context
    assert "Remaining horizon: 49 calendar days" in context


def test_experiment_horizon_rejects_naive_timestamps():
    with pytest.raises(ValueError, match="timezone-aware"):
        build_experiment_context(date(2026, 11, 30), as_of=datetime(2026, 10, 12))
