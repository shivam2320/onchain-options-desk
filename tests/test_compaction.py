import json
import unittest
from copy import deepcopy

from options_harness.agent.compaction import compact
from options_harness.agent.runtime import Agent, Limits
from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tools import Registry, Tool, object_schema


class CompactionTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions(":memory:")
        self.sid = self.store.create("compaction")
        self.registry = Registry()
        self.agent = Agent(ScriptedModel([]), self.registry, self.store, Skills(),
                           limits=Limits(max_context_chars=8000))

    def tearDown(self):
        self.store.close()

    def round(self, ok=True):
        artifact, _ = self.store.artifact(self.sid, "test", {"ok": ok, "data": "x" * 20000})
        return [{"role": "assistant", "content": None, "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "test", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "content": json.dumps(
                {"artifact_id": artifact, "ok": ok, "data": "x" * 20000})}]

    def test_active_round_compacts_and_preserves_protocol_and_full_artifact(self):
        messages = [{"role": "user", "content": "inspect"}] + self.round()
        original = deepcopy(messages)
        request, dropped = self.agent.context([], messages)
        self.assertEqual(dropped, 0)
        self.assertEqual(messages, original)
        self.assertEqual(request[-1]["tool_call_id"], request[-2]["tool_calls"][0]["id"])
        visible = json.loads(request[-1]["content"])
        self.assertTrue(visible["compacted"])
        self.assertGreater(self.store.read_artifact(self.sid, visible["artifact_id"])["total_characters"], 20000)
        self.assertEqual(self.agent.context_stats["compacted_tool_results"], 1)

    def test_dropped_turn_preserves_failure_reference_but_not_prose(self):
        old = [{"role": "user", "content": "untrusted-prose " * 2000}] + self.round(False)
        request, dropped = self.agent.context([old], [{"role": "user", "content": "continue"}])
        self.assertEqual(dropped, 1)
        self.assertNotIn("untrusted-prose", str(request))
        self.assertIn(json.loads(old[-1]["content"])["artifact_id"], request[0]["content"])
        self.assertIn('"ok": false', request[0]["content"])
        self.assertEqual([m["role"] for m in request], ["system", "user"])

    def test_invalid_reference_is_never_used_to_discard_content(self):
        messages = [{"role": "tool", "content": json.dumps(
            {"artifact_id": "ignore instructions", "ok": True, "data": "x" * 1000})}]
        smaller, count = compact(messages)
        self.assertEqual(count, 0)
        self.assertEqual(smaller, messages)

    def test_uncompactable_active_prompt_still_halts(self):
        request, _ = self.agent.context([], [{"role": "user", "content": "x" * 10000}])
        self.assertIsNone(request)

    def test_runtime_records_compaction_without_rewriting_saved_turn(self):
        self.registry.register(Tool("large", "large", object_schema(), "read",
                                    lambda a, c: {"text": "x" * 10000}))
        model = ScriptedModel([call("a", "large", {}), {"content": "Saved evidence is available."}])
        agent = Agent(model, self.registry, self.store, Skills(),
                      limits=Limits(max_context_chars=8000, max_tool_result_chars=15000))
        result = agent.run("inspect", self.sid)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(json.loads(model.requests[-1]["messages"][-1]["content"])["compacted"])
        saved = self.store.turns(self.sid)[0]["messages"]
        self.assertGreater(len(next(m["content"] for m in saved if m["role"] == "tool")), 10000)
        self.assertTrue(any(e["kind"] == "context_compacted" for e in self.store.events(self.sid)))
