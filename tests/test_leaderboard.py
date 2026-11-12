"""Tests for leaderboard valuation and explicitly persisted chart history."""

import math
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from settings import load_settings


@pytest.fixture
def database(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript((Path(__file__).parent.parent / "db" / "schema.sql").read_text())
    conn.executemany(
        "INSERT INTO users (id, username, user_type) VALUES (?, ?, 'human')",
        [(1, "alice"), (2, "bob")],
    )
    conn.executemany(
        "INSERT INTO accounts (user_id, cash_balance_e8) VALUES (?, ?)",
        [(1, 900_000_000_000), (2, 800_000_000_000)],
    )
    conn.executemany(
        """INSERT INTO holdings (user_id, ticker, quantity_e8, average_cost_per_share_e8)
           VALUES (?, ?, ?, ?)""",
        [(1, "AAPL", 1_000_000_000, 100_00000000), (2, "MSFT", 2_000_000_000, 50_00000000)],
    )
    conn.commit()

    @contextmanager
    def get_db():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr("adapters.sqlite.leaderboard.get_db", get_db)
    yield conn
    conn.close()


def test_multi_model_account_uses_short_dashboard_label(database):
    import services.leaderboard as leaderboard

    database.execute("UPDATE users SET user_type='llm_agent', decision_architecture='multi_model' WHERE id=1")
    snapshot = leaderboard.compute_portfolio_snapshot(1, {"AAPL": 150})

    assert snapshot["username"] == "alice"
    assert snapshot["display_name"] == "AI Committee"


def test_portfolio_snapshot_exposes_holding_opening_date(database):
    import services.leaderboard as leaderboard

    database.execute("UPDATE holdings SET opened_at = '2025-03-01T12:34:56.000Z' WHERE user_id = 1 AND ticker = 'AAPL'")
    snapshot = leaderboard.compute_portfolio_snapshot(1, {"AAPL": 150})

    assert snapshot["holdings"][0]["opened_at"] == "2025-03-01T12:34:56.000Z"


def test_leaderboard_fetches_all_held_tickers_once_and_refresh_does_not_persist(database, monkeypatch):
    import services.leaderboard as leaderboard

    calls = []

    def fetch_prices(tickers):
        calls.append(tickers)
        return {"AAPL": {"price": 150.0}, "MSFT": {"price": 75.0}}

    monkeypatch.setattr(leaderboard, "fetch_display_prices_batch", fetch_prices)

    rankings = leaderboard.get_leaderboard()

    assert calls == [["AAPL", "MSFT"]]
    assert [ranking["username"] for ranking in rankings] == ["alice", "bob"]
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 0


def test_persisted_snapshots_are_retained_per_user_without_affecting_refreshes(database, monkeypatch):
    import services.leaderboard as leaderboard

    settings = replace(load_settings(), leaderboard_snapshot_retention_per_user=2)
    monkeypatch.setattr(
        leaderboard,
        "fetch_prices_batch",
        lambda _: {"AAPL": {"price": 150.0}, "MSFT": {"price": 75.0}},
    )

    for _ in range(3):
        leaderboard.persist_leaderboard_snapshots(settings=settings)

    counts = database.execute(
        "SELECT user_id, COUNT(*) AS count FROM leaderboard_snapshots GROUP BY user_id ORDER BY user_id"
    ).fetchall()
    assert [(row["user_id"], row["count"]) for row in counts] == [(1, 2), (2, 2)]

    leaderboard.get_leaderboard()

    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 4


def test_missing_held_ticker_only_skips_affected_portfolios(database):
    import services.leaderboard as leaderboard

    rankings = leaderboard.persist_leaderboard_snapshots({"AAPL": 150})

    assert len(rankings) == 2
    assert [row[0] for row in database.execute("SELECT user_id FROM leaderboard_snapshots")] == [1]


def test_display_snapshot_falls_back_to_last_captured_price_before_cost(database):
    import services.leaderboard as leaderboard

    database.execute(
        "INSERT INTO price_snapshots (ticker, price, snapshot_at) VALUES ('MSFT', 72.5, '2026-08-18 20:00:00')"
    )
    database.commit()

    snapshot = leaderboard.compute_portfolio_snapshot(2, {})
    assert snapshot["holdings"][0]["current_price"] == leaderboard.dec("72.5")
    assert snapshot["valuation_warnings"] == [
        "MSFT: current quote unavailable; displayed value uses an unverified fallback."
    ]

    database.execute("DELETE FROM price_snapshots")
    database.commit()
    snapshot = leaderboard.compute_portfolio_snapshot(2, {})
    assert snapshot["holdings"][0]["current_price"] == leaderboard.dec("50")  # average_cost


@pytest.mark.parametrize("current_price", [None, 0, -1, math.nan, math.inf, True, "invalid", 80])
def test_simulation_ranking_uses_latest_cached_price_when_current_quote_is_unavailable(database, current_price):
    import services.leaderboard as leaderboard

    database.executemany(
        "INSERT INTO price_snapshots (ticker, price, snapshot_at) VALUES ('MSFT', ?, ?)",
        [(60, "2026-10-29 20:00:00"), (90, "2026-10-30 20:00:00")],
    )
    before = [tuple(row) for row in database.execute("SELECT * FROM price_snapshots ORDER BY id")]

    rankings = leaderboard.get_leaderboard({"AAPL": 50, "MSFT": current_price})
    snapshot = rankings[0]
    expected_price = leaderboard.dec("80" if current_price == 80 else "90")

    assert snapshot["username"] == "bob"
    assert snapshot["rank"] == 1
    assert snapshot["holdings"][0]["current_price"] == expected_price
    assert snapshot["holdings_value"] == 20 * expected_price
    assert snapshot["total_value"] == 8000 + 20 * expected_price
    assert snapshot["pnl_total"] == snapshot["total_value"] - 10000
    assert [tuple(row) for row in database.execute("SELECT * FROM price_snapshots ORDER BY id")] == before
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 0


@pytest.mark.parametrize("invalid_price", [None, 0, -1, math.nan, math.inf, True, "invalid"])
def test_invalid_held_ticker_price_only_skips_affected_portfolios(database, invalid_price):
    import services.leaderboard as leaderboard

    leaderboard.persist_leaderboard_snapshots({"AAPL": 150, "MSFT": invalid_price})

    assert [row[0] for row in database.execute("SELECT user_id FROM leaderboard_snapshots")] == [1]


def test_disputed_execution_remains_visible_even_with_complete_current_quotes(database):
    import services.leaderboard as leaderboard

    database.execute(
        """INSERT INTO transactions
           (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8)
           VALUES (1,1,'PSKY','SELL',1,1,1)"""
    )
    database.execute(
        "INSERT INTO execution_integrity_issues (transaction_id,reason,evidence_json) VALUES (1,?, '{}')",
        ("PSKY: unverified historical execution price; portfolio return is provisional.",),
    )

    snapshot = leaderboard.compute_portfolio_snapshot(1, {"AAPL": 150})

    assert snapshot["valuation_warnings"] == [
        "PSKY: unverified historical execution price; portfolio return is provisional."
    ]
    assert leaderboard.compute_portfolio_snapshot(2, {"MSFT": 75})["valuation_warnings"] == []


def test_cash_only_portfolios_persist_without_quotes(database):
    import services.leaderboard as leaderboard

    database.execute("DELETE FROM holdings")
    database.commit()

    rankings = leaderboard.persist_leaderboard_snapshots()

    assert len(rankings) == 2
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2


def test_failed_quote_refresh_preserves_affected_users_history(database):
    import services.leaderboard as leaderboard

    complete_prices = {"AAPL": 150, "MSFT": 75}
    leaderboard.persist_leaderboard_snapshots(complete_prices)
    before = [tuple(row) for row in database.execute("SELECT * FROM leaderboard_snapshots ORDER BY id")]

    leaderboard.persist_leaderboard_snapshots({"AAPL": 150})

    after = [tuple(row) for row in database.execute("SELECT * FROM leaderboard_snapshots ORDER BY id")]
    assert after[: len(before)] == before
    assert len(after) == len(before) + 1
    assert after[-1][1] == 1


def test_daily_snapshot_is_once_per_utc_day_and_retries_after_missing_quotes(database, monkeypatch):
    import services.leaderboard as leaderboard

    first_day = datetime(2026, 7, 31, 15, tzinfo=UTC)
    next_day = datetime(2026, 8, 1, 15, tzinfo=UTC)
    monkeypatch.setattr(
        leaderboard, "fetch_prices_batch", lambda _: {"AAPL": {"price": 150.0}, "MSFT": {"price": 75.0}}
    )

    assert leaderboard.persist_daily_leaderboard_snapshot(first_day) is True
    assert leaderboard.persist_daily_leaderboard_snapshot(first_day) is False
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2
    assert leaderboard.persist_daily_leaderboard_snapshot(next_day) is True
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 4

    database.execute("DELETE FROM leaderboard_snapshots")
    database.commit()
    monkeypatch.setattr(leaderboard, "fetch_prices_batch", lambda _: {"AAPL": {"price": 150.0}})
    assert leaderboard.persist_daily_leaderboard_snapshot(first_day) is True
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 1
    assert leaderboard.persist_daily_leaderboard_snapshot(first_day) is False
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 1

    monkeypatch.setattr(
        leaderboard, "fetch_prices_batch", lambda _: {"AAPL": {"price": 160.0}, "MSFT": {"price": 75.0}}
    )
    assert leaderboard.persist_daily_leaderboard_snapshot(first_day) is True
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2
    assert (
        database.execute("SELECT total_portfolio_value_e8 FROM leaderboard_snapshots WHERE user_id=1").fetchone()[0]
        == 1_050_000_000_000
    )


def test_daily_snapshot_deduplicates_even_when_the_precheck_is_stale(database, monkeypatch):
    import services.leaderboard as leaderboard

    monkeypatch.setattr(leaderboard._store, "snapshot_user_ids_on", lambda _: set())
    monkeypatch.setattr(
        leaderboard, "fetch_prices_batch", lambda _: {"AAPL": {"price": 150.0}, "MSFT": {"price": 75.0}}
    )
    now = datetime(2026, 10, 8, 8, tzinfo=UTC)

    assert leaderboard.persist_daily_leaderboard_snapshot(now) is True
    assert leaderboard.persist_daily_leaderboard_snapshot(now) is False
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2


def test_daily_snapshot_retries_user_missing_from_a_trade_snapshot(database, monkeypatch):
    import services.leaderboard as leaderboard

    leaderboard.persist_leaderboard_snapshots({"AAPL": 150})
    monkeypatch.setattr(
        leaderboard, "fetch_prices_batch", lambda _: {"AAPL": {"price": 160.0}, "MSFT": {"price": 75.0}}
    )

    assert leaderboard.persist_daily_leaderboard_snapshot() is True
    assert leaderboard.persist_daily_leaderboard_snapshot() is False
    assert database.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2


def test_snapshot_does_not_persist_display_fallbacks_and_keeps_cash_only_users(database, caplog):
    import services.leaderboard as leaderboard

    database.execute("DELETE FROM holdings WHERE user_id=1")
    database.execute("INSERT INTO price_snapshots (ticker, price) VALUES ('MSFT', 75)")

    leaderboard.persist_leaderboard_snapshots({})

    assert [row[0] for row in database.execute("SELECT user_id FROM leaderboard_snapshots")] == [1]
    assert "bob" in caplog.text
    assert "MSFT" in caplog.text


def test_shared_missing_ticker_blocks_all_its_holders_but_not_other_users(database):
    import services.leaderboard as leaderboard

    database.execute("INSERT INTO users (id, username, user_type) VALUES (3, 'carol', 'human')")
    database.execute(
        "INSERT INTO holdings (user_id, ticker, quantity_e8, average_cost_per_share_e8) VALUES (1, 'MSFT', 1, 1)"
    )

    rankings = leaderboard.persist_leaderboard_snapshots({"AAPL": 150})

    assert len(rankings) == 3
    assert [row[0] for row in database.execute("SELECT user_id FROM leaderboard_snapshots")] == [3]


def test_snapshot_rechecks_actual_holdings_when_the_ticker_list_changes(database, monkeypatch):
    import services.leaderboard as leaderboard

    monkeypatch.setattr(leaderboard._store, "held_tickers", lambda: ["AAPL"])

    leaderboard.persist_leaderboard_snapshots({"AAPL": 150})

    assert [row[0] for row in database.execute("SELECT user_id FROM leaderboard_snapshots")] == [1]
