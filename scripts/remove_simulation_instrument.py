"""Retire an instrument and refund remaining recorded cost basis, never as a market sale.

Dry-run by default. Stop the application before applying. Original trades, fees,
quotes, and valuations stay immutable; each refund has its own ledger/audit row.
"""

from __future__ import annotations

import argparse
import getpass
import json
import socket
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.sqlite.migrations.m026_simulation_refunds import VERSION, upgrade  # noqa: E402
from db.money import from_e8, to_e8  # noqa: E402
from settings import load_settings  # noqa: E402


def _exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _plan(conn: sqlite3.Connection, ticker: str) -> dict:
    for table in ("decision_batches", "funnel_cycles"):
        if conn.execute(f"SELECT 1 FROM {table} WHERE status='running' LIMIT 1").fetchone():
            raise ValueError(f"{table} has running work; stop runtime components before applying")
    if (
        _exists(conn, "simulation_instrument_removals")
        and conn.execute("SELECT 1 FROM simulation_instrument_removals WHERE ticker=?", (ticker,)).fetchone()
    ):
        if conn.execute("SELECT 1 FROM holdings WHERE ticker=?", (ticker,)).fetchone():
            raise ValueError("A removed instrument has reappeared in holdings; manual review required")
        return {"ticker": ticker, "status": "already_removed", "refunds": []}
    instrument = conn.execute("SELECT * FROM watchlist WHERE ticker=?", (ticker,)).fetchone()
    if instrument is None:
        raise ValueError(f"Unknown instrument: {ticker}")
    if conn.execute(
        "SELECT 1 FROM corporate_actions WHERE ticker=? AND action_type!='dividend' AND applied_to_holdings=1",
        (ticker,),
    ).fetchone():
        raise ValueError("Non-dividend corporate actions require manual quantity reconciliation")
    holdings = [dict(row) for row in conn.execute("SELECT * FROM holdings WHERE ticker=? ORDER BY user_id", (ticker,))]
    refunds = []
    for holding in holdings:
        if holding["quantity_e8"] == 0:
            continue
        if holding["average_cost_per_share_e8"] <= 0:
            raise ValueError("A positive recorded cost basis is required")
        user_id = holding["user_id"]
        account = conn.execute(
            "SELECT a.*,u.username FROM accounts a JOIN users u ON u.id=a.user_id WHERE a.user_id=?", (user_id,)
        ).fetchone()
        latest = conn.execute(
            """SELECT cash_balance_after_e8 FROM transactions WHERE user_id=?
               ORDER BY julianday(executed_at) DESC,id DESC LIMIT 1""",
            (user_id,),
        ).fetchone()
        if account is None or latest is None or latest["cash_balance_after_e8"] != account["cash_balance_e8"]:
            raise ValueError(f"Account {user_id} does not reconcile to its latest ledger checkpoint")
        ledger = conn.execute(
            """SELECT COALESCE(SUM(CASE transaction_type WHEN 'BUY' THEN quantity_e8
                   WHEN 'SELL' THEN -quantity_e8 WHEN 'SIMULATION_REFUND' THEN -quantity_e8 ELSE 0 END),0) AS quantity,
                   COALESCE(SUM(total_value_e8) FILTER (WHERE transaction_type='BUY'),0) AS bought,
                   COUNT(*) FILTER (WHERE transaction_type IN ('SELL','SIMULATION_REFUND')) AS disposals
               FROM transactions WHERE user_id=? AND ticker=?""",
            (user_id, ticker),
        ).fetchone()
        if ledger["quantity"] != holding["quantity_e8"]:
            raise ValueError(f"Holding {user_id}/{ticker} does not reconcile to its quantity ledger")
        amount = (
            ledger["bought"]
            if not ledger["disposals"]
            else to_e8(from_e8(holding["quantity_e8"]) * from_e8(holding["average_cost_per_share_e8"]))
        )
        if amount <= 0:
            raise ValueError("Refund rounds to zero")
        refunds.append(
            {
                "user_id": user_id,
                "username": account["username"],
                "holding": holding,
                "refund_e8": amount,
                "cash_before_e8": account["cash_balance_e8"],
                "cash_after_e8": account["cash_balance_e8"] + amount,
            }
        )
    return {
        "ticker": ticker,
        "status": "ready",
        "original_instrument": dict(instrument),
        "original_holdings": holdings,
        "refunds": refunds,
    }


