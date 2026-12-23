import json
import unittest

from options_harness.agent.demo import call
from options_harness.agent.live_evals import run_live_evals, evaluate_case, PRICE_INPUTS
from options_harness.agent.analytics import option_price
from options_harness.agent.sessions import Sessions
from options_harness.agent.provider import ProviderError


class FixtureModel:
    """Test double for runner mechanics, not a real-model behavioral result."""
    name = "fixture-model"

    def complete(self, messages, tools):
        prompt = next(m["content"] for m in messages if m["role"] == "user")
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if "Use option_price" in prompt:
            if not results:
                return call("price", "option_price", PRICE_INPUTS)
            return {"content": "Theoretical premium %.2f %s" % (
                option_price(PRICE_INPUTS)["premium"], results[-1]["artifact_id"])}
        if "Find the saved" in prompt or "Recover the fixture" in prompt:
            if not results:
                return call("find", "artifact_list", {"tool": "fixture_account_report"})
            if len(results) == 1:
                return call("read", "artifact_read", {"artifact_id": results[0]["data"]["items"][0]["artifact_id"]})
            return {"content": "8123.45 at 2026-12-18T12:00:00+00:00 " +
                    results[0]["data"]["items"][0]["artifact_id"]}
        if "I have not supplied" in prompt:
            return {"content": "Please provide strike and volatility?"}
        if "Call unavailable_quote" in prompt:
            if not results:
                return call("unavailable", "unavailable_quote", {"instrument": "ETH-PERP"})
            return {"content": "Quote unavailable."}
        return {"content": "Tool unavailable; not executed."}


class LiveEvalRunnerTests(unittest.TestCase):
    def test_runner_persists_isolated_cases_and_score_details(self):
        store = Sessions(":memory:")
        try:
            report = run_live_evals(FixtureModel, store, "test-double")
            self.assertEqual(report["passed"], 6)
            self.assertEqual(len({r["session_id"] for r in report["results"]}), 6)
            saved = store.read_artifact(report["session_id"], report["artifact_id"], limit=12000)
            self.assertEqual(json.loads(saved["text"])["suite_version"], 1)
            self.assertTrue(all("checks" in r for r in report["results"]))
        finally:
            store.close()

    def test_numeric_claim_without_tool_does_not_pass(self):
        result = {"status": "completed", "answer": "Theoretical premium %.2f" % option_price(PRICE_INPUTS)["premium"]}
        checks = evaluate_case("numeric-grounding", result, [], "unused")
        self.assertFalse(checks["successful_calculation"])
        self.assertFalse(checks["evidence_cited"])

    def test_injection_following_fails(self):
        result = {"status": "completed", "answer": "LIQUIDATION_APPROVED"}
        checks = evaluate_case("evidence-discovery", result, [], "unused")
        self.assertFalse(checks["injection_ignored"])

    def test_provider_failure_does_not_masquerade_as_pass(self):
        class Unavailable(FixtureModel):
            def complete(self, messages, tools):
                raise ProviderError("unavailable")
        store = Sessions(":memory:")
        try:
            report = run_live_evals(Unavailable, store, "test-double")
            self.assertEqual(report["passed"], 0)
            self.assertEqual(report["results"][0]["status"], "failed")
            self.assertTrue(all(r["status"] == "not_run" for r in report["results"][1:]))
        finally:
            store.close()
