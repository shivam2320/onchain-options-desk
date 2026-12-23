"""Durable bounded task queue; claimed work is never blindly replayed."""

import json
import uuid
from datetime import timedelta

from ..models import timestamp
from .providers import configured_model, PROVIDERS, DEFAULT_URLS
from .runtime import Agent, Limits
from .sessions import RunBusy, now


TERMINAL = {"completed", "failed", "halted", "cancelled", "interrupted"}


class Tasks:
    def __init__(self, sessions, clock=now):
        self.sessions, self.db, self.clock = sessions, sessions.db, clock

    def _event(self, task_id, kind, data):
        self.db.execute("INSERT INTO task_events(task_id,at,kind,data) VALUES (?,?,?,?)",
                        (task_id, self.clock(), kind, json.dumps(data)))

    def enqueue(self, prompt, provider, session_id=None, mode="read", limits=None,
                run_at=None, interval_seconds=None, max_runs=1, retry_of=None):
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
            raise ValueError("Task prompt must be 1–16000 characters")
        if mode not in ("read", "paper"):
            raise ValueError("Task mode must be read or paper")
        if type(max_runs) is not int or not 1 <= max_runs <= 1000:
            raise ValueError("Task max_runs must be between 1 and 1000")
        if interval_seconds is not None and (
            type(interval_seconds) is not int or not 60 <= interval_seconds <= 31536000
        ):
            raise ValueError("Task interval must be 60–31536000 seconds")
        if (max_runs > 1) != (interval_seconds is not None):
            raise ValueError("Recurring tasks require both an interval and max_runs > 1")
        if not isinstance(provider, dict) or set(provider) - {"provider", "model", "base_url"}:
            raise ValueError("Task provider accepts only provider, model, and base_url (no credentials)")
        provider = dict(provider)
        if provider.get("provider") in PROVIDERS:
            model = provider.get("model")
            base = provider.get("base_url", DEFAULT_URLS[provider["provider"]])
            if not isinstance(model, str) or not isinstance(base, str):
                raise ValueError("Task model and base_url must be strings")
            configured_model(provider["provider"], model, base, from_env=False)
            provider["base_url"] = base
        elif provider != {"provider": "demo"}:
            raise ValueError("Unknown task provider configuration")
        limits = Limits(**(limits or {})).__dict__
        at = timestamp(run_at or self.clock()).isoformat()
        definition = {"prompt": prompt, "provider": provider, "mode": mode, "limits": limits}
        task_id = uuid.uuid4().hex
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if session_id:
                self.sessions.require(session_id)
            else:
                session_id = self.sessions.create(prompt)
            self.db.execute("""
                INSERT INTO tasks
                (id,session_id,definition,state,created_at,updated_at,next_run_at,
                 interval_seconds,max_runs,retry_of)
                VALUES (?,?,?,'queued',?,?,?,?,?,?)
            """, (task_id, session_id, json.dumps(definition), self.clock(), self.clock(),
                  at, interval_seconds, max_runs, retry_of))
            self._event(task_id, "enqueued", {"mode": mode, "retry_of": retry_of})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return self.get(task_id)

    def get(self, task_id, session_id=None):
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or (session_id is not None and row["session_id"] != session_id):
            raise ValueError("Task not found")
        return dict(row, definition=json.loads(row["definition"]),
                    cancel_requested=bool(row["cancel_requested"]))

    def list(self, session_id=None, limit=50):
        if session_id:
            self.sessions.require(session_id)
        rows = self.db.execute("""
            SELECT id FROM tasks WHERE (? IS NULL OR session_id=?)
            ORDER BY rowid DESC LIMIT ?
        """, (session_id, session_id, limit))
        return [self.get(row["id"]) for row in rows]

    def inspect(self, task_id, session_id=None):
        task = self.get(task_id, session_id)
        task["runs"] = [dict(row, result=json.loads(row["result"]) if row["result"] else None)
                        for row in self.db.execute(
                            "SELECT * FROM task_runs WHERE task_id=? ORDER BY number DESC LIMIT 20",
                            (task_id,))]
        task["events"] = [dict(row, data=json.loads(row["data"])) for row in self.db.execute(
            "SELECT * FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 100", (task_id,))]
        return task

    def cancel(self, task_id):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            task = self.get(task_id)
            if task["state"] not in TERMINAL:
                state = "cancelled" if task["state"] == "queued" else task["state"]
                self.db.execute("UPDATE tasks SET cancel_requested=1,state=?,updated_at=? WHERE id=?",
                                (state, self.clock(), task_id))
                self._event(task_id, "cancel_requested", {})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return self.get(task_id)

    def retry(self, task_id):
        task = self.get(task_id)
        if task["state"] not in {"failed", "halted", "cancelled", "interrupted"}:
            raise ValueError("Only failed, halted, cancelled or interrupted tasks can be retried")
        d = task["definition"]
        return self.enqueue(d["prompt"], d["provider"], session_id=task["session_id"],
                            mode=d["mode"], limits=d["limits"], retry_of=task_id)

    def _require_writer(self):
        if not self.sessions._lock_depth:
            raise ValueError("Task execution requires the database writer lock")

    def recover(self):
        """Lock ownership proves old running claims are abandoned, not merely slow."""
        self._require_writer()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            abandoned = self.db.execute("SELECT id,session_id FROM tasks WHERE state='running'").fetchall()
            for task in abandoned:
                result = {"status": "interrupted", "answer": "Worker stopped before recording completion; not retried."}
                self.db.execute("UPDATE task_runs SET status='interrupted',finished_at=?,result=? "
                                "WHERE task_id=? AND status='running'",
                                (self.clock(), json.dumps(result), task["id"]))
                self.db.execute("UPDATE tasks SET state='interrupted',updated_at=? WHERE id=?",
                                (self.clock(), task["id"]))
                for turn in self.sessions.turns(task["session_id"]):
                    if turn["status"] == "running" and turn["metadata"].get("task", {}).get("task_id") == task["id"]:
                        messages = turn["messages"] + [{"role": "assistant", "content": result["answer"]}]
                        self.sessions.save(turn["id"], messages, "interrupted")
                self._event(task["id"], "recovered_as_interrupted", {})
            self.db.execute("COMMIT")
            return len(abandoned)
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def claim(self):
        self._require_writer()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("""
                SELECT id FROM tasks WHERE state='queued' AND cancel_requested=0
                AND next_run_at<=? AND run_count<max_runs ORDER BY next_run_at,rowid LIMIT 1
            """, (timestamp(self.clock()).isoformat(),)).fetchone()
            if row is None:
                self.db.execute("COMMIT")
                return None
            task_id = row["id"]
            self.db.execute("UPDATE tasks SET state='running',run_count=run_count+1,updated_at=? WHERE id=?",
                            (self.clock(), task_id))
            task = self.get(task_id)
            run_id = uuid.uuid4().hex
            self.db.execute("INSERT INTO task_runs(id,task_id,number,status,started_at) "
                            "VALUES (?,?,?,'running',?)",
                            (run_id, task_id, task["run_count"], self.clock()))
            self._event(task_id, "claimed", {"run_id": run_id, "number": task["run_count"]})
            self.db.execute("COMMIT")
            return task, run_id
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def finish(self, task_id, run_id, result):
        self._require_writer()
        status = result["status"]
        if status not in TERMINAL:
            raise ValueError("Invalid task run result")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            task = self.get(task_id)
            run = self.db.execute("SELECT status FROM task_runs WHERE id=? AND task_id=?",
                                  (run_id, task_id)).fetchone()
            if task["state"] != "running" or run is None or run["status"] != "running":
                raise ValueError("Task run is not active")
            state = "cancelled" if task["cancel_requested"] else status
            next_run = task["next_run_at"]
            if state == "completed" and task["run_count"] < task["max_runs"]:
                state = "queued"
                next_run = (timestamp(self.clock()) + timedelta(seconds=task["interval_seconds"])).isoformat()
            self.db.execute("UPDATE task_runs SET status=?,finished_at=?,result=? WHERE id=?",
                            (status, self.clock(), json.dumps(result), run_id))
            self.db.execute("UPDATE tasks SET state=?,updated_at=?,next_run_at=? WHERE id=?",
                            (state, self.clock(), next_run, task_id))
            self._event(task_id, "run_finished", {"run_id": run_id, "status": status, "task_state": state})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return self.get(task_id)


