"""Restore recent missing morning valuations from captured quotes and the cash ledger.

Dry-run by default. Only pre-market completed cycles are supported, and every
held ticker needs a cached bar for the latest completed session. Display
fallbacks, current quotes, and current cash/holdings without ledger replay are
never used as historical valuations. Applying creates a SQLite backup first.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.market_data.market_calendar import NEW_YORK, NYSE_CALENDAR, latest_completed_session  # noqa: E402
from db.money import dec, from_e8, to_e8  # noqa: E402
from settings import load_settings  # noqa: E402


@dataclass(frozen=True)
class BackfillResult:
    user_id: int
    username: str
    day: date
    status: str
    detail: str
    snapshot_at: str | None = None
    total_value_e8: int | None = None
    cash_balance_e8: int | None = None
    holdings_value_e8: int | None = None
    pnl_total_e8: int | None = None
    pnl_percent: float | None = None


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _valuation(conn: sqlite3.Connection, user, day: date, cycle, starting_balance: Decimal) -> BackfillResult:
    at = _utc(cycle["completed_at"])
    baseline = conn.execute(
        """SELECT cash_balance_e8, snapshot_at FROM leaderboard_snapshots
           WHERE user_id=? AND julianday(snapshot_at)<julianday(?)
           ORDER BY julianday(snapshot_at) DESC, id DESC LIMIT 1""",
        (user["id"], at.isoformat()),
    ).fetchone()
    if baseline is None or at - _utc(baseline["snapshot_at"]) > timedelta(days=7):
        raise ValueError("no trusted portfolio snapshot within the preceding seven days")
    if user["cash_balance_e8"] is None:
        raise ValueError("missing cash account")
    repair = conn.execute(
        "SELECT 1 FROM ledger_repairs WHERE user_id=? AND julianday(repaired_at)>julianday(?) LIMIT 1",
        (user["id"], baseline["snapshot_at"]),
    ).fetchone()
    if repair:
        raise ValueError("cash was repaired after the baseline")

    cash = baseline["cash_balance_e8"]
    cash_at = cash
    transactions = conn.execute(
        """SELECT * FROM transactions WHERE user_id=? AND julianday(executed_at)>julianday(?)
           ORDER BY julianday(executed_at), id""",
        (user["id"], baseline["snapshot_at"]),
    ).fetchall()
    for trade in transactions:
        if trade["cash_balance_before_e8"] != cash:
            raise ValueError(f"cash ledger discontinuity at transaction {trade['id']}")
        kind = trade["transaction_type"]
        delta = (
            trade["total_value_e8"] if kind in ("SELL", "DIVIDEND", "SIMULATION_REFUND") else -trade["total_value_e8"]
        )
        cash += delta
        if trade["cash_balance_after_e8"] != cash:
            raise ValueError(f"invalid cash checkpoint at transaction {trade['id']}")
        if _utc(trade["executed_at"]) <= at:
            cash_at = cash
    if cash != user["cash_balance_e8"]:
        raise ValueError("current account does not reconcile to the baseline and ledger")

    quantities = {
        row["ticker"]: row["quantity_e8"]
        for row in conn.execute("SELECT ticker, quantity_e8 FROM holdings WHERE user_id=?", (user["id"],))
    }
    relevant_tickers = set(quantities) | {trade["ticker"] for trade in transactions}
    actions = conn.execute(
        """SELECT ticker FROM corporate_actions WHERE applied_to_holdings=1
           AND action_type!='dividend' AND effective_date>=?""",
        (_utc(baseline["snapshot_at"]).date().isoformat(),),
    ).fetchall()
    if any(action["ticker"] in relevant_tickers for action in actions):
        raise ValueError("non-dividend corporate action prevents safe quantity reconstruction")
    for trade in reversed(transactions):
        if _utc(trade["executed_at"]) <= at:
            continue
        ticker = trade["ticker"]
        if trade["transaction_type"] == "BUY":
            quantities[ticker] = quantities.get(ticker, 0) - trade["quantity_e8"]
        elif trade["transaction_type"] in ("SELL", "SIMULATION_REFUND"):
            quantities[ticker] = quantities.get(ticker, 0) + trade["quantity_e8"]
        if quantities.get(ticker, 0) < 0:
            raise ValueError(f"negative reconstructed quantity for {ticker}")

    session = latest_completed_session(at)
    if session is None:
        raise ValueError("cannot identify the latest completed session")
    prices = {}
    missing = []
    for ticker, quantity in quantities.items():
        if quantity <= 0:
            continue
        quote = conn.execute(
            """SELECT p.price, c.close FROM price_snapshots p
               JOIN ohlcv_cache c ON c.ticker=p.ticker AND c.date=?
               WHERE p.funnel_cycle_id=? AND p.ticker=?
                 AND julianday(p.snapshot_at) BETWEEN julianday(?) AND julianday(?)
               ORDER BY julianday(p.snapshot_at) DESC, p.id DESC LIMIT 1""",
            (session.isoformat(), cycle["id"], ticker, cycle["started_at"], at.isoformat()),
        ).fetchone()
        if quote is None or quote["price"] is None or quote["close"] is None:
            missing.append(ticker)
            continue
        price, close = dec(quote["price"]), dec(quote["close"])
        if not price.is_finite() or price <= 0 or not close.is_finite() or close <= 0:
            missing.append(ticker)
        else:
            prices[ticker] = price
    if missing:
        raise ValueError(f"unverified quotes for session {session}: {', '.join(sorted(missing))}")

    holdings = sum((from_e8(quantities[ticker]) * price for ticker, price in prices.items()), Decimal())
    total = from_e8(cash_at) + holdings
    pnl = total - starting_balance
    return BackfillResult(
        user_id=user["id"],
        username=user["username"],
        day=day,
        status="ready",
        detail=f"cycle {cycle['id']}; latest completed session {session}; ledger reconciled",
        snapshot_at=at.isoformat(),
        total_value_e8=to_e8(total),
        cash_balance_e8=cash_at,
        holdings_value_e8=to_e8(holdings),
        pnl_total_e8=to_e8(pnl),
        pnl_percent=round(float(pnl / starting_balance * 100), 2) if starting_balance > 0 else 0.0,
    )


def backfill_history(
    db_path: Path, days: list[date], starting_balance: Decimal, *, apply: bool = False
) -> list[BackfillResult]:
    if any(day >= datetime.now(UTC).date() for day in days):
        raise ValueError("backfill dates must be in the past")
    uri = db_path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if apply:
            backup = db_path.with_name(f"portfolio-before-leaderboard-backfill-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db")
            with sqlite3.connect(backup) as target:
                conn.backup(target)
            print(f"Backup: {backup}")
        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if conn.execute("SELECT 1 FROM decision_batches WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("a decision batch is running; retry after it finishes")
        users = conn.execute(
            """SELECT u.id, u.username, a.cash_balance_e8 FROM users u
               LEFT JOIN accounts a ON a.user_id=u.id ORDER BY u.id"""
        ).fetchall()
        results = []
        for day in sorted(set(days)):
            cycle = conn.execute(
                """SELECT * FROM funnel_cycles WHERE substr(completed_at,1,10)=?
                   AND status='completed' AND market_is_open=0
                   ORDER BY julianday(completed_at), id LIMIT 1""",
                (day.isoformat(),),
            ).fetchone()
            if cycle is None:
                raise ValueError(f"no completed pre-market cycle on {day}")
            at = _utc(cycle["completed_at"])
            if at.astimezone(NEW_YORK).date() != day or not NYSE_CALENDAR.is_session(day.isoformat()):
                raise ValueError(f"{day} is not a New York trading day at the selected capture time")
            if at >= NYSE_CALENDAR.session_open(day.isoformat()).to_pydatetime():
                raise ValueError(f"cycle {cycle['id']} is not pre-market")
            for user in users:
                exists = conn.execute(
                    "SELECT 1 FROM leaderboard_snapshots WHERE user_id=? AND substr(snapshot_at,1,10)=? LIMIT 1",
                    (user["id"], day.isoformat()),
                ).fetchone()
                if exists:
                    result = BackfillResult(user["id"], user["username"], day, "exists", "daily point already saved")
                else:
                    try:
                        result = _valuation(conn, user, day, cycle, starting_balance)
                    except ValueError as error:
                        result = BackfillResult(user["id"], user["username"], day, "skipped", str(error))
                    if apply and result.status == "ready":
                        conn.execute(
                            """INSERT INTO leaderboard_snapshots
                               (user_id,total_portfolio_value_e8,cash_balance_e8,holdings_value_e8,
                                pnl_total_e8,pnl_percent,snapshot_at) VALUES (?,?,?,?,?,?,?)""",
                            (
                                result.user_id,
                                result.total_value_e8,
                                result.cash_balance_e8,
                                result.holdings_value_e8,
                                result.pnl_total_e8,
                                result.pnl_percent,
                                result.snapshot_at,
                            ),
                        )
                results.append(result)
        if apply:
            conn.commit()
            report = backup.with_suffix(".json")
            report.write_text(
                json.dumps(
                    {"backup": str(backup), "results": [asdict(result) for result in results]}, default=str, indent=2
                )
                + "\n"
            )
            print(f"Repair report: {report}")
        return results
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("days", nargs="+", type=date.fromisoformat, help="Missing UTC dates (YYYY-MM-DD)")
    parser.add_argument("--apply", action="store_true", help="Back up the database and save verified points")
    args = parser.parse_args()
    settings = load_settings()
    try:
        results = backfill_history(settings.db_path, args.days, dec(settings.starting_balance), apply=args.apply)
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Refusing backfill: {error}\n")
    for result in results:
        value = f"; ${from_e8(result.total_value_e8):,.2f}" if result.total_value_e8 is not None else ""
        status = "saved" if args.apply and result.status == "ready" else result.status
        print(f"{result.day} {result.username}: {status}{value}; {result.detail}")
    print("Applied." if args.apply else "Dry run only; use --apply to save verified points.")


if __name__ == "__main__":
    main()
