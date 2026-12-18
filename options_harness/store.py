"""SQLite is the durable paper account and append-only event journal."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Portfolio, Position, number, timestamp


class Store:
    def __init__(self, path, initial_cash="10000"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        cash = number(initial_cash)
        if cash <= 0:
            raise ValueError("Initial cash must be positive")
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS positions (
                instrument TEXT PRIMARY KEY, quantity TEXT NOT NULL, cost TEXT NOT NULL,
                opened_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, event_time TEXT NOT NULL,
                kind TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS observations (
                id TEXT PRIMARY KEY, event_time TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS quote_liquidity (
                instrument TEXT NOT NULL, observed_at TEXT NOT NULL, side TEXT NOT NULL,
                consumed TEXT NOT NULL, PRIMARY KEY(instrument,observed_at,side)
            );
        """)
        self.db.execute("INSERT OR IGNORE INTO account VALUES (1, ?)", (str(cash),))

    def close(self):
        self.db.close()

    def portfolio(self):
        positions = {
            row["instrument"]: Position(
                row["instrument"], number(row["quantity"]), number(row["cost"]),
                timestamp(row["opened_at"]),
            )
            for row in self.db.execute("SELECT * FROM positions")
        }
        return Portfolio(number(self.db.execute("SELECT cash FROM account").fetchone()[0]), positions)

    def event(self, at, kind, payload):
        self.db.execute(
            "INSERT INTO events(recorded_at,event_time,kind,payload) VALUES (?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), at.isoformat(), kind,
             json.dumps(payload, sort_keys=True, default=str)),
        )

    def events(self):
        return [
            dict(row, payload=json.loads(row["payload"]))
            for row in self.db.execute("SELECT * FROM events ORDER BY id")
        ]
