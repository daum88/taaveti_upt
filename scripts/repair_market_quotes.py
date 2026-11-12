"""Repair legacy market-price observations without changing any executed trade.

Dry-run by default. Verified daily bars replace closed-market observations at the
original capture time. Intraday prices outside the verified session range are
quarantined, not replaced with guessed minute prices. Every changed observation
is archived, and applying backs up SQLite first. Missing source data stays missing.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.market_data.market_calendar import (  # noqa: E402
    NEW_YORK,
    NYSE_CALENDAR,
    is_market_open,
    latest_completed_session,
)
from db.money import dec  # noqa: E402
from settings import load_settings  # noqa: E402


def _utc(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _bar(conn: sqlite3.Connection, ticker: str, session) -> dict | None:
    if session is None:
        return None
    row = conn.execute("SELECT * FROM ohlcv_cache WHERE ticker=? AND date=?", (ticker, str(session))).fetchone()
    if row is None:
        return None
    for field in ("open", "high", "low", "close"):
        if row[field] is None or not dec(row[field]).is_finite() or dec(row[field]) <= 0:
            return None
    if (
        not dec(row["low"])
        <= min(dec(row["open"]), dec(row["close"]))
        <= max(dec(row["open"]), dec(row["close"]))
        <= dec(row["high"])
    ):
        return None
    return dict(row)


def _operation(conn: sqlite3.Connection, row: dict) -> dict:
    at = _utc(row["snapshot_at"])
    if row["quoted_at"] is not None:
        return {"status": "unchanged", "id": row["id"], "reason": "provider timestamp already retained"}
    opened = is_market_open(at)
    session = at.astimezone(NEW_YORK).date() if opened else latest_completed_session(at)
    bar = _bar(conn, row["ticker"], session)
    if bar is None:
        return {"status": "unverifiable", "id": row["id"], "reason": f"no complete verified bar for {session}"}
    price = dec(row["price"])
    if opened:
        if not price.is_finite() or not dec(bar["low"]) <= price <= dec(bar["high"]):
            return {
                "status": "quarantine",
                "id": row["id"],
                "replacement": None,
                "reason": f"intraday price {price} is outside verified {session} range [{bar['low']}, {bar['high']}]",
            }
        return {
            "status": "unchanged",
            "id": row["id"],
            "reason": "intraday range is plausible; exact provider timestamp unavailable",
        }
    close_at = NYSE_CALENDAR.session_close(str(session)).to_pydatetime()
    previous_session = latest_completed_session(close_at - timedelta(microseconds=1))
    previous = _bar(conn, row["ticker"], previous_session)
    if previous is None or bar["volume"] is None or not dec(bar["volume"]).is_finite() or bar["volume"] < 0:
        return {
            "status": "unverifiable",
            "id": row["id"],
            "reason": "previous session price or daily volume unavailable",
        }
    close, prev = dec(bar["close"]), dec(previous["close"])
    replacement = {
        **row,
        "price": float(close),
        "previous_close": float(prev),
        "change_percent": round(float((close - prev) / prev * 100), 4),
        "volume": bar["volume"],
        "quoted_at": close_at.isoformat(),
    }
    return {
        "status": "restore_close",
        "id": row["id"],
        "replacement": replacement,
        "reason": f"reconstructed from complete {session} daily bar; original capture time retained",
    }


def repair_market_quotes(db_path: Path, ticker: str, *, apply: bool = False) -> dict:
    ticker = ticker.strip().upper()
    if not ticker:
        raise ValueError("a ticker is required")
    uri = db_path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        backup = None
        if apply:
            backup = db_path.with_name(
                f"portfolio-before-market-data-repair-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}.db"
            )
            with closing(sqlite3.connect(backup)) as target:
                conn.backup(target)
        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if conn.execute("SELECT 1 FROM decision_batches WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("a decision batch is running")
        if conn.execute("SELECT 1 FROM funnel_cycles WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("a market refresh is running")
        rows = [
            dict(row)
            for row in conn.execute("SELECT * FROM price_snapshots WHERE ticker=? ORDER BY snapshot_at,id", (ticker,))
        ]
        if (
            rows
            and conn.execute(
                "SELECT 1 FROM corporate_actions WHERE ticker=? AND effective_date>=? LIMIT 1",
                (ticker, min(_utc(row["snapshot_at"]).astimezone(NEW_YORK).date() for row in rows).isoformat()),
            ).fetchone()
        ):
            raise ValueError("corporate action may change historical price basis; manual review required")
        operations = [_operation(conn, row) for row in rows]
        report = {"ticker": ticker, "status": "applied" if apply else "dry run", "operations": operations}
        if apply:
            originals = {row["id"]: row for row in rows}
            for operation in operations:
                if operation["status"] not in ("restore_close", "quarantine"):
                    continue
                replacement = operation["replacement"]
                conn.execute(
                    """INSERT INTO market_price_repairs
                       (source_snapshot_id,ticker,original_json,replacement_json,reason) VALUES (?,?,?,?,?)""",
                    (
                        operation["id"],
                        ticker,
                        json.dumps(originals[operation["id"]], sort_keys=True),
                        json.dumps(replacement, sort_keys=True) if replacement else None,
                        operation["reason"],
                    ),
                )
                if replacement:
                    conn.execute(
                        """UPDATE price_snapshots SET price=:price,previous_close=:previous_close,
                           change_percent=:change_percent,volume=:volume,quoted_at=:quoted_at WHERE id=:id""",
                        replacement,
                    )
                else:
                    conn.execute("DELETE FROM price_snapshots WHERE id=?", (operation["id"],))
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("foreign key verification failed")
            conn.commit()
            report["backup"] = str(backup)
            backup.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticker")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        report = repair_market_quotes(load_settings().db_path, args.ticker, apply=args.apply)
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Refusing repair: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
