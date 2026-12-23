import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from options_harness.agent.operations import doctor, overview, backup, recover
from options_harness.agent.sessions import Sessions, RunBusy
from options_harness.agent.tasks import Tasks, Worker
from options_harness.agent.skills import Skills
from options_harness.agent.tools import Registry


class OperationsTests(unittest.TestCase):
    def test_backup_is_consistent_private_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            db, destination = Path(directory) / "state.sqlite", Path(directory) / "backup.sqlite"
            store = Sessions(db)
            sid = store.create("account")
            artifact, _ = store.artifact(sid, "test", {"value": 42})
            result = backup(store, destination)
            self.assertTrue(result["verified"])
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            restored = Sessions(destination)
            self.assertEqual(json.loads(restored.read_artifact(sid, artifact)["text"]), {"value": 42})
            restored.close()
            with self.assertRaises(FileExistsError):
                backup(store, destination)
            self.assertTrue(doctor(store)["healthy"])
            store.close()

    def test_process_crash_recovery_never_replays_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "state.sqlite")
            store = Sessions(db)
            task = Tasks(store).enqueue("do not replay", {"provider": "demo"})
            code = """
import os,sys
from options_harness.agent.sessions import Sessions
from options_harness.agent.tasks import Tasks
s=Sessions(sys.argv[1])
with s.lock():
 t,run=Tasks(s).claim()
 turn=s.start_turn(t["session_id"],"in flight",{"task":{"task_id":t["id"]}})
 s.artifact(t["session_id"],"completed_evidence",{"effect":"recorded"})
 os._exit(9)
"""
            process = subprocess.run([sys.executable, "-c", code, db], capture_output=True)
            self.assertEqual(process.returncode, 9)
            self.assertFalse(doctor(store)["healthy"])
            self.assertEqual(recover(store)["recovered_tasks"], 1)
            self.assertEqual(Tasks(store).get(task["id"])["state"], "interrupted")
            self.assertEqual(store.turns(task["session_id"])[0]["status"], "interrupted")
            self.assertEqual(Worker(store, Registry(), Skills()).once()["status"], "idle")
            self.assertEqual(store.list_artifacts(task["session_id"])["items"][0]["tool"], "completed_evidence")
            self.assertEqual(recover(store)["recovered_tasks"], 0)
            self.assertTrue(doctor(store)["healthy"])
            store.close()

    def test_lock_prevents_recovery_in_other_process(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "state.sqlite")
            store = Sessions(db)
            with store.lock():
                result = subprocess.run([sys.executable, "-c",
                    "import sys;from options_harness.agent.sessions import Sessions,RunBusy;"
                    "from options_harness.agent.operations import recover\n"
                    "try: recover(Sessions(sys.argv[1]))\n"
                    "except RunBusy: sys.exit(7)\n", db], capture_output=True)
                self.assertEqual(result.returncode, 7)
            store.close()

    def test_foreground_recovery_and_partial_usage(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("foreground")
            turn = store.start_turn(sid, "in progress", {})
            self.assertEqual(recover(store)["recovered_foreground_turns"], 1)
            self.assertEqual(store.turns(sid)[0]["status"], "interrupted")
            store.event(sid, turn, "run_finished", {"usage": {
                "complete": True, "prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}})
            result = overview(store)["recent_usage"]
            self.assertEqual(result["total_tokens"], 25)
            self.assertEqual(result["incomplete_runs"], 1)
        finally:
            store.close()
