import io
import itertools
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from options_harness.agent.builtin import build_registry
from options_harness.agent.demo import ScriptedModel, call
from options_harness.agent.runtime import Agent
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.cli import main
from options_harness.models import timestamp
from options_harness.order_risk import OrderRisk, project_orders, validate_proposals
from options_harness.portfolio import Portfolios
from options_harness.risk import evaluate, Risk
from test_risk import imported, native, rules
from test_derive_account import AT


class OrderScenarioTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = imported()
        self.instrument = self.snapshot["positions"][0]["instrument"]
        self.snapshot["open_orders"] = [
            {"id": "buy", "instrument": self.instrument, "side": "buy", "remaining": "3", "limit_price": "100"},
            {"id": "sell", "instrument": self.instrument, "side": "sell", "remaining": "4", "limit_price": "101"},
        ]

    def project(self, **kwargs):
        return project_orders(self.snapshot, now=timestamp(AT), **kwargs)

    def test_opposing_orders_do_not_net_away_risk(self):
        row = self.project()["instruments"][0]
        self.assertEqual(row["current_quantity"], "2")
        self.assertEqual(row["buy_fills_only"], "5")
        self.assertEqual(row["sell_fills_only"], "-2")
        self.assertEqual(row["all_known_orders_fill"], "1")
        self.assertEqual(row["known_order_worst_abs"], "5")
        self.assertTrue(row["complete_bound"])

    def test_sampled_partial_fills_stay_within_envelope(self):
        for current in ("-10", "-1", "0.1", "2", "10"):
            self.snapshot["positions"][0]["quantity"] = current
            row = self.project()["instruments"][0]
            lower, upper = Decimal(row["sell_fills_only"]), Decimal(row["buy_fills_only"])
            values = []
            for buy_fraction, sell_fraction in itertools.product(
                [Decimal("0"), Decimal("0.25"), Decimal("0.5"), Decimal("1")], repeat=2
            ):
                value = Decimal(current) + 3 * buy_fraction - 4 * sell_fraction
                self.assertLessEqual(lower, value)
                self.assertLessEqual(value, upper)
                values.append(abs(value))
            self.assertEqual(max(values), Decimal(row["known_order_worst_abs"]))

    def test_proposed_hedge_does_not_assume_fill(self):
        self.snapshot["open_orders"] = []
        proposal = [{"instrument": self.instrument, "side": "sell", "quantity": "2"}]
        row = self.project(proposals=proposal)["instruments"][0]
        self.assertEqual(row["all_known_orders_fill"], "0")
        self.assertEqual(row["known_order_worst_abs"], "2")
        self.assertEqual(row["incremental_worst_abs"], "0")

    def test_pending_remaining_is_not_original_order_quantity(self):
        snapshot = native()
        row = next(r for r in project_orders(snapshot, now=timestamp(AT))["instruments"]
                   if r["instrument"] == "ETH-PERP")
        self.assertEqual(row["pending_buy"], "1.5")
        self.assertEqual(row["buy_fills_only"], "2.5")
        self.assertFalse(row["complete_bound"])

    def test_different_instruments_stay_separate_and_cash_is_unknown(self):
        proposal = [{"instrument": "BTC-PERP", "side": "buy", "quantity": "0.1"}]
        result = self.project(proposals=proposal)
        row = next(r for r in result["instruments"] if r["instrument"] == "BTC-PERP")
        self.assertEqual(row["known_order_worst_abs"], "0.1")
        self.assertIsNone(result["margin_impact"])
        self.assertIsNone(result["trade_eligible"])

    def test_partial_snapshot_does_not_invent_zero_holdings(self):
        self.snapshot["complete"] = False
        proposal = [{"instrument": "BTC-PERP", "side": "buy", "quantity": "1"}]
        row = next(r for r in self.project(proposals=proposal)["instruments"] if r["instrument"] == "BTC-PERP")
        self.assertIsNone(row["current_quantity"])
        self.assertIsNone(row["known_order_worst_abs"])
        self.assertFalse(row["baseline_usable"])

    def test_stale_and_expired_cannot_pass(self):
        result = project_orders(self.snapshot, now=timestamp(AT) + timedelta(seconds=301))
        self.assertFalse(result["instruments"][0]["complete_bound"])
        self.snapshot["positions"][0]["expiry"] = "2026-12-18T11:00:00+00:00"
        self.assertFalse(self.project()["instruments"][0]["baseline_usable"])

    def test_terminal_orders_ignored_and_unknown_status_visible(self):
        snapshot = native()
        snapshot["open_orders"][0]["status"] = "cancelled"
        result = project_orders(snapshot, now=timestamp(AT))
        self.assertEqual(result["ignored_terminal_order_ids"], ["order-1"])
        row = next(r for r in result["instruments"] if r["instrument"] == "ETH-PERP")
        self.assertEqual(row["pending_buy"], "0")
        snapshot["open_orders"][0]["status"] = "new-unrecognized-status"
        result = project_orders(snapshot, now=timestamp(AT))
        row = next(r for r in result["instruments"] if r["instrument"] == "ETH-PERP")
        self.assertEqual(row["unknown_order_ids"], ["order-1"])

    def test_proposals_reject_execution_fields_and_bad_quantities(self):
        valid = {"instrument": "ETH-PERP", "side": "buy", "quantity": "1"}
        for orders in ([], [dict(valid, quantity="NaN")], [dict(valid, quantity="-1")],
                       [dict(valid, reduce_only=True)], [dict(valid, side="cancel")]):
            with self.assertRaises(ValueError):
                validate_proposals(orders)

    def test_order_aware_limit_breaches_while_held_limit_passes(self):
        report = evaluate(self.snapshot, {
            "max_abs_position": {self.instrument: "3"},
            "max_abs_position_with_orders": {self.instrument: "3"},
        }, timestamp(AT))
        self.assertEqual(rules(report)["position:" + self.instrument]["status"], "pass")
        self.assertEqual(rules(report)["position_with_orders:" + self.instrument]["status"], "breach")

    def test_native_incomplete_coverage_can_breach_but_not_pass(self):
        snapshot = native()
        for limit, status in (("2", "breach"), ("3", "unknown")):
            report = evaluate(snapshot, {"max_abs_position_with_orders": {"ETH-PERP": limit}}, timestamp(AT))
            self.assertEqual(rules(report)["position_with_orders:ETH-PERP"]["status"], status)

    def test_legacy_policy_keeps_held_position_semantics(self):
        report = evaluate(self.snapshot, {"max_abs_position": {self.instrument: "3"}}, timestamp(AT))
        self.assertEqual(rules(report)["position:" + self.instrument]["status"], "pass")
        self.assertFalse(any(key.startswith("position_with_orders:") for key in rules(report)))


