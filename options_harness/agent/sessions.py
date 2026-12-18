"""Durable turns, tool evidence, and a process lock for single-writer runs."""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


class Sessions:
    def __init__(self, path="data/agent.sqlite"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, title TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                created_at TEXT NOT NULL, status TEXT NOT NULL, messages TEXT NOT NULL,
                metadata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_events (
                id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                turn_id TEXT NOT NULL REFERENCES turns(id), at TEXT NOT NULL,
                kind TEXT NOT NULL, data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                tool TEXT NOT NULL, at TEXT NOT NULL, content TEXT NOT NULL
            );
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def lock(self):
        if self.path == ":memory:":
            yield
            return
        import fcntl
        with open(self.path + ".lock", "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another agent run is using this database")
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def create(self, title):
        session_id = uuid.uuid4().hex
        self.db.execute("INSERT INTO sessions VALUES (?,?,?)", (session_id, now(), title[:160]))
        return session_id

    def require(self, session_id):
        if not self.db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
            raise ValueError("Unknown session: " + session_id)

    def list(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM sessions ORDER BY created_at DESC")]

    def turns(self, session_id):
        self.require(session_id)
        return [dict(r, messages=json.loads(r["messages"]), metadata=json.loads(r["metadata"]))
                for r in self.db.execute(
                    "SELECT * FROM turns WHERE session_id=? ORDER BY rowid", (session_id,))]

    def start_turn(self, session_id, prompt, metadata):
        self.require(session_id)
        # A previous process may have died after a tool started. Never auto-retry it.
        for turn in self.turns(session_id):
            if turn["status"] == "running":
                messages = turn["messages"] + [{
                    "role": "assistant",
                    "content": "Previous run was interrupted. Its unfinished actions were not retried.",
                }]
                self.save(turn["id"], messages, "interrupted")
        turn_id = uuid.uuid4().hex
        self.db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?)", (
            turn_id, session_id, now(), "running",
            json.dumps([{"role": "user", "content": prompt}]), json.dumps(metadata),
        ))
        return turn_id

    def save(self, turn_id, messages, status="running"):
        self.db.execute("UPDATE turns SET messages=?,status=? WHERE id=?",
                        (json.dumps(messages, allow_nan=False), status, turn_id))

    def event(self, session_id, turn_id, kind, data):
        self.db.execute("INSERT INTO agent_events(session_id,turn_id,at,kind,data) VALUES (?,?,?,?,?)",
                        (session_id, turn_id, now(), kind, json.dumps(data, allow_nan=False)))

    def events(self, session_id):
        self.require(session_id)
        return [dict(r, data=json.loads(r["data"])) for r in self.db.execute(
            "SELECT * FROM agent_events WHERE session_id=? ORDER BY id", (session_id,))]

    def artifact(self, session_id, tool, data):
        artifact_id = uuid.uuid4().hex
        content = json.dumps(data, allow_nan=False, sort_keys=True)
        self.db.execute("INSERT INTO artifacts VALUES (?,?,?,?,?)",
                        (artifact_id, session_id, tool, now(), content))
        return artifact_id, content

    def read_artifact(self, session_id, artifact_id, offset=0, limit=4000):
        row = self.db.execute("SELECT * FROM artifacts WHERE id=? AND session_id=?",
                              (artifact_id, session_id)).fetchone()
        if row is None:
            raise ValueError("Artifact not found in this session")
        text = row["content"]
        return {"artifact_id": artifact_id, "tool": row["tool"], "at": row["at"],
                "offset": offset, "total_characters": len(text), "text": text[offset:offset + limit],
                "next_offset": offset + limit if offset + limit < len(text) else None}
