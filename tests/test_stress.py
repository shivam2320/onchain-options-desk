import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from options_harness.agent.builtin import build_registry
from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.runtime import Agent
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.cli import main
from options_harness.models import number, timestamp
from options_harness.portfolio import Portfolios
from options_harness.risk import Risk
from options_harness.stress import Stress, stress
from test_risk import imported, native
from test_derive_account import AT


def spec():
    return json.loads((Path(__file__).parent.parent / "examples/stress-scenarios.json").read_text())


class StressTests(unittest.TestCase):
    def evaluate(self, snapshot=None, inputs=None):
        return stress(snapshot or imported(), inputs or spec(), now=timestamp(AT))

    def test_zero_shock_zero_change_even_if_venue_mark_differs(self):
        snapshot = imported()
        snapshot["positions"][0]["mark"] = "9999"
        report = self.evaluate(snapshot)
        scenario = report["scenarios"][0]
        self.assertEqual(number(scenario["by_currency"][0]["modeled_holdings_change"]), 0)
        self.assertIsNone(report["nav"])
        self.assertIsNone(report["margin_impact"])
        self.assertIsNone(report["trade_eligible"])

    def test_price_volatility_and_time_have_expected_directions(self):
        inputs = spec()
        inputs["scenarios"] = [
            {"name": "spot-up", "days_forward": "0",
             "shocks": [{"underlying": "ETH", "spot_change": "0.1", "iv_change": "0"}]},
            {"name": "iv-up", "days_forward": "0",
             "shocks": [{"underlying": "ETH", "spot_change": "0", "iv_change": "0.1"}]},
            {"name": "time", "days_forward": "1", "shocks": []},
        ]
        result = self.evaluate(inputs=inputs)
        changes = [number(s["by_currency"][0]["modeled_holdings_change"]) for s in result["scenarios"]]
        self.assertGreater(changes[0], 0)
        self.assertGreater(changes[1], 0)
        self.assertLess(changes[2], 0)

    def test_short_position_reverses_model_change(self):
        long = self.evaluate()
        snapshot = imported()
        snapshot["positions"][0]["quantity"] = "-2"
        short = self.evaluate(snapshot)
        for a, b in zip(long["scenarios"], short["scenarios"]):
            self.assertEqual(number(a["by_currency"][0]["covered_model_change"]),
                             -number(b["by_currency"][0]["covered_model_change"]))

    def test_metadata_conflict_rejected_and_v2_requires_assumptions(self):
        inputs = spec()
        inputs["contracts"][0]["strike"] = "3100"
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.evaluate(inputs=inputs)
        with self.assertRaisesRegex(ValueError, "require explicit"):
            self.evaluate(native())

    def test_linear_perp_and_collateral_changes_not_notional_nav(self):
        snapshot = native()
        inputs = {
            "contracts": [{"instrument": "ETH-PERP", "model": "linear_perp", "underlying": "ETH",
                           "currency": "USD", "multiplier": "1", "spot": "2000"}],
            "collateral": [{"asset": "USDC", "underlying": "USDC", "currency": "USD", "spot": "1"},
                           {"asset": "ETH", "underlying": "ETH", "currency": "USD", "spot": "2000"}],
            "scenarios": [{"name": "up", "days_forward": "1",
                           "shocks": [{"underlying": "ETH", "spot_change": "0.1", "iv_change": "0"}]}],
        }
        result = self.evaluate(snapshot, inputs)["scenarios"][0]
        self.assertEqual(number(result["by_currency"][0]["covered_model_change"]), 220)
        self.assertIsNone(result["by_currency"][0]["modeled_holdings_change"])  # option metadata missing
        self.assertFalse(result["modeled_holdings_complete"])
        position = next(c for c in result["contributions"] if c["component"] == "position")
        self.assertEqual(number(position["model_change"]), 200)

    def test_missing_collateral_is_not_treated_as_zero_risk(self):
        inputs = spec()
        inputs["collateral"] = []
        scenario = self.evaluate(inputs=inputs)["scenarios"][0]
        self.assertIsNone(scenario["by_currency"][0]["modeled_holdings_change"])
        self.assertEqual(scenario["missing_inputs"][0]["component"], "collateral")

    def test_currency_groups_remain_separate(self):
        inputs = spec()
        inputs["collateral"][0]["currency"] = "USD"
        result = self.evaluate(inputs=inputs)["scenarios"][1]
        self.assertEqual({g["currency"] for g in result["by_currency"]}, {"USD", "USDC"})

    def test_expiry_proxy_and_already_expired_position(self):
        inputs = spec()
        inputs["scenarios"] = [{"name": "expiry", "days_forward": "30", "shocks": []}]
        result = self.evaluate(inputs=inputs)["scenarios"][0]
        self.assertTrue(result["uses_expiry_proxy"])
        self.assertIn("expiry-payoff-is-not-actual-settlement", result["issues"])
        snapshot = imported()
        snapshot["positions"][0]["expiry"] = AT
        result = self.evaluate(snapshot, inputs)["scenarios"][0]
        self.assertFalse(result["modeled_holdings_complete"])
        self.assertEqual(result["missing_inputs"][0]["reason"], "already-expired-needs-settlement")

    def test_invalid_shocks_fail_without_clamping(self):
        for change in ({"spot_change": "-1", "iv_change": "0"},
                       {"spot_change": "0", "iv_change": "-0.6"},
                       {"spot_change": "NaN", "iv_change": "0"}):
            inputs = spec()
            inputs["scenarios"] = [{"name": "bad", "days_forward": "0",
                                   "shocks": [dict(change, underlying="ETH")]}]
            with self.assertRaises(ValueError):
                self.evaluate(inputs=inputs)

    def test_unknown_contract_and_shock_typos_rejected(self):
        inputs = spec()
        inputs["contracts"][0]["instrument"] = "not-my-instrument"
        with self.assertRaises(ValueError):
            self.evaluate(inputs=inputs)
        inputs = spec()
        inputs["scenarios"][1]["shocks"][0]["underlying"] = "ETTH"
        with self.assertRaises(ValueError):
            self.evaluate(inputs=inputs)

    def test_staleness_and_partial_data_explicit(self):
        snapshot = imported()
        snapshot["complete"] = False
        result = stress(snapshot, spec(), now=timestamp("2026-12-18T13:00:00+00:00"))
        self.assertFalse(result["snapshot_fresh"])
        self.assertIn("stale-or-future-source-snapshot", result["scenarios"][0]["issues"])
        self.assertIsNone(result["scenarios"][0]["by_currency"][0]["modeled_holdings_change"])


