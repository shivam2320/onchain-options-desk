"""Bounded, revisioned session memory with evidence and expiration."""

import re

from ..models import timestamp
from .sessions import now


KINDS = ("note", "preference", "decision", "observation")


class Memory:
    def __init__(self, sessions):
        self.sessions = sessions
        self.db = sessions.db

    def _latest(self, session_id):
        self.sessions.require(session_id)
        return [dict(row) for row in self.db.execute("""
            SELECT m.* FROM memory_revisions m
            JOIN (
                SELECT key, MAX(revision) AS revision FROM memory_revisions
                WHERE session_id=? GROUP BY key
            ) latest ON m.key=latest.key AND m.revision=latest.revision
            WHERE m.session_id=? ORDER BY m.id DESC
        """, (session_id, session_id))]

    @staticmethod
    def _view(row, at=None):
        return dict(row, expired=bool(row["expires_at"] and
                                     timestamp(row["expires_at"]) <= timestamp(at or now())),
                    deleted=bool(row["deleted"]))

    def get(self, session_id, key, at=None):
        rows = [r for r in self._latest(session_id) if r["key"] == key and not r["deleted"]]
        if not rows:
            raise ValueError("Memory key not found in this session: " + key)
        return self._view(rows[0], at)

    def search(self, session_id, query="", limit=10, include_expired=False, at=None):
        if not isinstance(query, str) or len(query) > 200 or type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("Invalid memory search")
        query = query.casefold()
        result = []
        for row in self._latest(session_id):
            item = self._view(row, at)
            if item["deleted"] or (item["expired"] and not include_expired):
                continue
            if query not in (item["key"] + " " + item["content"]).casefold():
                continue
            result.append(item)
        return result[:limit]

    def catalog(self, session_id):
        return [{k: row[k] for k in ("key", "kind", "revision", "origin")}
                for row in self.search(session_id, limit=20)]

    def put(self, session_id, key, content, kind="note", origin="user",
            source_artifact=None, expires_at=None):
        self.sessions.require(session_id)
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", key):
            raise ValueError("Memory key must be 1–64 lowercase letters, digits, dots, underscores or hyphens")
        if not isinstance(content, str) or not content.strip() or len(content) > 2000:
            raise ValueError("Memory content must be 1–2000 characters")
        if kind not in KINDS or origin not in ("user", "agent"):
            raise ValueError("Invalid memory kind or origin")
        if kind == "observation" and not source_artifact:
            raise ValueError("Observation memory requires a source artifact")
        if source_artifact:
            self.sessions.read_artifact(session_id, source_artifact, limit=1)
        if expires_at:
            expires_at = timestamp(expires_at).isoformat()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._latest(session_id)
            old = next((r for r in existing if r["key"] == key), None)
            if (old is None or old["deleted"]) and sum(not r["deleted"] for r in existing) >= 50:
                raise ValueError("Session memory limit reached (50 active keys)")
            revision = old["revision"] + 1 if old else 1
            self.db.execute("""
                INSERT INTO memory_revisions
                (session_id,key,revision,kind,content,origin,source_artifact,expires_at,deleted,at)
                VALUES (?,?,?,?,?,?,?,?,0,?)
            """, (session_id, key, revision, kind, content, origin, source_artifact, expires_at, now()))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return self.get(session_id, key)

    def delete(self, session_id, key, origin="user"):
        if origin not in ("user", "agent"):
            raise ValueError("Invalid memory origin")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            old = self.get(session_id, key)
            self.db.execute("""
                INSERT INTO memory_revisions
                (session_id,key,revision,kind,content,origin,source_artifact,expires_at,deleted,at)
                VALUES (?,?,?,?,?,?,?,?,1,?)
            """, (session_id, key, old["revision"] + 1, old["kind"], "", origin,
                  old["source_artifact"], old["expires_at"], now()))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"key": key, "deleted": True, "revision": old["revision"] + 1}

    def history(self, session_id, key):
        self.sessions.require(session_id)
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM memory_revisions WHERE session_id=? AND key=? ORDER BY revision",
            (session_id, key))]
