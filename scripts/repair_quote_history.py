"""Quarantine valuations exposed to a reviewed bad quote; rebuild verified session closes.

Dry-run by default. Applying backs up SQLite, archives original snapshots, flags
unverified fills, and reconstructs complete closing valuations from the unchanged
ledger. Missing bars are never replaced with guesses. Fill prices, cash, holdings,
and original execution audits are never rewritten.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.market_data.market_calendar import NEW_YORK, NYSE_CALENDAR  # noqa: E402
from db.money import dec, from_e8, to_e8  # noqa: E402
from settings import load_settings  # noqa: E402


def _utc(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _state_at(conn: sqlite3.Connection, user_id: int, at: datetime) -> tuple[int, dict[str, int]]:
    account = conn.execute("SELECT cash_balance_e8 FROM accounts WHERE user_id=?", (user_id,)).fetchone()
    if account is None:
        raise ValueError("missing account")
    cash = account["cash_balance_e8"]
    quantities = {
        row["ticker"]: row["quantity_e8"]
        for row in conn.execute("SELECT ticker, quantity_e8 FROM holdings WHERE user_id=?", (user_id,))
    }
    trades = conn.execute(
        """SELECT * FROM transactions WHERE user_id=? AND julianday(executed_at)>julianday(?)
           ORDER BY julianday(executed_at) DESC, id DESC""",
        (user_id, at.isoformat()),
    ).fetchall()
    tickers = set(quantities) | {trade["ticker"] for trade in trades}
    actions = conn.execute(
        """SELECT ticker FROM corporate_actions WHERE applied_to_holdings=1
           AND action_type!='dividend' AND effective_date>=?""",
        (at.astimezone(NEW_YORK).date().isoformat(),),
    ).fetchall()
    if any(row["ticker"] in tickers for row in actions):
        raise ValueError("non-dividend corporate action prevents safe reconstruction")
    if conn.execute(
        "SELECT 1 FROM ledger_repairs WHERE user_id=? AND julianday(repaired_at)>julianday(?) LIMIT 1",
        (user_id, at.isoformat()),
    ).fetchone():
        raise ValueError("cash repair prevents safe reconstruction")
    for trade in trades:
        if trade["cash_balance_after_e8"] != cash:
            raise ValueError(f"cash ledger discontinuity at transaction {trade['id']}")
        delta = (
            trade["total_value_e8"]
            if trade["transaction_type"] in ("SELL", "DIVIDEND", "SIMULATION_REFUND")
            else -trade["total_value_e8"]
        )
        cash -= delta
        if trade["cash_balance_before_e8"] != cash:
            raise ValueError(f"invalid cash checkpoint at transaction {trade['id']}")
        ticker = trade["ticker"]
        if trade["transaction_type"] == "BUY":
            quantities[ticker] = quantities.get(ticker, 0) - trade["quantity_e8"]
        elif trade["transaction_type"] in ("SELL", "SIMULATION_REFUND"):
            quantities[ticker] = quantities.get(ticker, 0) + trade["quantity_e8"]
        if quantities.get(ticker, 0) < 0:
            raise ValueError(f"negative reconstructed quantity for {ticker}")
    return cash, {ticker: qty for ticker, qty in quantities.items() if qty > 0}


def _closing_value(conn: sqlite3.Connection, user_id: int, at: datetime, starting_balance: Decimal) -> dict:
    cash, quantities = _state_at(conn, user_id, at)
    holdings = Decimal()
    missing = []
    for ticker, quantity in quantities.items():
        row = conn.execute(
            "SELECT close FROM ohlcv_cache WHERE ticker=? AND date=?",
            (ticker, at.astimezone(NEW_YORK).date().isoformat()),
        ).fetchone()
        close = dec(row["close"]) if row is not None and row["close"] is not None else Decimal(0)
        if not close.is_finite() or close <= 0:
            missing.append(ticker)
        else:
            holdings += from_e8(quantity) * close
    if missing:
        raise ValueError(f"unverified closing prices: {', '.join(sorted(missing))}")
    total = from_e8(cash) + holdings
    pnl = total - starting_balance
    return {
        "user_id": user_id,
        "total_portfolio_value_e8": to_e8(total),
        "cash_balance_e8": cash,
        "holdings_value_e8": to_e8(holdings),
        "pnl_total_e8": to_e8(pnl),
        "pnl_percent": round(float(pnl / starting_balance * 100), 2) if starting_balance > 0 else 0.0,
        "snapshot_at": at.isoformat(),
    }


def repair_quote_history(
    db_path: Path,
    username: str,
    ticker: str,
    disputed_price: Decimal,
    evidence: str,
    starting_balance: Decimal,
    *,
    apply: bool = False,
) -> dict:
    if not evidence.strip() or not disputed_price.is_finite() or disputed_price <= 0:
        raise ValueError("reviewed evidence and a finite positive disputed price are required")
    with sqlite3.connect(
        db_path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True, timeout=30
    ) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        backup = None
        if apply:
            backup = db_path.with_name(
                f"portfolio-before-quote-repair-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}.db"
            )
            with sqlite3.connect(backup) as target:
                conn.backup(target)
        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if conn.execute("SELECT 1 FROM decision_batches WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("a decision batch is running")
        user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if user is None:
            raise ValueError(f"unknown account: {username}")
        user_id = user["id"]
        trades = conn.execute(
            """SELECT t.* FROM transactions t LEFT JOIN execution_quote_audits q ON q.id=t.execution_quote_audit_id
               WHERE t.user_id=? AND t.ticker=? AND t.price_per_share_e8=?
                 AND t.transaction_type IN ('BUY','SELL') AND q.quoted_at IS NULL
               ORDER BY julianday(t.executed_at), t.id""",
            (user_id, ticker, to_e8(disputed_price)),
        ).fetchall()
        flagged = {row[0] for row in conn.execute("SELECT transaction_id FROM execution_integrity_issues")}
        report = {
            "username": username,
            "ticker": ticker,
            "flagged_trades": [],
            "quarantined_snapshots": [],
            "closing_values": [],
            "skipped": [],
        }
        if not trades or all(trade["id"] in flagged for trade in trades):
            report["status"] = "already reviewed" if trades else "no matching unverified fills"
            return report
        first = _utc(trades[0]["executed_at"])
        _state_at(conn, user_id, first - timedelta(microseconds=1))
        now = datetime.now(UTC)
        reason = f"{ticker}: unverified historical execution price; portfolio return is provisional."
        report["flagged_trades"] = [trade["id"] for trade in trades]
        snapshots = conn.execute(
            "SELECT * FROM leaderboard_snapshots WHERE user_id=? AND julianday(snapshot_at)>=julianday(?)",
            (user_id, first.isoformat()),
        ).fetchall()
        affected = []
        for snapshot in snapshots:
            _, quantities = _state_at(conn, user_id, _utc(snapshot["snapshot_at"]))
            if ticker in quantities:
                affected.append(snapshot)
        report["quarantined_snapshots"] = [row["id"] for row in affected]
        for session in NYSE_CALENDAR.sessions_in_range(
            first.astimezone(NEW_YORK).date(), now.astimezone(NEW_YORK).date()
        ):
            close_at = NYSE_CALENDAR.session_close(session).to_pydatetime()
            if close_at <= first or close_at >= now:
                continue
            _, quantities = _state_at(conn, user_id, close_at)
            if ticker not in quantities:
                continue
            try:
                report["closing_values"].append(_closing_value(conn, user_id, close_at, starting_balance))
            except ValueError as error:
                report["skipped"].append({"session": session.date().isoformat(), "reason": str(error)})
        if apply:
            for trade in trades:
                conn.execute(
                    "INSERT OR IGNORE INTO execution_integrity_issues (transaction_id, reason, evidence_json) VALUES (?,?,?)",
                    (
                        trade["id"],
                        reason,
                        json.dumps({"evidence": evidence, "original_trade": dict(trade)}, sort_keys=True),
                    ),
                )
            for snapshot in affected:
                conn.execute(
                    "INSERT INTO valuation_quarantine (source_snapshot_id,user_id,original_json,reason) VALUES (?,?,?,?)",
                    (
                        snapshot["id"],
                        user_id,
                        json.dumps(dict(snapshot), sort_keys=True),
                        f"{ticker}: inconsistent undated quotes; replaced only by verified session-close valuations.",
                    ),
                )
                conn.execute("DELETE FROM leaderboard_snapshots WHERE id=?", (snapshot["id"],))
            for value in report["closing_values"]:
                conn.execute(
                    """INSERT INTO leaderboard_snapshots
                       (user_id,total_portfolio_value_e8,cash_balance_e8,holdings_value_e8,pnl_total_e8,pnl_percent,snapshot_at)
                       VALUES (:user_id,:total_portfolio_value_e8,:cash_balance_e8,:holdings_value_e8,:pnl_total_e8,:pnl_percent,:snapshot_at)""",
                    value,
                )
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("foreign key verification failed")
            conn.commit()
            report["backup"] = str(backup)
            backup.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
        report["status"] = "applied" if apply else "dry run"
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("ticker")
    parser.add_argument("price", type=Decimal)
    parser.add_argument("--evidence", required=True, help="Reviewed source evidence identifying the invalid quote path")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    try:
        report = repair_quote_history(
            settings.db_path,
            args.username,
            args.ticker.upper(),
            args.price,
            args.evidence,
            dec(settings.starting_balance),
            apply=args.apply,
        )
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Refusing repair: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
