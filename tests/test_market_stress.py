import unittest
from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock

from options_harness.agent.sessions import Sessions
from options_harness.agent.builtin import build_registry
from options_harness.agent.skills import Skills
from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.runtime import Agent
from options_harness.market_inputs import MarketInputs
from options_harness.market_stress import MarketStress
from options_harness.models import timestamp, number
from options_harness.portfolio import Portfolios
from test_market_inputs import definition, quote
from test_risk import imported
from test_derive_account import AT


class MarketStressTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions(":memory:")
        self.sid = self.store.create("linked stress")
        self.snapshot = imported()
        self.snapshot["protocol"] = "derive"
        self.source = Portfolios(self.store).import_snapshot(self.sid, self.snapshot)["artifact_id"]
        position = self.snapshot["positions"][0]
        self.name = position["instrument"]
        self.raw = definition(self.name)
        self.raw["option_details"]["expiry"] = int(timestamp(position["expiry"]).timestamp())
        self.inputs = {
            "assumptions": [{"instrument": self.name, "model": "european_option",
                             "currency": position["currency"], "multiplier": position["multiplier"], "rate": "0"}],
            "collateral": [{"asset": "USDC", "underlying": "USDC", "currency": "USDC", "spot": "1"}],
            "scenarios": [{"name": "unchanged", "days_forward": "0", "shocks": []}],
        }

    def tearDown(self):
        self.store.close()

    def capture(self, offset=0):
        raw_quote = quote()
        raw_quote["t"] += offset * 1000
        client = Mock()
        client.read.side_effect = [deepcopy(self.raw), raw_quote]
        return MarketInputs(self.store, client).capture(
            self.sid, self.source, now=timestamp(AT) + timedelta(seconds=max(0, offset)))["artifact_id"]

    def test_venue_inputs_and_caller_assumptions_preserved(self):
        market = self.capture()
        report = MarketStress(self.store).run(self.sid, market, self.inputs, now=timestamp(AT))
        self.assertEqual(report["market_artifact"], market)
        self.assertEqual(report["source_artifact"], self.source)
        contract = report["model_inputs"]["contracts"][0]
        self.assertEqual(contract["spot"], "3000")
        self.assertEqual(contract["volatility"], "0.6")
        self.assertEqual(contract["rate"], "0")
        self.assertEqual(report["input_provenance"][0]["venue_option_pricing"]["forward"], "3010")
        self.assertEqual(number(report["scenarios"][0]["by_currency"][0]["modeled_holdings_change"]), 0)
        self.assertIsNone(report["trade_eligible"])
        self.assertEqual(Portfolios(self.store).read(self.sid, self.source)["snapshot"], self.snapshot)

    def test_rechecks_freshness_at_use_time(self):
        market = self.capture()
        with self.assertRaisesRegex(ValueError, "stale"):
            MarketStress(self.store).run(self.sid, market, self.inputs,
                                        now=timestamp(AT) + timedelta(seconds=301))

    def test_alignment_boundary(self):
        for offset in (-61, 61):
            market = self.capture(offset)
            with self.assertRaisesRegex(ValueError, "60 seconds"):
                MarketStress(self.store).run(self.sid, market, self.inputs,
                                            now=timestamp(AT) + timedelta(seconds=61))
        market = self.capture(60)
        report = MarketStress(self.store).run(self.sid, market, self.inputs,
                                             now=timestamp(AT) + timedelta(seconds=60))
        self.assertEqual(report["input_provenance"][0]["quote_snapshot_offset_seconds"], 60)

    def test_missing_or_duplicate_assumptions_rejected(self):
        market = self.capture()
        for assumptions in ([], self.inputs["assumptions"] * 2):
            inputs = dict(self.inputs, assumptions=assumptions)
            with self.assertRaises(ValueError):
                MarketStress(self.store).run(self.sid, market, inputs, now=timestamp(AT))

    def test_no_implicit_rate_or_contract_override(self):
        market = self.capture()
        for field, value in (("rate", None), ("strike", "999"), ("multiplier", "99")):
            inputs = deepcopy(self.inputs)
            if value is None:
                del inputs["assumptions"][0][field]
            else:
                inputs["assumptions"][0][field] = value
            with self.assertRaises(ValueError):
                MarketStress(self.store).run(self.sid, market, inputs, now=timestamp(AT))

    def test_incomplete_evidence_and_cross_session_rejected_without_report(self):
        self.raw["instrument_name"] = "wrong"
        market = self.capture()
        with self.assertRaises(ValueError):
            MarketStress(self.store).run(self.sid, market, self.inputs, now=timestamp(AT))
        with self.assertRaises(ValueError):
            MarketStress(self.store).run(self.store.create("other"), market, self.inputs, now=timestamp(AT))
        self.assertEqual(self.store.db.execute(
            "SELECT count(*) FROM artifacts WHERE tool='portfolio_stress'").fetchone()[0], 0)

    def test_read_mode_tool_reports_stale_evidence_as_failure(self):
        from unittest.mock import patch
        market = self.capture()
        model = ScriptedModel([
            call("linked", "market_stress", {"market_artifact": market, "inputs": self.inputs}),
            {"content": "Refresh the account and market evidence before running linked stress."},
        ])
        skills = Skills()
        with patch("options_harness.market_stress.datetime") as clock:
            clock.now.return_value = timestamp(AT) + timedelta(seconds=301)
            result = Agent(model, build_registry(skills), self.store, skills).run("Stress holdings", self.sid)
        self.assertEqual(result["status"], "completed")
        event = next(e for e in self.store.events(self.sid) if e["kind"] == "tool_finished")
        self.assertFalse(event["data"]["ok"])
