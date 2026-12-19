import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from options_harness.agent.builtin import build_registry
from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.runtime import Agent
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.cli import main


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions(":memory:")
        self.sid = self.store.create("evidence")
        self.ids = [self.store.artifact(self.sid, "report", {"value": i})[0] for i in range(5)]

    def tearDown(self):
        self.store.close()

    def test_pagination_is_stable_when_new_results_arrive(self):
        first = self.store.list_artifacts(self.sid, limit=2)
        self.store.artifact(self.sid, "report", {"new": True})
        second = self.store.list_artifacts(self.sid, before=first["next_before"], limit=2)
        third = self.store.list_artifacts(self.sid, before=second["next_before"], limit=2)
        found = [i["artifact_id"] for page in (first, second, third) for i in page["items"]]
        self.assertEqual(found, list(reversed(self.ids)))
        self.assertIsNone(third["next_before"])
        self.assertNotIn("content", first["items"][0])

    def test_scope_filters_and_failures_are_not_hidden(self):
        other = self.store.create("other")
        foreign = self.store.artifact(other, "report", {"secret": True})[0]
        failed = self.store.artifact(self.sid, "failed_read", {"ok": False, "error": "unavailable"})[0]
        page = self.store.list_artifacts(self.sid, tool="failed_read")
        self.assertEqual([r["artifact_id"] for r in page["items"]], [failed])
        self.assertEqual(self.store.list_artifacts(self.sid, tool="%")["items"], [])
        with self.assertRaises(ValueError):
            self.store.list_artifacts(self.sid, before=foreign)
        with self.assertRaises(ValueError):
            self.store.read_artifact(self.sid, foreign)

    def test_limits_and_read_slicing(self):
        for size in (0, 51, True):
            with self.assertRaises(ValueError):
                self.store.list_artifacts(self.sid, limit=size)
        for offset, limit in ((-1, 2), (True, 2), (0, 12001), (0, 0)):
            with self.assertRaises(ValueError):
                self.store.read_artifact(self.sid, self.ids[0], offset, limit)
        first = self.store.read_artifact(self.sid, self.ids[0], limit=4)
        rest = self.store.read_artifact(self.sid, self.ids[0], offset=first["next_offset"])
        self.assertEqual(json.loads(first["text"] + rest["text"]), {"value": 0})

    def test_agent_discovers_evidence_without_prior_conversation(self):
        skills = Skills()
        model = ScriptedModel([
            call("discover", "artifact_list", {"tool": "report", "limit": 1}),
            call("inspect", "artifact_read", {"artifact_id": self.ids[-1]}),
            {"content": "The saved report contains value 4."},
        ])
        result = Agent(model, build_registry(skills), self.store, skills).run("Find the saved report", self.sid)
        self.assertEqual(result["status"], "completed")
        finishes = [e for e in self.store.events(self.sid) if e["kind"] == "tool_finished"]
        self.assertEqual([e["data"]["ok"] for e in finishes], [True, True])
        tool_messages = [m for m in model.requests[1]["messages"] if m["role"] == "tool"]
        catalog = json.loads(tool_messages[-1]["content"])
        self.assertEqual(catalog["data"]["items"][0]["artifact_id"], self.ids[-1])

    def test_cli_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "evidence.sqlite")
            store = Sessions(db)
            sid = store.create("restart")
            artifact, _ = store.artifact(sid, "risk_report", {"status": "unknown"})
            store.close()
            base = ["agent", "evidence", "--db", db, "--session", sid]
            output = io.StringIO()
            with patch("sys.stdout", output):
                self.assertEqual(main(base + ["list", "--tool", "risk_report"]), 0)
            self.assertEqual(json.loads(output.getvalue())["items"][0]["artifact_id"], artifact)
            output = io.StringIO()
            with patch("sys.stdout", output):
                self.assertEqual(main(base + ["read", artifact]), 0)
            self.assertEqual(json.loads(json.loads(output.getvalue())["text"])["status"], "unknown")
