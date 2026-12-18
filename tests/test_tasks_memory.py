import tempfile
import unittest
from pathlib import Path

from options_harness.agent.builtin import build_registry
from options_harness.agent.demo import DemoModel, ScriptedModel, call
from options_harness.agent.memory import Memory
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tasks import Tasks, Worker


class DurableWorkTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions(":memory:")
        self.at = "2026-12-18T12:00:00+00:00"
        self.queue = Tasks(self.sessions, lambda: self.at)
        self.skills = Skills()
        self.registry = build_registry(self.skills)

    def tearDown(self):
        self.sessions.close()

    def worker(self, factory=lambda definition: DemoModel()):
        return Worker(self.sessions, self.registry, self.skills, factory, lambda: self.at)

    def add(self, **kwargs):
        return self.queue.enqueue("Hypothetical pricing example", {"provider": "demo"}, **kwargs)

    def test_finite_recurrence_and_due_time(self):
        task = self.add(interval_seconds=60, max_runs=2)
        self.assertEqual(self.worker().once()["task_state"], "queued")
        self.assertEqual(self.worker().once()["status"], "idle")
        self.at = "2026-12-18T12:01:00+00:00"
        self.assertEqual(self.worker().once()["task_state"], "completed")
        self.assertEqual(self.worker().once()["status"], "idle")
        saved = self.queue.inspect(task["id"])
        self.assertEqual(saved["run_count"], 2)
        self.assertEqual(len(self.sessions.turns(task["session_id"])), 2)

    def test_cancel_before_claim_and_explicit_retry(self):
        task = self.add()
        self.queue.cancel(task["id"])
        self.assertEqual(self.worker().once()["status"], "idle")
        retry = self.queue.retry(task["id"])
        self.assertEqual(retry["retry_of"], task["id"])
        self.assertEqual(self.worker().once()["status"], "completed")
        self.assertEqual(self.queue.get(task["id"])["state"], "cancelled")

    def test_cancel_after_model_before_tool_dispatch(self):
        task = self.add(mode="paper")
        queue = self.queue

        class CancelModel:
            name = "cancel-test"

            def complete(self, messages, tools):
                queue.cancel(task["id"])
                return call("pending", "paper_example", {})

        result = self.worker(lambda d: CancelModel()).once()
        self.assertEqual(result["status"], "cancelled")
        events = self.sessions.events(task["session_id"])
        self.assertFalse(any(e["kind"] == "tool_started" for e in events))

    def test_failure_stops_recurrence(self):
        task = self.add(interval_seconds=60, max_runs=3)

        def broken(d):
            raise ValueError("provider setup failed")

        self.assertEqual(self.worker(broken).once()["status"], "failed")
        self.at = "2026-12-19T12:00:00+00:00"
        self.assertEqual(self.worker().once()["status"], "idle")
        self.assertEqual(self.queue.get(task["id"])["run_count"], 1)

    def test_crash_claim_is_not_redispatched(self):
        task = self.add()
        with self.sessions.lock():
            claimed, run_id = self.queue.claim()
        self.assertEqual(claimed["id"], task["id"])
        result = self.worker().once()
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["status"], "idle")
        self.assertEqual(self.queue.get(task["id"])["state"], "interrupted")
        self.assertEqual(self.queue.inspect(task["id"])["runs"][0]["id"], run_id)

    def test_claim_requires_lock_and_rejects_credentials(self):
        with self.assertRaises(ValueError):
            self.queue.claim()
        with self.assertRaises(ValueError):
            self.queue.enqueue("Task", {"provider": "demo", "api_key": "secret"})
        with self.assertRaises(ValueError):
            self.add(interval_seconds=60)

    def test_restart_and_worker_contention(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent.sqlite"
            first = Sessions(path)
            task = Tasks(first).enqueue("Example", {"provider": "demo"})
            first.close()
            first, second = Sessions(path), Sessions(path)
            try:
                worker = Worker(second, self.registry, self.skills)
                with first.lock():
                    self.assertEqual(worker.once()["status"], "busy")
                self.assertEqual(worker.once()["status"], "completed")
                self.assertEqual(Tasks(first).get(task["id"])["state"], "completed")
            finally:
                first.close()
                second.close()

    def test_memory_revision_expiration_and_session_isolation(self):
        memory = Memory(self.sessions)
        session = self.sessions.create("First")
        other = self.sessions.create("Other")
        artifact, _ = self.sessions.artifact(session, "test", {"spot": 3000})
        memory.put(session, "market.eth", "Observed spot 3000", "observation",
                   source_artifact=artifact, expires_at="2026-12-18T12:01:00+00:00")
        self.assertEqual(len(memory.search(session, at=self.at)), 1)
        self.assertEqual(memory.search(session, at="2026-12-18T12:02:00+00:00"), [])
        self.assertTrue(memory.get(session, "market.eth", at="2026-12-18T12:02:00+00:00")["expired"])
        with self.assertRaises(ValueError):
            memory.put(other, "market.eth", "Observed spot", "observation", source_artifact=artifact)
        with self.assertRaises(ValueError):
            memory.put(session, "missing.source", "Claim", "observation")
        memory.put(session, "market.eth", "Needs refresh", "note")
        self.assertEqual(memory.get(session, "market.eth")["revision"], 2)
        memory.delete(session, "market.eth")
        self.assertEqual(memory.search(session), [])
        self.assertEqual(len(memory.history(session, "market.eth")), 3)

    def test_memory_survives_context_pruning_and_is_retrievable(self):
        from options_harness.agent.runtime import Agent, Limits
        session = self.sessions.create("Memory")
        Memory(self.sessions).put(session, "preferred.asset", "ETH", "preference")
        old = self.sessions.start_turn(session, "x" * 16000, {})
        self.sessions.save(old, [{"role": "user", "content": "x" * 16000},
                                {"role": "assistant", "content": "Saved"}], "completed")
        model = ScriptedModel([call("read", "memory_get", {"key": "preferred.asset"}),
                               {"content": "Your preferred asset is ETH."}])
        result = Agent(model, self.registry, self.sessions, self.skills,
                       limits=Limits(max_context_chars=20000)).run("What asset?", session)
        self.assertEqual(result["status"], "completed")
        self.assertIn("preferred.asset", model.requests[0]["messages"][0]["content"])
        self.assertEqual(len(model.requests[0]["messages"]), 2)


if __name__ == "__main__":
    unittest.main()
