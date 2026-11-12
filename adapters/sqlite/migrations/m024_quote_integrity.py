from __future__ import annotations

import sqlite3

from ._helpers import column_names

VERSION = 24


def upgrade(conn: sqlite3.Connection) -> None:
    if "quoted_at" not in column_names(conn, "execution_quote_audits"):
        conn.execute("ALTER TABLE execution_quote_audits ADD COLUMN quoted_at TIMESTAMP")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS execution_integrity_issues (
            transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            detected_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE IF NOT EXISTS valuation_quarantine (
            source_snapshot_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            original_json TEXT NOT NULL,
            reason TEXT NOT NULL,
            quarantined_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
    """)
