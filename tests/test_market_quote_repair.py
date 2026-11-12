"""Market-data repairs preserve executed trades and never synthesize intraday fills."""

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.repair_market_quotes import repair_market_quotes


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "portfolio.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent.parent / "db" / "schema.sql").read_text())
        conn.execute("INSERT INTO users (id,username,user_type) VALUES (1,'breakout','llm_agent')")
        conn.execute("INSERT INTO accounts (user_id,cash_balance_e8) VALUES (1,900000000000)")
        conn.execute(
            "INSERT INTO holdings (user_id,ticker,quantity_e8,average_cost_per_share_e8) VALUES (1,'PSKY',100000000,977500000)"
        )
        conn.execute(
            "INSERT INTO transactions (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8) VALUES (1,1,'PSKY','BUY',100000000,977500000,977500000)"
        )
        conn.execute(
            "INSERT INTO transactions (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8) VALUES (2,1,'PSKY','FEE',0,0,100000000)"
        )
        conn.executemany(
            "INSERT INTO ohlcv_cache (ticker,date,open,high,low,close,volume) VALUES ('PSKY',?,?,?,?,?,?)",
            [
                ("2026-10-12", 9.13, 9.285, 8.77, 9.16, 100),
                ("2026-10-13", 9.15, 9.4, 8.97, 9.27, 200),
                ("2026-10-14", 7.6, 7.98, 6.63, 7.06, 300),
            ],
        )
        conn.executemany(
            "INSERT INTO price_snapshots (id,ticker,price,snapshot_at) VALUES (?,?,?,?)",
            [
                (1, "PSKY", 9.2, "2026-10-13 15:00:00"),
                (2, "PSKY", 9.775, "2026-10-13 15:01:00"),
                (3, "PSKY", 9.775, "2026-10-14 06:00:00"),
                (4, "PSKY", 7.06, "2026-10-15 06:00:00"),
                (5, "PSKY", 7.26, "2026-10-16 06:00:00"),
                (6, "OTHER", 9.775, "2026-10-13 15:00:00"),
            ],
        )
    return path


def state(path):
    with sqlite3.connect(path) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in (
                "accounts",
                "holdings",
                "transactions",
                "execution_quote_audits",
                "decision_audits",
                "ohlcv_cache",
            )
        }


def test_dry_run_does_not_change_data_or_create_backup(database):
    before = database.read_bytes()
    report = repair_market_quotes(database, "psky")
    assert database.read_bytes() == before
    assert {operation["id"]: operation["status"] for operation in report["operations"]} == {
        1: "unchanged",
        2: "quarantine",
        3: "restore_close",
        4: "restore_close",
        5: "unverifiable",
    }
    assert not list(database.parent.glob("portfolio-before-market-data-repair-*.db"))


def test_apply_corrects_only_market_data_and_archives_every_original(database):
    before = state(database)
    report = repair_market_quotes(database, "PSKY", apply=True)
    assert state(database) == before
    with sqlite3.connect(database) as conn:
        conn.row_factory = sqlite3.Row
        rows = {row["id"]: dict(row) for row in conn.execute("SELECT * FROM price_snapshots")}
        assert 2 not in rows
        assert rows[3]["price"] == 9.27
        assert rows[3]["previous_close"] == 9.16
        assert rows[3]["volume"] == 200
        assert rows[3]["quoted_at"] == "2026-10-13T20:00:00+00:00"
        assert rows[3]["snapshot_at"] == "2026-10-14 06:00:00"
        assert rows[4]["price"] == 7.06
        assert rows[4]["quoted_at"] == "2026-10-14T20:00:00+00:00"
        assert rows[5]["quoted_at"] is None
        assert rows[6]["price"] == 9.775
        originals = [
            json.loads(row[0])
            for row in conn.execute("SELECT original_json FROM market_price_repairs ORDER BY source_snapshot_id")
        ]
        assert [row["id"] for row in originals] == [2, 3, 4]
        assert originals[0]["price"] == originals[1]["price"] == 9.775
        assert (
            conn.execute("SELECT replacement_json FROM market_price_repairs WHERE source_snapshot_id=2").fetchone()[0]
            is None
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    backup = Path(report["backup"])
    assert backup.exists() and backup.with_suffix(".json").exists()
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT price FROM price_snapshots WHERE id=2").fetchone()[0] == 9.775
    again = repair_market_quotes(database, "PSKY", apply=True)
    assert all(operation["status"] not in ("restore_close", "quarantine") for operation in again["operations"])
    assert state(database) == before


def test_plausible_intraday_price_is_not_given_an_invented_timestamp(database):
    repair_market_quotes(database, "PSKY", apply=True)
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT price,quoted_at FROM price_snapshots WHERE id=1").fetchone() == (9.2, None)


def test_missing_previous_session_does_not_invent_change_percentage(database):
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM ohlcv_cache WHERE date='2026-10-12'")
    report = repair_market_quotes(database, "PSKY")
    assert next(operation for operation in report["operations"] if operation["id"] == 3)["status"] == "unverifiable"


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO decision_batches (triggered_at,status) VALUES ('2026-10-30','running')",
        "INSERT INTO funnel_cycles (status) VALUES ('running')",
    ],
)
def test_running_work_refuses_repair(database, statement):
    with sqlite3.connect(database) as conn:
        conn.execute(statement)
    before = state(database)
    with pytest.raises(ValueError, match="running"):
        repair_market_quotes(database, "PSKY", apply=True)
    assert state(database) == before


def test_adjustment_basis_change_requires_manual_review(database):
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO corporate_actions (ticker,action_type,amount_per_share_e8,effective_date) VALUES ('PSKY','dividend',5000000,'2026-10-14')"
        )
    with pytest.raises(ValueError, match="corporate action"):
        repair_market_quotes(database, "PSKY")


def test_incomplete_bar_does_not_justify_removing_a_price(database):
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE ohlcv_cache SET high=NULL WHERE date='2026-10-13'")
    report = repair_market_quotes(database, "PSKY")
    assert next(operation for operation in report["operations"] if operation["id"] == 2)["status"] == "unverifiable"