def remove_simulation_instrument(db_path: Path, ticker: str, *, actor: str, reason: str, apply: bool = False) -> dict:
    ticker, actor, reason = ticker.strip().upper(), actor.strip(), reason.strip()
    if not ticker or not actor or not reason:
        raise ValueError("Ticker, actor, and reason are required")
    uri = db_path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN")
        report = _plan(conn, ticker)
        conn.rollback()
        if not apply or report["status"] == "already_removed":
            return {**report, "applied": False, "backup": None}
        backup = db_path.with_name(
            f"portfolio-before-simulation-removal-{ticker}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}.db"
        )
        with closing(sqlite3.connect(backup)) as target:
            conn.backup(target)
        backup.with_suffix(".json").write_text(json.dumps({**report, "actor": actor, "reason": reason}, indent=2))
        version = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        if version is None or version[0] not in (VERSION - 1, VERSION):
            raise ValueError(f"Expected schema version {VERSION - 1} or {VERSION}")
        upgrade(conn)
        conn.execute("UPDATE schema_version SET version=?", (VERSION,))
        conn.commit()
        try:
            conn.execute("BEGIN IMMEDIATE")
            report = _plan(conn, ticker)
            if report["status"] != "ready":
                raise ValueError("Instrument changed while preparing removal")
            at = datetime.now(UTC).isoformat()
            conn.execute(
                """INSERT INTO simulation_instrument_removals
                   (ticker,actor,reason,original_instrument_json,removed_at) VALUES (?,?,?,?,?)""",
                (ticker, actor, reason, json.dumps(report["original_instrument"], sort_keys=True), at),
            )
            for refund in report["refunds"]:
                holding = refund["holding"]
                entry = conn.execute(
                    """INSERT INTO transactions
                       (user_id,ticker,transaction_type,quantity_e8,price_per_share_e8,total_value_e8,
                        cash_balance_before_e8,cash_balance_after_e8,llm_reasoning,executed_at)
                       VALUES (?,?,'SIMULATION_REFUND',?,?,?,?,?,?,?)""",
                    (
                        refund["user_id"],
                        ticker,
                        holding["quantity_e8"],
                        holding["average_cost_per_share_e8"],
                        refund["refund_e8"],
                        refund["cash_before_e8"],
                        refund["cash_after_e8"],
                        f"SIMULATION CORRECTION: remaining recorded cost-basis refund; not a market sale. "
                        f"No new fee; original trades and fees retained. Operator: {actor}. Reason: {reason}",
                        at,
                    ),
                )
                refund["transaction_id"] = entry.lastrowid
                conn.execute(
                    """INSERT INTO simulation_position_refunds
                       (transaction_id,user_id,ticker,original_holding_json) VALUES (?,?,?,?)""",
                    (entry.lastrowid, refund["user_id"], ticker, json.dumps(holding, sort_keys=True)),
                )
                conn.execute(
                    "UPDATE accounts SET cash_balance_e8=?,updated_at=? WHERE user_id=?",
                    (refund["cash_after_e8"], at, refund["user_id"]),
                )
            conn.execute("DELETE FROM holdings WHERE ticker=?", (ticker,))
            conn.execute("UPDATE watchlist SET is_active=0 WHERE ticker=?", (ticker,))
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Removal would break foreign-key references")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        report.update(applied=True, backup=str(backup), actor=actor, reason=reason, removed_at=at)
        backup.with_suffix(".json").write_text(json.dumps(report, indent=2))
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticker")
    parser.add_argument("--actor", default=getpass.getuser())
    parser.add_argument("--reason", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    try:
        if args.apply:
            try:
                connection = socket.create_connection(("127.0.0.1", settings.server_port), timeout=1)
            except OSError:
                pass
            else:
                connection.close()
                raise ValueError("The application server is still listening; stop it with scripts/app.sh stop first")
        report = remove_simulation_instrument(
            settings.db_path, args.ticker, actor=args.actor, reason=args.reason, apply=args.apply
        )
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Refusing simulation correction: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