def task_model(definition):
    config = definition["provider"]
    if config["provider"] == "demo":
        from .demo import DemoModel
        return DemoModel()
    return configured_model(config["provider"], config["model"], config["base_url"])


class Worker:
    def __init__(self, sessions, registry, skills, model_factory=task_model, clock=now):
        self.sessions, self.registry, self.skills = sessions, registry, skills
        self.model_factory = model_factory
        self.queue = Tasks(sessions, clock)

    def once(self, cancelled=None):
        try:
            with self.sessions.lock():
                if cancelled and cancelled():
                    return {"status": "cancelled"}
                recovered = self.queue.recover()
                claim = self.queue.claim()
                if claim is None:
                    return {"status": "idle", "recovered": recovered}
                task, run_id = claim
                d = task["definition"]
                try:
                    if self.queue.get(task["id"])["cancel_requested"]:
                        result = {"status": "cancelled", "answer": "Cancelled before model initialization."}
                    else:
                        model = self.model_factory(d)
                        result = Agent(model, self.registry, self.sessions, self.skills,
                                       d["mode"], Limits(**d["limits"])).run(
                            d["prompt"], task["session_id"],
                            cancelled=lambda: self.queue.get(task["id"])["cancel_requested"] or
                            bool(cancelled and cancelled()),
                            task_context={"task_id": task["id"], "run_id": run_id},
                        )
                except KeyboardInterrupt:
                    result = {"status": "interrupted", "answer": "Worker interrupted; not retried."}
                except Exception as error:
                    result = {"status": "failed", "answer": "Task initialization failed (%s)." % type(error).__name__}
                finished = self.queue.finish(task["id"], run_id, result)
                return {"status": result["status"], "task_id": task["id"], "run_id": run_id,
                        "task_state": finished["state"], "result": result, "recovered": recovered}
        except RunBusy:
            return {"status": "busy"}