class StressIntegrationTests(unittest.TestCase):
    def test_tool_trace_keeps_source_and_does_not_mutate_alerts(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("stress")
            source = Portfolios(store).import_snapshot(sid, imported())["artifact_id"]
            risk = Risk(store)
            risk.configure(sid, source, {})
            risk.check(sid, source, now=timestamp(AT))
            old = risk.alerts(sid, source)
            model = ScriptedModel([
                call("stress", "portfolio_stress", {"artifact_id": source, "spec": spec()}),
                {"content": "These are hypothetical model changes, not account NAV."},
            ])
            skills = Skills()
            result = Agent(model, build_registry(skills), store, skills).run("Stress the account", sid)
            self.assertEqual(result["status"], "completed")
            finished = next(e for e in store.events(sid) if e["kind"] == "tool_finished")
            self.assertTrue(finished["data"]["ok"])
            self.assertEqual(old, risk.alerts(sid, source))
            other = store.create("other")
            with self.assertRaises(ValueError):
                Stress(store).run(other, source, spec())
        finally:
            store.close()

    def test_cli_saves_report(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "agent.sqlite")
            file = Path(directory) / "stress.json"
            file.write_text(json.dumps(spec()))
            store = Sessions(db)
            sid = store.create("stress")
            source = Portfolios(store).import_snapshot(sid, imported())["artifact_id"]
            store.close()
            output = io.StringIO()
            with patch("sys.stdout", output):
                code = main(["agent", "risk", "--db", db, "--session", sid, "stress", source, str(file)])
            self.assertEqual(code, 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["source_artifact"], source)
            store = Sessions(db)
            try:
                self.assertEqual(store.db.execute("SELECT tool FROM artifacts WHERE id=?",
                                                  (report["artifact_id"],)).fetchone()[0], "portfolio_stress")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
