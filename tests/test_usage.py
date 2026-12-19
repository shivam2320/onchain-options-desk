import json
import unittest
from unittest.mock import patch

from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.provider import OpenAICompatible, ProviderError, token_usage
from options_harness.agent.runtime import Agent, Limits
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tasks import Tasks
from options_harness.agent.tools import Registry, Tool, object_schema


def measured(reply, prompt=10, completion=5):
    return dict(reply, usage={"prompt_tokens": prompt, "completion_tokens": completion,
                              "total_tokens": prompt + completion})


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions(":memory:")
        self.registry = Registry()
        self.effects = []
        self.registry.register(Tool("inspect", "inspect", object_schema(), "read",
                                    lambda a, c: self.effects.append(1)))

    def tearDown(self):
        self.store.close()

    def run_model(self, replies, budget=None):
        model = ScriptedModel(replies)
        result = Agent(model, self.registry, self.store, Skills(),
                       limits=Limits(max_total_tokens=budget)).run("Inspect")
        return result, model

    def test_accumulation_and_usage_not_sent_as_assistant_metadata(self):
        result, model = self.run_model([measured(call("a", "inspect", {})), measured({"content": "Done"})], 40)
        self.assertEqual(result["usage"]["total_tokens"], 30)
        self.assertTrue(result["usage"]["complete"])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(all("usage" not in m for m in model.requests[-1]["messages"]))
        saved = self.store.events(result["session_id"])[-1]["data"]["usage"]
        self.assertEqual(saved, result["usage"])

    def test_budget_boundary_blocks_tools_and_further_calls(self):
        result, model = self.run_model([measured(call("a", "inspect", {}))], 15)
        self.assertEqual(result["status"], "halted")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.effects, [])
        self.assertTrue(result["usage"]["budget_reached"])
        self.assertEqual(result["tool_calls"], 0)

    def test_final_answer_retained_if_response_exceeds_budget(self):
        result, _ = self.run_model([measured({"content": "Done"})], 1)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["usage"]["budget_reached"])
        self.assertEqual(result["answer"], "Done")

    def test_missing_usage_is_unknown_not_zero(self):
        result, _ = self.run_model([{"content": "Done"}])
        self.assertFalse(result["usage"]["complete"])
        self.assertEqual(result["status"], "completed")
        result, _ = self.run_model([call("a", "inspect", {})], 100)
        self.assertEqual(result["status"], "halted")
        self.assertEqual(self.effects, [])

    def test_invalid_usage_counters(self):
        for raw in (None, {}, {"prompt_tokens": True, "completion_tokens": 1, "total_tokens": 2},
                    {"prompt_tokens": -1, "completion_tokens": 2, "total_tokens": 1},
                    {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 9}):
            self.assertIsNone(token_usage(raw))
        with self.assertRaises(ValueError):
            Limits(max_total_tokens=True)

    def test_provider_only_retains_aggregate_usage(self):
        payload = {"choices": [{"message": {"content": "Done", "reasoning_content": "discard"}}],
                   "usage": dict(measured({})["usage"], unknown_field="discard")}
        with patch("options_harness.agent.provider.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            reply = OpenAICompatible("test").complete([], [])
        self.assertEqual(reply["usage"], measured({})["usage"])
        self.assertNotIn("discard", str(reply))

    def test_provider_failure_marks_attempt_unaccounted(self):
        with patch.object(ScriptedModel, "complete", side_effect=ProviderError("unavailable")):
            result, _ = self.run_model([])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["model_requests"], 1)
        self.assertFalse(result["usage"]["complete"])

    def test_task_definition_preserves_per_run_budget(self):
        task = Tasks(self.store).enqueue("Inspect", {"provider": "demo"}, limits={"max_total_tokens": 250})
        self.assertEqual(task["definition"]["limits"]["max_total_tokens"], 250)
