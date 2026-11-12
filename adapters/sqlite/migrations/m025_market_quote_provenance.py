from __future__ import annotations

import sqlite3

from ._helpers import column_names

VERSION = 25


def upgrade(conn: sqlite3.Connection) -> None:
    if "quoted_at" not in column_names(conn, "price_snapshots"):
        conn.execute("ALTER TABLE price_snapshots ADD COLUMN quoted_at TIMESTAMP")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_price_repairs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_snapshot_id INTEGER NOT NULL,
            ticker TEXT NOT NULL,
            original_json TEXT NOT NULL,
            replacement_json TEXT,
            reason TEXT NOT NULL,
            repaired_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
    """)
