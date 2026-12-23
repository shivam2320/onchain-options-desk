"""Local operational diagnostics and consistent SQLite backups."""

import importlib.util
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .providers import PROVIDERS, configured_model
from .sessions import RunBusy


def overview(sessions):
    db = sessions.db
    task_counts = {r["state"]: r["n"] for r in db.execute(
        "SELECT state,count(*) AS n FROM tasks GROUP BY state")}
    turn_counts = {r["status"]: r["n"] for r in db.execute(
        "SELECT status,count(*) AS n FROM turns GROUP BY status")}
    rows = db.execute("SELECT at,data FROM agent_events WHERE kind='run_finished' ORDER BY id DESC LIMIT 100").fetchall()
    known = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    incomplete = 0
    for row in rows:
        usage = json.loads(row["data"]).get("usage", {})
        incomplete += usage.get("complete") is not True
        for key in known:
            value = usage.get(key)
            if type(value) is int and value >= 0:
                known[key] += value
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "sessions": db.execute("SELECT count(*) FROM sessions").fetchone()[0],
        "artifacts": db.execute("SELECT count(*) FROM artifacts").fetchone()[0],
        "tasks": task_counts, "turns": turn_counts,
        "due_tasks": db.execute("SELECT count(*) FROM tasks WHERE state='queued' AND next_run_at<=?",
                               (datetime.now(timezone.utc).isoformat(),)).fetchone()[0],
        "recent_usage": {"run_sample": len(rows), "incomplete_runs": incomplete, **known,
                         "note": "Known reported totals over the latest 100 finished runs; not billing totals."},
        "last_finished_at": rows[0]["at"] if rows else None,
        "alerts": db.execute("SELECT count(*) FROM risk_states WHERE status IN ('breach','warning','unknown') "
                            "AND revision=(SELECT max(revision) FROM risk_policies p "
                            "WHERE p.session_id=risk_states.session_id AND p.identity=risk_states.identity)").fetchone()[0],
    }


def doctor(sessions, provider=None, model=None, base_url=None):
    checks = []
    integrity = sessions.db.execute("PRAGMA quick_check").fetchall()
    checks.append({"name": "sqlite_integrity", "status": "pass" if all(r[0] == "ok" for r in integrity) else "fail"})
    foreign = sessions.db.execute("PRAGMA foreign_key_check").fetchone()
    checks.append({"name": "sqlite_references", "status": "pass" if foreign is None else "fail"})
    try:
        with sessions.lock():
            writer = "available"
    except RunBusy:
        writer = "busy"
    checks.append({"name": "writer_lock", "status": writer})
    checks.append({"name": "optional_tokenizer",
                   "status": "installed" if importlib.util.find_spec("tiktoken") else "not_installed"})
    if provider:
        if provider not in PROVIDERS:
            raise ValueError("Unknown provider")
        try:
            configured = configured_model(provider, model, base_url)
            executable = getattr(configured, "executable", None)
            ready = executable is None or (Path(executable).is_file() and os.access(executable, os.X_OK))
            checks.append({"name": "provider_configuration", "provider": provider,
                           "status": "configured" if ready else "missing_executable",
                           "note": "Configuration only; this does not verify login, entitlement or model behavior."})
        except ValueError:
            checks.append({"name": "provider_configuration", "provider": provider, "status": "not_configured"})
    status = overview(sessions)
    if writer == "available" and (status["tasks"].get("running", 0) or status["turns"].get("running", 0)):
        checks.append({"name": "abandoned_work", "status": "needs_recovery",
                       "note": "Run agent recover; interrupted work will not be retried automatically."})
    return {"checks": checks, "overview": status,
            "healthy": not any(c["status"] in ("fail", "needs_recovery", "not_configured", "missing_executable")
                               for c in checks)}


def recover(sessions):
    from .tasks import Tasks
    with sessions.lock():
        tasks = Tasks(sessions).recover()
        turns = sessions.db.execute("SELECT id,session_id,messages FROM turns WHERE status='running'").fetchall()
        sessions.db.execute("BEGIN IMMEDIATE")
        try:
            for row in turns:
                messages = json.loads(row["messages"])
                messages.append({"role": "assistant", "content": "Run interrupted before completion; not retried."})
                sessions.save(row["id"], messages, "interrupted")
                sessions.event(row["session_id"], row["id"], "run_finished",
                               {"status": "interrupted", "recovered": True})
            sessions.db.execute("COMMIT")
        except BaseException:
            sessions.db.execute("ROLLBACK")
            raise
        return {"recovered_tasks": tasks, "recovered_foreground_turns": len(turns),
                "note": "Completed evidence retained; no actions redispatched."}


def backup(sessions, destination):
    path = Path(destination).expanduser().resolve()
    if str(path) == sessions.path:
        raise ValueError("Backup destination must differ from the source database")
    # Reserve a new path atomically; never overwrite user data.
    descriptor = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        target = sqlite3.connect(str(path))
        try:
            sessions.db.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Backup verification failed")
        finally:
            target.close()
    except BaseException:
        path.unlink()
        raise
    return {"path": str(path), "verified": True,
            "note": "Consistent SQLite backup. Treat account evidence and conversation history as private."}