class OrderImpactIntegrationTests(unittest.TestCase):
    def test_read_mode_tool_preserves_snapshot_and_risk_alerts(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("impact")
            snapshot = native()
            adapter = type("Adapter", (), {"portfolio": lambda self, account: deepcopy(snapshot)})()
            artifact = Portfolios(store).sync(sid, adapter, 7)["artifact_id"]
            risk = Risk(store)
            risk.configure(sid, artifact, {"max_abs_position_with_orders": {"ETH-PERP": "3"}})
            risk.check(sid, artifact, timestamp(AT))
            previous_alerts = risk.alerts(sid, artifact)
            model = ScriptedModel([call("impact", "order_impact", {
                "artifact_id": artifact, "orders": [{"instrument": "ETH-PERP", "side": "buy", "quantity": "2"}],
            }), {"content": "This scenario is hypothetical and does not authorize a trade."}])
            skills = Skills()
            result = Agent(model, build_registry(skills), store, skills).run("Inspect order impact", sid)
            self.assertEqual(result["status"], "completed")
            evidence = json.loads(model.requests[-1]["messages"][-1]["content"])
            self.assertTrue(evidence["ok"])
            self.assertEqual(evidence["data"]["source"], "hypothetical-order-impact")
            self.assertEqual(Portfolios(store).read(sid, artifact)["snapshot"], snapshot)
            self.assertEqual(risk.alerts(sid, artifact), previous_alerts)
            other = store.create("other")
            with self.assertRaises(ValueError):
                OrderRisk(store).impact(other, artifact, [{"instrument": "ETH-PERP", "side": "buy", "quantity": "1"}])
        finally:
            store.close()

    def test_cli_impact_and_persisted_report(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "account.sqlite")
            orders = Path(directory) / "orders.json"
            orders.write_text(json.dumps([{"instrument": "ETH-PERP", "side": "buy", "quantity": "1"}]))
            store = Sessions(db)
            sid = store.create("impact")
            artifact = Portfolios(store).import_snapshot(sid, imported())["artifact_id"]
            store.close()
            output = io.StringIO()
            with patch("sys.stdout", output):
                code = main(["agent", "risk", "--session", sid, "--db", db, "impact", artifact, str(orders)])
            self.assertEqual(code, 0)
            report = json.loads(output.getvalue())
            self.assertIsNone(report["trade_eligible"])
            store = Sessions(db)
            try:
                self.assertEqual(store.db.execute("SELECT tool FROM artifacts WHERE id=?",
                                                  (report["artifact_id"],)).fetchone()[0], "order_impact")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
