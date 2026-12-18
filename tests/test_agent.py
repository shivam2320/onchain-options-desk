import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from options_harness.agent.analytics import option_price, expiry_payoff
from options_harness.agent.builtin import build_registry
from options_harness.agent.demo import DemoModel, ScriptedModel, call
from options_harness.agent.evals import run_evals
from options_harness.agent.provider import OpenAICompatible, ProviderError
from options_harness.agent.runtime import Agent, Limits
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.agent.tools import Registry, Tool, object_schema
from options_harness.cli import main


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions(":memory:")
        self.skills = Skills()
        self.registry = build_registry(self.skills)

    def tearDown(self):
        self.sessions.close()

    def run_model(self, model, **kwargs):
        return Agent(model, self.registry, self.sessions, self.skills, **kwargs).run("Test task")

    def test_real_loop_and_evidence(self):
        result = self.run_model(DemoModel())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["tool_calls"], 2)
        self.assertIn("theoretical", result["answer"])
        turns = self.sessions.turns(result["session_id"])
        self.assertEqual([m["role"] for m in turns[0]["messages"]],
                         ["user", "assistant", "tool", "assistant", "tool", "assistant"])
        evidence = json.loads(turns[0]["messages"][4]["content"])
        self.assertTrue(evidence["ok"])
        self.assertIn("Black-Scholes", evidence["data"]["model"])
        artifact = self.sessions.read_artifact(result["session_id"], evidence["artifact_id"])
        self.assertEqual(artifact["tool"], "option_price")

    def test_permission_boundary_prevents_handler_execution(self):
        mutations = []
        self.registry.register(Tool("mutate", "Test", object_schema(), "paper",
                                    lambda args, ctx: mutations.append(1)))
        model = ScriptedModel([call("a", "mutate", {}), {"content": "Denied"}])
        result = self.run_model(model)
        self.assertFalse(mutations)
        self.assertNotIn("mutate", [s["function"]["name"] for s in model.requests[0]["tools"]])
        events = self.sessions.events(result["session_id"])
        self.assertTrue(any(e["data"].get("error") == "permission_denied" for e in events))

    def test_invalid_arguments_do_not_reach_handler(self):
        effects = []
        self.registry.register(Tool("strict", "Test", object_schema(), "read",
                                    lambda args, ctx: effects.append(1)))
        result = self.run_model(ScriptedModel([call("a", "strict", {"extra": True}),
                                               {"content": "Invalid"}]))
        self.assertFalse(effects)
        self.assertTrue(any(e["data"].get("error") == "invalid_arguments"
                            for e in self.sessions.events(result["session_id"])))

    def test_malformed_json_and_unknown_tool_have_results(self):
        malformed = call("bad", "option_price", {})
        malformed["tool_calls"][0]["function"]["arguments"] = '{"spot":NaN}'
        model = ScriptedModel([malformed, call("unknown", "not_a_tool", {}),
                               {"content": "Missing capability"}])
        result = self.run_model(model)
        errors = [e["data"].get("error") for e in self.sessions.events(result["session_id"])]
        self.assertIn("invalid_arguments", errors)
        self.assertIn("unknown_tool", errors)

    def test_duplicate_call_ids_fail_before_dispatch(self):
        reply = call("same", "load_skill", {"name": "options-analysis"})
        reply["tool_calls"] *= 2
        result = self.run_model(ScriptedModel([reply]))
        self.assertEqual(result["status"], "failed")
        self.assertFalse(any(e["kind"] == "tool_started" for e in self.sessions.events(result["session_id"])))

    def test_tool_budget_never_executes_excess_calls(self):
        reply = call("a", "load_skill", {"name": "options-analysis"})
        reply["tool_calls"] += call("b", "paper_example", {})["tool_calls"]
        result = self.run_model(ScriptedModel([reply]), mode="paper", limits=Limits(max_tool_calls=1))
        self.assertEqual(result["status"], "halted")
        started = [e["data"]["name"] for e in self.sessions.events(result["session_id"])
                   if e["kind"] == "tool_started"]
        self.assertEqual(started, ["load_skill"])
        messages = self.sessions.turns(result["session_id"])[0]["messages"]
        self.assertEqual(len([m for m in messages if m["role"] == "tool"]), 2)

    def test_repetition_halts_remaining_batch(self):
        effects = []
        self.registry.register(Tool("effect", "Test", object_schema(), "paper",
                                    lambda args, ctx: effects.append(1)))
        repeated = call("c", "load_skill", {"name": "options-analysis"})
        repeated["tool_calls"] += call("d", "effect", {})["tool_calls"]
        model = ScriptedModel([
            call("a", "load_skill", {"name": "options-analysis"}),
            call("b", "load_skill", {"name": "options-analysis"}), repeated,
        ])
        result = self.run_model(model, mode="paper")
        self.assertEqual(result["status"], "halted")
        self.assertFalse(effects)

    def test_step_budget(self):
        result = self.run_model(ScriptedModel([
            call("a", "load_skill", {"name": "options-analysis"}),
        ]), limits=Limits(max_steps=1))
        self.assertEqual(result["status"], "halted")
        self.assertIn("step budget", result["answer"])

    def test_artifacts_are_session_scoped(self):
        first = self.sessions.create("First")
        second = self.sessions.create("Second")
        artifact, _ = self.sessions.artifact(first, "test", {"private": "evidence"})
        with self.assertRaisesRegex(ValueError, "not found"):
            self.sessions.read_artifact(second, artifact)

    def test_large_outputs_reference_complete_artifact(self):
        self.registry.register(Tool("large", "Test", object_schema(), "read",
                                    lambda args, ctx: {"text": "x" * 20000}))
        model = ScriptedModel([call("a", "large", {}), {"content": "Saved"}])
        result = self.run_model(model)
        tool_message = model.requests[1]["messages"][-1]
        visible = json.loads(tool_message["content"])
        self.assertTrue(visible["truncated"])
        self.assertLess(len(tool_message["content"]), 6000)
        full = self.sessions.read_artifact(result["session_id"], visible["artifact_id"], 18000, 4000)
        self.assertGreater(full["total_characters"], 20000)
        self.assertIsNone(full["next_offset"])

    def test_context_prunes_whole_turns(self):
        model = ScriptedModel([{"content": "first answer"}, {"content": "second answer"}])
        probe = Agent(model, self.registry, self.sessions, self.skills)
        empty_context, _ = probe.context([], [])
        overhead = len(json.dumps(empty_context)) + len(json.dumps(self.registry.specs("read")))
        agent = Agent(model, self.registry, self.sessions, self.skills,
                      limits=Limits(max_context_chars=overhead + 15000))
        first = agent.run("x" * 10000)
        self.assertEqual(first["status"], "completed")
        second = agent.run("y" * 10000, first["session_id"])
        self.assertEqual(second["status"], "completed")
        request = model.requests[-1]["messages"]
        self.assertEqual([m["role"] for m in request], ["system", "user"])
        self.assertEqual(len(self.sessions.turns(first["session_id"])), 2)

    def test_interrupted_turn_not_retried(self):
        session = self.sessions.create("Interrupted")
        old = self.sessions.start_turn(session, "Old task", {})
        self.sessions.event(session, old, "tool_started", {"name": "external_effect"})
        model = ScriptedModel([{"content": "New answer"}])
        result = Agent(model, self.registry, self.sessions, self.skills).run("New task", session)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.sessions.turns(session)[0]["status"], "interrupted")
        self.assertFalse(any(e["kind"] == "tool_finished" for e in self.sessions.events(session)))

    def test_persist_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.sqlite"
            store = Sessions(path)
            result = Agent(DemoModel(), self.registry, store, self.skills).run("First question")
            store.close()
            store = Sessions(path)
            try:
                model = ScriptedModel([{"content": "Follow-up"}])
                Agent(model, self.registry, store, self.skills).run("Continue", result["session_id"])
                self.assertEqual(len(store.turns(result["session_id"])), 2)
                self.assertTrue(any(m.get("tool_calls") for m in model.requests[0]["messages"]))
            finally:
                store.close()

    def test_database_run_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.sqlite"
            first, second = Sessions(path), Sessions(path)
            try:
                with first.lock():
                    with self.assertRaisesRegex(ValueError, "Another agent"):
                        with second.lock():
                            pass
            finally:
                first.close()
                second.close()

    def test_provider_failure_recorded(self):
        class Failed:
            name = "failed-provider"
            def complete(self, messages, tools):
                raise ProviderError("Model endpoint returned HTTP 429")
        result = self.run_model(Failed())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.sessions.turns(result["session_id"])[0]["status"], "failed")

    def test_deterministic_evaluations(self):
        result = run_evals()
        self.assertEqual(result["passed"], result["total"])

    def test_cli_agent_demo(self):
        with tempfile.TemporaryDirectory() as directory:
            output = io.StringIO()
            with patch("sys.stdout", output):
                code = main(["agent", "demo", "--db", str(Path(directory) / "agent.sqlite"), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["status"], "completed")


class AnalyticsTests(unittest.TestCase):
    def test_put_call_parity_and_delta_finite_difference(self):
        args = {"kind": "C", "spot": "3000", "strike": "3100", "days": "30",
                "volatility": "0.60", "rate": "0.04"}
        call_price = option_price(args)
        put_price = option_price(dict(args, kind="P"))
        parity = 3000 - 3100 * math.exp(-0.04 * 30 / 365)
        self.assertAlmostEqual(call_price["premium"] - put_price["premium"], parity, places=8)
        plus = option_price(dict(args, spot="3000.01"))["premium"]
        minus = option_price(dict(args, spot="2999.99"))["premium"]
        self.assertAlmostEqual((plus - minus) / 0.02, call_price["delta"], places=7)

    def test_greek_units(self):
        args = {"kind": "C", "spot": "3000", "strike": "3000", "days": "30", "volatility": "0.60"}
        result = option_price(args)
        plus = option_price(dict(args, volatility="0.60001"))["premium"]
        minus = option_price(dict(args, volatility="0.59999"))["premium"]
        self.assertAlmostEqual((plus - minus) / 0.00002 / 100,
                               result["vega_per_vol_point"], places=6)

    def test_put_spread_scenarios_decimal(self):
        result = expiry_payoff({
            "legs": [
                {"kind": "P", "strike": "3000", "premium": "100", "quantity": "1"},
                {"kind": "P", "strike": "2600", "premium": "30", "quantity": "-1"},
            ],
            "spots": ["2000", "2600", "3000", "3500"], "fees": "0",
        })
        self.assertEqual([r["pnl_after_fees"] for r in result["scenarios"]], ["330", "330", "-70", "-70"])

    def test_invalid_pricing_inputs(self):
        args = {"kind": "C", "spot": "3000", "strike": "3000", "days": "30", "volatility": "0.60"}
        for update in ({"days": "0"}, {"volatility": "NaN"}, {"spot": "-1"}, {"rate": "100"}):
            with self.assertRaises(ValueError):
                option_price(dict(args, **update))


class ProviderTests(unittest.TestCase):
    def test_transport_and_reasoning_fields_not_persisted(self):
        response = {"choices": [{"message": {
            "role": "assistant", "content": "Public answer", "reasoning_content": "private field",
        }, "finish_reason": "stop"}]}
        buffer = io.BytesIO(json.dumps(response).encode())
        with patch("options_harness.agent.provider.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = buffer
            provider = OpenAICompatible("test-model", "https://example.com/v1", "secret")
            result = provider.complete([{"role": "user", "content": "Hello"}], [])
            request = opener.return_value.open.call_args[0][0]
            self.assertEqual(request.full_url, "https://example.com/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer secret")
            self.assertEqual(json.loads(request.data)["model"], "test-model")
        self.assertEqual(result["content"], "Public answer")
        self.assertNotIn("reasoning_content", result)

    def test_http_failure_does_not_expose_body(self):
        with patch("options_harness.agent.provider.build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError(
                "https://example.com", 401, "secret error body", {}, None)
            with self.assertRaisesRegex(ProviderError, "^Model endpoint returned HTTP 401$"):
                OpenAICompatible("test", "https://example.com").complete([], [])

    def test_nonlocal_plain_http_rejected(self):
        with self.assertRaises(ValueError):
            OpenAICompatible("test", "http://example.com")
        self.assertEqual(OpenAICompatible("test", "http://localhost:8000/v1").name, "test")

    def test_provider_incomplete_answer_not_marked_completed(self):
        response = {"choices": [{"message": {"content": "Partial"}, "finish_reason": "length"}]}
        with patch("options_harness.agent.provider.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = io.BytesIO(json.dumps(response).encode())
            with self.assertRaisesRegex(ProviderError, "incomplete"):
                OpenAICompatible("test", "https://example.com").complete([], [])


if __name__ == "__main__":
    unittest.main()
