"""Historical repairs use only verified session quotes and reconciled ledger state."""

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from scripts.backfill_leaderboard_history import backfill_history

DAY = date(2026, 10, 8)
BALANCE = Decimal(10_000)


@pytest.fixture
def database(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 12, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("scripts.backfill_leaderboard_history.datetime", FixedDatetime)
    path = tmp_path / "portfolio.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent.parent / "db/schema.sql").read_text())
        conn.executemany("INSERT INTO users (id,username,user_type) VALUES (?,?,'human')", [(1, "alice"), (2, "bob")])
        conn.executemany(
            "INSERT INTO accounts (user_id,cash_balance_e8) VALUES (?,?)", [(1, 860_100_000_000), (2, 800_000_000_000)]
        )
        conn.executemany(
            """INSERT INTO holdings (user_id,ticker,quantity_e8,average_cost_per_share_e8)
               VALUES (?,?,?,?)""",
            [(1, "AAPL", 1_200_000_000, 10_000_000_000), (2, "MSFT", 2_000_000_000, 5_000_000_000)],
        )
        conn.executemany(
            """INSERT INTO leaderboard_snapshots
               (user_id,total_portfolio_value_e8,cash_balance_e8,holdings_value_e8,pnl_total_e8,pnl_percent,snapshot_at)
               VALUES (?,1000000000000,?,100000000000,0,0,'2026-10-07T08:00:00+00:00')""",
            [(1, 900_000_000_000), (2, 800_000_000_000)],
        )
        conn.execute(
            """INSERT INTO funnel_cycles (id,started_at,completed_at,status,market_is_open)
               VALUES (1,'2026-10-08 08:20:00','2026-10-08 08:30:00','completed',0)"""
        )
        conn.executemany(
            """INSERT INTO price_snapshots (ticker,price,funnel_cycle_id,snapshot_at)
               VALUES (?,?,1,'2026-10-08 08:21:00')""",
            [("AAPL", 150), ("MSFT", 75)],
        )
        conn.executemany(
            "INSERT INTO ohlcv_cache (ticker,date,close) VALUES (?,?,?)",
            [("AAPL", "2026-10-07", 150), ("MSFT", "2026-10-06", 75)],
        )
        conn.executemany(
            """INSERT INTO transactions
               (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                cash_balance_before_e8,cash_balance_after_e8,executed_at)
               VALUES (1,'AAPL',?,?,0,?,?,?,?)""",
            [
                ("DIVIDEND", 0, 200_000_000, 900_000_000_000, 900_200_000_000, "2026-10-08T09:00:00+00:00"),
                ("BUY", 200_000_000, 40_000_000_000, 900_200_000_000, 860_200_000_000, "2026-10-08T16:00:00+00:00"),
                ("FEE", 0, 100_000_000, 860_200_000_000, 860_100_000_000, "2026-10-08T16:00:01+00:00"),
            ],
        )
    return path


def test_dry_run_reconstructs_before_later_buys_fees_and_dividends(database):
    results = backfill_history(database, [DAY], BALANCE)

    alice, bob = results
    assert alice.status == "ready"
    assert alice.snapshot_at == "2026-10-08T08:30:00+00:00"
    assert alice.total_value_e8 == 1_050_000_000_000
    assert alice.cash_balance_e8 == 900_000_000_000
    assert alice.holdings_value_e8 == 150_000_000_000
    assert alice.pnl_total_e8 == 50_000_000_000
    assert alice.pnl_percent == 5.0
    assert bob.status == "skipped"
    assert "MSFT" in bob.detail
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2
    assert list(database.parent.glob("*backfill*.db")) == []


def test_apply_backs_up_is_idempotent_and_does_not_change_portfolio_state(database):
    backfill_history(database, [DAY], BALANCE, apply=True)

    backups = list(database.parent.glob("*backfill*.db"))
    assert len(backups) == 1
    report = json.loads(backups[0].with_suffix(".json").read_text())
    assert report["results"][0]["total_value_e8"] == 1_050_000_000_000
    assert report["results"][1]["status"] == "skipped"
    with sqlite3.connect(backups[0]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2
    repeat = backfill_history(database, [DAY], BALANCE, apply=True)
    assert [result.status for result in repeat] == ["exists", "skipped"]
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 3
        assert conn.execute("SELECT cash_balance_e8 FROM accounts WHERE user_id=1").fetchone()[0] == 860_100_000_000
        assert conn.execute("SELECT quantity_e8 FROM holdings WHERE user_id=1").fetchone()[0] == 1_200_000_000
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3


def test_backfill_uses_capture_from_selected_cycle_not_a_later_quote(database):
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO price_snapshots (ticker,price,snapshot_at) VALUES ('AAPL',9999,'2026-10-09 08:00:00')"
        )

    assert backfill_history(database, [DAY], BALANCE)[0].total_value_e8 == 1_050_000_000_000


def test_backfill_reverses_later_sales_and_includes_earlier_dividends(database):
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE funnel_cycles SET completed_at='2026-10-08 10:00:00' WHERE id=1")
        conn.execute("UPDATE transactions SET transaction_type='SELL' WHERE transaction_type='BUY'")
        conn.execute(
            """UPDATE transactions SET cash_balance_after_e8=940200000000
               WHERE transaction_type='SELL'"""
        )
        conn.execute(
            """UPDATE transactions SET cash_balance_before_e8=940200000000, cash_balance_after_e8=940100000000
               WHERE transaction_type='FEE'"""
        )
        conn.execute("UPDATE accounts SET cash_balance_e8=940100000000 WHERE user_id=1")
        conn.execute("UPDATE holdings SET quantity_e8=800000000 WHERE user_id=1")

    result = backfill_history(database, [DAY], BALANCE)[0]

    assert result.status == "ready"
    assert result.cash_balance_e8 == 900_200_000_000
    assert result.holdings_value_e8 == 150_000_000_000


@pytest.mark.parametrize(
    "statement,reason",
    [
        ("UPDATE transactions SET cash_balance_before_e8=1 WHERE transaction_type='BUY'", "discontinuity"),
        ("UPDATE transactions SET cash_balance_after_e8=1 WHERE transaction_type='BUY'", "checkpoint"),
        ("UPDATE accounts SET cash_balance_e8=1 WHERE user_id=1", "does not reconcile"),
        ("UPDATE holdings SET quantity_e8=1 WHERE user_id=1", "negative reconstructed"),
        ("DELETE FROM leaderboard_snapshots WHERE user_id=1", "no trusted portfolio snapshot"),
        ("UPDATE price_snapshots SET price=0 WHERE ticker='AAPL'", "unverified quotes"),
        ("UPDATE ohlcv_cache SET close=NULL WHERE ticker='AAPL'", "unverified quotes"),
        (
            """INSERT INTO corporate_actions (ticker,action_type,effective_date,applied_to_holdings)
               VALUES ('AAPL','split','2026-10-09',1)""",
            "corporate action",
        ),
        (
            """INSERT INTO ledger_repairs
               (user_id,source_transaction_id,previous_cash_balance_e8,repaired_cash_balance_e8,actor,reason,repaired_at)
               VALUES (1,1,1,2,'operator','test','2026-10-09 12:00:00')""",
            "cash was repaired",
        ),
    ],
)
def test_backfill_refuses_untrustworthy_state(database, statement, reason):
    with sqlite3.connect(database) as conn:
        conn.execute(statement)

    result = backfill_history(database, [DAY], BALANCE)[0]

    assert result.status == "skipped"
    assert reason in result.detail


def test_apply_rolls_back_if_a_requested_day_has_no_usable_cycle(database):
    with pytest.raises(ValueError, match="no completed pre-market cycle"):
        backfill_history(database, [DAY, date(2026, 10, 9)], BALANCE, apply=True)

    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 2


def test_backfill_refuses_today_and_running_decision_batches(database):
    with pytest.raises(ValueError, match="dates must be in the past"):
        backfill_history(database, [date(2026, 10, 12)], BALANCE)
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO decision_batches (triggered_at,status) VALUES ('2026-10-12','running')")
    with pytest.raises(ValueError, match="decision batch is running"):
        backfill_history(database, [DAY], BALANCE)
