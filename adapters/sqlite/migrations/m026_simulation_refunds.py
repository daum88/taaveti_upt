from __future__ import annotations

import re
import sqlite3

from ._helpers import table_sql

VERSION = 26

REMOVAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS simulation_instrument_removals (
    ticker TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    original_instrument_json TEXT NOT NULL,
    removed_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS simulation_position_refunds (
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    ticker TEXT NOT NULL REFERENCES simulation_instrument_removals(ticker),
    original_holding_json TEXT NOT NULL,
    UNIQUE(user_id, ticker)
);
"""


def upgrade(conn: sqlite3.Connection) -> None:
    sql = table_sql(conn, "transactions")
    if "'SIMULATION_REFUND'" in sql:
        conn.executescript(REMOVAL_SCHEMA)
        return
    if conn.in_transaction:
        raise ValueError("Simulation refund migration requires an idle connection")
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        objects = conn.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name='transactions' AND type IN ('index','trigger') AND sql IS NOT NULL"
        ).fetchall()
        sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='transactions'").fetchone()
        replacement = re.sub(
            r'^CREATE TABLE (?:IF NOT EXISTS )?["\x60\[]?transactions["\x60\]]?',
            "CREATE TABLE transactions_refund_upgrade",
            sql,
            count=1,
            flags=re.IGNORECASE,
        ).replace("'FEE'", "'FEE','SIMULATION_REFUND'")
        conn.execute(replacement)
        conn.execute("INSERT INTO transactions_refund_upgrade SELECT * FROM transactions")
        conn.execute("DROP TABLE transactions")
        conn.execute("ALTER TABLE transactions_refund_upgrade RENAME TO transactions")
        if sequence:
            conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='transactions'", (sequence[0],))
        for row in objects:
            conn.execute(row[0])
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Simulation refund migration would break foreign-key references")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute(f"PRAGMA foreign_keys={int(foreign_keys)}")
    conn.executescript(REMOVAL_SCHEMA)
