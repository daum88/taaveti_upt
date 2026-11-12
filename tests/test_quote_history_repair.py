"""Conservative quote-history repairs preserve the ledger and never guess prices."""

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from db.money import to_e8
from scripts import repair_quote_history as repair


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "portfolio.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent.parent / "db" / "schema.sql").read_text())
        conn.executemany(
            "INSERT INTO users (id,username,user_type) VALUES (?,?,'llm_agent')", [(1, "breakout"), (2, "other")]
        )
        conn.execute("INSERT INTO accounts (user_id,cash_balance_e8) VALUES (1,?)", (to_e8(8999),))
        conn.execute("INSERT INTO accounts (user_id) VALUES (2)")
        conn.execute(
            "INSERT INTO holdings (user_id,ticker,quantity_e8,average_cost_per_share_e8) VALUES (1,'PSKY',?,?)",
            (to_e8(100), to_e8(10)),
        )
        conn.execute(
            """INSERT INTO transactions
               (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                cash_balance_before_e8,cash_balance_after_e8,executed_at)
               VALUES (1,1,'PSKY','BUY',?,?,?,?,?,'2026-10-13T14:00:00+00:00')""",
            (to_e8(100), to_e8(10), to_e8(1000), to_e8(10000), to_e8(9000)),
        )
        conn.execute(
            """INSERT INTO transactions
               (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                cash_balance_before_e8,cash_balance_after_e8,executed_at)
               VALUES (2,1,'PSKY','FEE',0,0,?,?,?,'2026-10-13T14:00:01+00:00')""",
            (to_e8(1), to_e8(9000), to_e8(8999)),
        )
        for user_id, at in [
            (1, "2026-10-12T15:00:00+00:00"),
            (1, "2026-10-13T15:00:00+00:00"),
            (1, "2026-10-14T15:00:00+00:00"),
            (2, "2026-10-14T15:00:00+00:00"),
        ]:
            conn.execute(
                """INSERT INTO leaderboard_snapshots
                   (user_id,total_portfolio_value_e8,cash_balance_e8,holdings_value_e8,pnl_total_e8,pnl_percent,snapshot_at)
                   VALUES (?,?,?,?,0,0,?)""",
                (user_id, to_e8(10000), to_e8(9000), to_e8(1000), at),
            )
        conn.executemany(
            "INSERT INTO ohlcv_cache (ticker,date,close) VALUES ('PSKY',?,?)", [("2026-10-13", 8), ("2026-10-14", 7.5)]
        )

    class Clock(datetime):
        @classmethod
        def now(cls, _):
            return datetime(2026, 10, 15, 12, tzinfo=UTC)

    monkeypatch.setattr(repair, "datetime", Clock)
    return path


def run(path, *, apply=False):
    return repair.repair_quote_history(
        path, "breakout", "PSKY", Decimal(10), "Undated provider fallback confirmed", Decimal(10000), apply=apply
    )


def ledger(path):
    with sqlite3.connect(path) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in ("accounts", "holdings", "transactions")
        }


def test_dry_run_is_read_only_and_reconstructs_actual_session_closes(database):
    before = database.read_bytes()
    report = run(database)
    assert database.read_bytes() == before
    assert report["flagged_trades"] == [1]
    assert report["quarantined_snapshots"] == [2, 3]
    assert [(point["snapshot_at"], point["total_portfolio_value_e8"]) for point in report["closing_values"]] == [
        ("2026-10-13T20:00:00+00:00", to_e8(9799)),
        ("2026-10-14T20:00:00+00:00", to_e8(9749)),
    ]
    assert not list(database.parent.glob("portfolio-before-quote-repair-*.db"))


def test_apply_archives_originals_flags_execution_and_preserves_ledger(database):
    original_ledger = ledger(database)
    report = run(database, apply=True)
    assert ledger(database) == original_ledger
    with sqlite3.connect(database) as conn:
        originals = [
            json.loads(row[0])
            for row in conn.execute("SELECT original_json FROM valuation_quarantine ORDER BY source_snapshot_id")
        ]
        assert [row["id"] for row in originals] == [2, 3]
        assert [row[0] for row in conn.execute("SELECT transaction_id FROM execution_integrity_issues")] == [1]
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots WHERE user_id=2").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    backup = Path(report["backup"])
    assert backup.exists() and backup.with_suffix(".json").exists()
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT COUNT(*) FROM valuation_quarantine").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM leaderboard_snapshots").fetchone()[0] == 4
    assert run(database, apply=True)["status"] == "already reviewed"
    assert ledger(database) == original_ledger


def test_missing_closing_data_is_not_filled_from_a_stale_price(database):
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM ohlcv_cache WHERE date='2026-10-14'")
        conn.execute("INSERT INTO price_snapshots (ticker,price) VALUES ('PSKY',10)")
    report = run(database)
    assert len(report["closing_values"]) == 1
    assert report["skipped"] == [{"session": "2026-10-14", "reason": "unverified closing prices: PSKY"}]


def test_invalid_cash_ledger_refuses_entire_repair(database):
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE transactions SET cash_balance_after_e8=1 WHERE id=2")
    with pytest.raises(ValueError, match="cash ledger discontinuity"):
        run(database, apply=True)
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM valuation_quarantine").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM execution_integrity_issues").fetchone()[0] == 0


def test_corporate_action_refuses_quantity_reconstruction(database):
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO corporate_actions (ticker,action_type,ratio,effective_date,applied_to_holdings) VALUES ('PSKY','split',2,'2026-10-14',1)"
        )
    with pytest.raises(ValueError, match="corporate action"):
        run(database)


def test_running_batch_refuses_repair(database):
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO decision_batches (triggered_at,status) VALUES ('2026-10-15','running')")
    with pytest.raises(ValueError, match="decision batch is running"):
        run(database, apply=True)
