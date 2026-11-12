"""Simulation refunds retire positions without inventing market executions."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from adapters.sqlite.connection import close_db
from adapters.sqlite.corporate_actions import CorporateActionStore
from adapters.sqlite.leaderboard import LeaderboardStore
from db.money import to_e8
from scripts.remove_simulation_instrument import remove_simulation_instrument
from scripts.repair_quote_history import _state_at
from services.execution_engine import ExecutionError, execute_buy
from services.reporting import _trading_section

SCHEMA = (Path(__file__).parent.parent / "db/schema.sql").read_text()


@pytest.fixture
def database(tmp_path, monkeypatch, request):
    close_db()
    path = tmp_path / "portfolio.db"
    monkeypatch.setattr("config.DB_PATH", path)
    with closing(sqlite3.connect(path)) as conn:
        version = getattr(request, "param", 26)
        schema = SCHEMA.replace("'FEE','SIMULATION_REFUND'", "'FEE'") if version == 25 else SCHEMA
        conn.executescript(schema)
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
        conn.execute("INSERT INTO watchlist (ticker,company_name) VALUES ('PSKY','Paramount')")
        conn.execute("INSERT INTO watchlist (ticker,company_name) VALUES ('OTHER','Other')")
        for user_id, shares in ((1, 2), (2, 3)):
            cash = to_e8(100 - shares * 10 - 1)
            conn.execute(
                "INSERT INTO users (id,username,user_type) VALUES (?,?,'llm_agent')", (user_id, f"ai{user_id}")
            )
            conn.execute("INSERT INTO accounts (user_id,cash_balance_e8) VALUES (?,?)", (user_id, cash))
            conn.execute(
                "INSERT INTO holdings (user_id,ticker,quantity_e8,average_cost_per_share_e8) VALUES (?,'PSKY',?,?)",
                (user_id, to_e8(shares), to_e8(10)),
            )
            conn.execute(
                """INSERT INTO transactions
                   (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                    cash_balance_before_e8,cash_balance_after_e8,executed_at)
                   VALUES (?,'PSKY','BUY',?,?,?, ?,?,'2026-10-13T14:00:00+00:00')""",
                (user_id, to_e8(shares), to_e8(10), to_e8(shares * 10), to_e8(100), cash + to_e8(1)),
            )
            conn.execute(
                """INSERT INTO transactions
                   (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                    cash_balance_before_e8,cash_balance_after_e8,executed_at)
                   VALUES (?,'PSKY','FEE',0,0,?, ?,?,'2026-10-13T14:00:01+00:00')""",
                (user_id, to_e8(1), cash + to_e8(1), cash),
            )
        conn.execute("INSERT INTO users (id,username,user_type) VALUES (3,'unaffected','human')")
        conn.execute("INSERT INTO accounts (user_id,cash_balance_e8) VALUES (3,10000000000)")
        conn.execute("INSERT INTO price_snapshots (ticker,price) VALUES ('PSKY',6.91)")
        conn.commit()
    yield path
    close_db()


def remove(path, **kwargs):
    return remove_simulation_instrument(
        path, " psky ", actor="operator", reason="User-approved faulty quote correction", **kwargs
    )


def rows(path, table):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()


def test_dry_run_is_read_only_and_refunds_remaining_cost_basis(database):
    before = database.read_bytes()
    report = remove(database)
    assert database.read_bytes() == before
    assert report["applied"] is False
    assert [(item["username"], item["refund_e8"]) for item in report["refunds"]] == [
        ("ai1", to_e8(20)),
        ("ai2", to_e8(30)),
    ]
    assert not list(database.parent.glob("portfolio-before-simulation-removal-*"))


@pytest.mark.parametrize("database", [25, 26], indirect=True)
def test_apply_preserves_sources_and_audits_each_non_trade_refund(database):
    before = {
        table: rows(database, table)
        for table in (
            "transactions",
            "price_snapshots",
            "leaderboard_snapshots",
            "execution_quote_audits",
            "decision_audits",
        )
    }
    original_holdings = rows(database, "holdings")
    unaffected = rows(database, "accounts")[-1]
    report = remove(database, apply=True)

    backup = Path(report["backup"])
    assert backup.exists()
    assert rows(backup, "holdings") == original_holdings
    assert json.loads(backup.with_suffix(".json").read_text())["applied"] is True
    assert rows(database, "holdings") == []
    for table, original in before.items():
        assert rows(database, table)[: len(original)] == original
    assert rows(database, "accounts")[-1] == unaffected
    with closing(sqlite3.connect(database)) as conn:
        conn.row_factory = sqlite3.Row
        refunds = conn.execute("SELECT * FROM transactions WHERE transaction_type='SIMULATION_REFUND'").fetchall()
        assert len(refunds) == 2
        for row in refunds:
            assert row["cash_balance_after_e8"] == to_e8(99)
            assert row["cash_balance_after_e8"] - row["cash_balance_before_e8"] == row["total_value_e8"]
            assert row["realized_pnl_e8"] is None
            assert row["execution_quote_audit_id"] is None
            assert "not a market sale" in row["llm_reasoning"]
        assert conn.execute("SELECT is_active FROM watchlist WHERE ticker='PSKY'").fetchone()[0] == 0
        assert conn.execute("SELECT is_active FROM watchlist WHERE ticker='OTHER'").fetchone()[0] == 1
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        audit = conn.execute("SELECT * FROM simulation_position_refunds ORDER BY user_id").fetchall()
        assert len(audit) == 2
        assert json.loads(audit[0]["original_holding_json"])["quantity_e8"] == to_e8(2)


def test_unclosed_purchase_refunds_original_debit_including_quantity_rounding(database):
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(
            """UPDATE transactions SET total_value_e8=total_value_e8+3,cash_balance_after_e8=cash_balance_after_e8-3
               WHERE user_id=1 AND transaction_type='BUY'"""
        )
        conn.execute(
            """UPDATE transactions SET cash_balance_before_e8=cash_balance_before_e8-3,
               cash_balance_after_e8=cash_balance_after_e8-3 WHERE user_id=1 AND transaction_type='FEE'"""
        )
        conn.execute("UPDATE accounts SET cash_balance_e8=cash_balance_e8-3 WHERE user_id=1")
        conn.commit()
    report = remove(database, apply=True)
    assert report["refunds"][0]["refund_e8"] == to_e8(20) + 3
    assert report["refunds"][0]["cash_after_e8"] == to_e8(99)


def test_backup_includes_committed_wal_data(database):
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO price_snapshots (ticker,price) VALUES ('OTHER',123.45)")
        conn.commit()
        assert database.with_name("portfolio.db-wal").stat().st_size > 0
        report = remove(database, apply=True)
        assert rows(Path(report["backup"]), "price_snapshots") == rows(database, "price_snapshots")


def test_second_apply_is_a_noop_without_another_backup(database):
    remove(database, apply=True)
    before = database.read_bytes()
    report = remove(database, apply=True)
    assert report["status"] == "already_removed"
    assert report["applied"] is False
    assert database.read_bytes() == before
    assert len(list(database.parent.glob("portfolio-before-simulation-removal-*.db"))) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE accounts SET cash_balance_e8=cash_balance_e8+1 WHERE user_id=2",
        "UPDATE holdings SET quantity_e8=quantity_e8+1 WHERE user_id=2",
        "UPDATE holdings SET average_cost_per_share_e8=0 WHERE user_id=2",
        "INSERT INTO decision_batches (triggered_at,status) VALUES ('2026-11-09T14:00:00+00:00','running')",
        "INSERT INTO funnel_cycles (status) VALUES ('running')",
        "INSERT INTO corporate_actions (ticker,action_type,ratio,effective_date,applied_to_holdings) VALUES ('PSKY','split',2,'2026-10-14',1)",
    ],
)
def test_inconsistent_or_busy_state_refuses_without_mutations(database, statement):
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(statement)
        conn.commit()
    before = database.read_bytes()
    with pytest.raises(ValueError):
        remove(database, apply=True)
    assert database.read_bytes() == before
    assert not list(database.parent.glob("portfolio-before-simulation-removal-*"))


def test_failure_on_second_refund_rolls_back_first_refund_and_retirement(database):
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("""
            CREATE TRIGGER reject_second_refund BEFORE INSERT ON transactions
            WHEN NEW.transaction_type='SIMULATION_REFUND' AND NEW.user_id=2
            BEGIN SELECT RAISE(ABORT,'test failure'); END;
        """)
    before = {table: rows(database, table) for table in ("transactions", "accounts", "holdings", "watchlist")}
    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        remove(database, apply=True)
    assert {table: rows(database, table) for table in before} == before
    assert rows(database, "simulation_instrument_removals") == []
    assert rows(database, "simulation_position_refunds") == []


def test_partial_preexisting_sale_only_refunds_remaining_shares(database):
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("UPDATE holdings SET quantity_e8=100000000 WHERE user_id=1")
        conn.execute("UPDATE accounts SET cash_balance_e8=cash_balance_e8+1200000000 WHERE user_id=1")
        conn.execute(
            """INSERT INTO transactions (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
               cash_balance_before_e8,cash_balance_after_e8,executed_at)
               VALUES (1,'PSKY','SELL',100000000,1200000000,1200000000,7900000000,9100000000,'2026-10-14T14:00:00+00:00')"""
        )
        conn.commit()
    report = remove(database, apply=True)
    assert report["refunds"][0]["refund_e8"] == to_e8(10)
    assert report["refunds"][0]["cash_after_e8"] == to_e8(101)
    assert LeaderboardStore().portfolio(1).realized_pnl == 2


def test_retired_instrument_cannot_be_bought_even_if_reactivated(database):
    remove(database, apply=True)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("UPDATE watchlist SET is_active=1 WHERE ticker='PSKY'")
        conn.commit()
    before = rows(database, "transactions")
    with pytest.raises(ExecutionError, match="removed from the simulation"):
        execute_buy(3, "PSKY", 10, 0.1, {"PSKY": 10}, enforce_investment_guardrails=False)
    assert rows(database, "transactions") == before
    assert rows(database, "holdings") == []


def test_historical_replay_restores_refunded_quantity_and_pre_correction_cash(database):
    remove(database, apply=True)
    with closing(sqlite3.connect(database)) as conn:
        conn.row_factory = sqlite3.Row
        cash, quantities = _state_at(conn, 1, datetime.fromisoformat("2026-10-14T20:00:00+00:00"))
    assert cash == to_e8(79)
    assert quantities == {"PSKY": to_e8(2)}


def test_dividends_after_removal_do_not_resurrect_entitlements(database):
    report = remove(database, apply=True)
    cutoff = (datetime.fromisoformat(report["removed_at"]) + timedelta(days=1)).isoformat()
    result = CorporateActionStore().apply_dividend("PSKY", Decimal(1), "2026-11-10", cutoff, cutoff)
    assert result.holder_count == 0
    assert result.total_paid == 0


def test_refund_is_not_counted_as_a_market_trade_or_realized_gain(database):
    remove(database, apply=True)
    from models.transaction import Transaction

    stats = _trading_section(Transaction.recent_for_user(1), [])
    assert stats["total_trades"] == 1
    assert stats["sells"] == 0
    assert stats["sold_value"] == 0
    assert LeaderboardStore().portfolio(1).realized_pnl == 0


def test_legacy_migration_preserves_rows_incoming_references_and_high_water_id(database):
    from adapters.sqlite.migrations.m026_simulation_refunds import upgrade

    legacy = database.with_name("legacy.db")
    with closing(sqlite3.connect(legacy)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA.replace("'FEE','SIMULATION_REFUND'", "'FEE'"))
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO schema_version (version) VALUES (25)")
        conn.execute("INSERT INTO users (id,username,user_type) VALUES (1,'legacy','human')")
        conn.execute(
            "INSERT INTO transactions (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8) VALUES (1,1,'PSKY','BUY',1,1,1)"
        )
        conn.execute(
            "INSERT INTO execution_quote_audits (id,transaction_id,ticker,captured_at,source,market_state) VALUES (1,1,'PSKY','2026-10-13','test','last_close')"
        )
        conn.execute("UPDATE transactions SET execution_quote_audit_id=1 WHERE id=1")
        conn.execute(
            "INSERT INTO execution_integrity_issues (transaction_id,reason,evidence_json) VALUES (1,'test','{}')"
        )
        conn.execute(
            """INSERT INTO orders (client_order_id,user_id,request_hash,status,transaction_id,result_json,completed_at)
               VALUES ('order',1,'hash','completed',1,'{}','2026-10-13')"""
        )
        conn.execute(
            "INSERT INTO transactions (id,user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8) VALUES (9999,1,'OTHER','BUY',1,1,1)"
        )
        conn.execute("DELETE FROM transactions WHERE id=9999")
        conn.commit()
        original = dict(conn.execute("SELECT * FROM transactions WHERE id=1").fetchone())

        upgrade(conn)
        upgrade(conn)

        assert dict(conn.execute("SELECT * FROM transactions WHERE id=1").fetchone()) == original
        assert conn.execute("SELECT transaction_id FROM execution_quote_audits").fetchone()[0] == 1
        assert conn.execute("SELECT transaction_id FROM execution_integrity_issues").fetchone()[0] == 1
        assert conn.execute("SELECT transaction_id FROM orders").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        row = conn.execute(
            "INSERT INTO transactions (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8) VALUES (1,'PSKY','SIMULATION_REFUND',1,1,1)"
        )
        assert row.lastrowid > 9999
