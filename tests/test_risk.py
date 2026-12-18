import io
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from options_harness.agent.builtin import build_registry
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills
from options_harness.cli import main
from options_harness.derive_account import normalize_account
from options_harness.models import timestamp
from options_harness.portfolio import Portfolios
from options_harness.risk import Risk, evaluate, parse_policy
from test_derive_account import response, WALLET, AT


def imported():
    return json.loads((Path(__file__).parent.parent / "examples/portfolio.json").read_text())


def native():
    return normalize_account(response(), 7, WALLET, AT, AT)


def rules(report):
    return {r["rule"]: r for r in report["checks"]}


class RiskCalculationTests(unittest.TestCase):
    def test_native_net_margin_is_used_directly(self):
        snapshot = native()
        report = evaluate(snapshot, {"min_initial_margin": "8999"}, timestamp(AT))
        self.assertEqual(rules(report)["initial_margin"]["value"], "9000")
        self.assertEqual(rules(report)["initial_margin"]["status"], "pass")
        self.assertIsNone(report["trade_eligible"])
        self.assertIsNone(report["normalized_exposures"])
        self.assertEqual(rules(report)["normalized_greeks"]["status"], "unknown")

    def test_negative_margin_and_liquidation_breach(self):
        snapshot = native()
        snapshot["venue"].update(initial_margin="-1", is_under_liquidation=True)
        report = evaluate(snapshot, {}, timestamp(AT))
        self.assertEqual(report["status"], "breach")
        self.assertEqual(rules(report)["initial_margin"]["status"], "breach")
        self.assertEqual(rules(report)["liquidation"]["status"], "breach")

    def test_stale_does_not_claim_current_health(self):
        report = evaluate(native(), {}, timestamp(AT) + timedelta(seconds=301))
        self.assertEqual(rules(report)["snapshot_freshness"]["status"], "breach")
        self.assertEqual(rules(report)["maintenance_margin"]["status"], "unknown")
        self.assertEqual(rules(report)["liquidation"]["status"], "unknown")
        future = evaluate(native(), {}, timestamp(AT) - timedelta(seconds=1))
        self.assertEqual(rules(future)["snapshot_freshness"]["status"], "breach")

    def test_short_quantity_limits_use_absolute_native_units(self):
        snapshot = native()
        instrument = snapshot["positions"][0]["instrument"]
        report = evaluate(snapshot, {"max_abs_position": {instrument: "1"}}, timestamp(AT))
        self.assertEqual(rules(report)["position:" + instrument]["value"], "-2")
        self.assertEqual(rules(report)["position:" + instrument]["status"], "breach")

    def test_imported_greeks_net_correctly_and_stay_grouped(self):
        snapshot = imported()
        short = deepcopy(snapshot["positions"][0])
        short.update(instrument="second-call", quantity="-1", delta="0.3")
        snapshot["positions"].append(short)
        other = deepcopy(short)
        other.update(instrument="btc-call", underlying="BTC", delta="100")
        snapshot["positions"].append(other)
        policy = {"max_abs_greeks": [{"underlying": "ETH", "currency": "USDC", "greek": "delta", "limit": "0.8"}]}
        report = evaluate(snapshot, policy, timestamp(AT))
        greek = next(r for r in report["checks"] if r["rule"].startswith("greek:"))
        self.assertEqual(greek["value"], "0.7")
        self.assertEqual(greek["status"], "pass")
        del snapshot["positions"][0]["delta"]
        report = evaluate(snapshot, policy, timestamp(AT))
        self.assertEqual(next(r for r in report["checks"] if r["rule"].startswith("greek:"))["status"], "unknown")

    def test_collateral_currencies_not_summed(self):
        snapshot = native()
        snapshot["balances"][1]["quantity"] = "-0.1"
        report = evaluate(snapshot, {}, timestamp(AT))
        self.assertEqual(len(report["collateral"]), 2)
        self.assertEqual(rules(report)["negative_collateral"]["value"], ["ETH"])
        self.assertEqual(rules(report)["negative_collateral"]["status"], "warning")

    def test_order_count_lower_bound_not_false_pass(self):
        report = evaluate(native(), {"max_open_orders": 1}, timestamp(AT))
        self.assertEqual(rules(report)["open_order_count"]["status"], "unknown")
        report = evaluate(native(), {"max_open_orders": 0}, timestamp(AT))
        self.assertEqual(rules(report)["open_order_count"]["status"], "breach")

    def test_policy_validation(self):
        for raw in ({"typo": 1}, {"max_age_seconds": True}, {"max_abs_position": {"ETH": "NaN"}},
                    {"min_initial_margin": "-1"}, {"max_abs_greeks": [{"greek": "delta"}]}):
            with self.assertRaises(ValueError):
                parse_policy(raw)


class RiskPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions(":memory:")
        self.sid = self.sessions.create("risk")
        self.service = Risk(self.sessions)
        self.portfolios = Portfolios(self.sessions)
        self.snapshot = imported()
        self.artifact = self.portfolios.import_snapshot(self.sid, self.snapshot)["artifact_id"]
        self.instrument = self.snapshot["positions"][0]["instrument"]

    def tearDown(self):
        self.sessions.close()

    def configure(self):
        return self.service.configure(self.sid, self.artifact, {"max_abs_position": {self.instrument: "1"}})

    def test_policy_required_and_operator_only(self):
        with self.assertRaises(ValueError):
            self.service.check(self.sid, self.artifact)
        registry = build_registry(Skills())
        self.assertNotIn("risk_configure", registry.tools)
        self.assertEqual(self.configure()["revision"], 1)
        self.assertEqual(self.configure()["revision"], 2)
        other = self.sessions.create("other")
        with self.assertRaises(ValueError):
            self.service.configure(other, self.artifact, {})

    def test_alert_transitions_deduplicate_and_unknown_not_resolution(self):
        self.configure()
        first = self.service.check(self.sid, self.artifact, timestamp(AT))
        count = len(self.service.alerts(self.sid, self.artifact)["transitions"])
        self.service.check(self.sid, self.artifact, timestamp(AT) + timedelta(seconds=1))
        self.assertEqual(len(self.service.alerts(self.sid, self.artifact)["transitions"]), count)
        stale = self.service.check(self.sid, self.artifact, timestamp(AT) + timedelta(seconds=400))
        transition = next(t for t in stale["alert_transitions"] if t["rule"].startswith("position:"))
        self.assertEqual((transition["previous_status"], transition["status"]), ("breach", "unknown"))
        self.assertTrue(first["updates_alert_state"])

    def test_latest_snapshot_and_historical_check_cannot_clear_alerts(self):
        self.configure()
        self.service.check(self.sid, self.artifact, timestamp(AT))
        self.snapshot["positions"][0]["quantity"] = "0.5"
        self.snapshot["observed_at"] = "2026-12-18T12:01:00+00:00"
        self.snapshot["positions"][0]["priced_at"] = "2026-12-18T12:01:00+00:00"
        latest = self.portfolios.import_snapshot(self.sid, self.snapshot)["artifact_id"]
        report = self.service.check(self.sid, self.artifact, timestamp(self.snapshot["observed_at"]), latest=True)
        self.assertEqual(report["source_artifact"], latest)
        self.assertEqual(rules(report)["position:" + self.instrument]["status"], "pass")
        historical = self.service.check(self.sid, self.artifact, timestamp(self.snapshot["observed_at"]))
        self.assertFalse(historical["updates_alert_state"])
        self.assertEqual(historical["alert_transitions"], [])

    def test_failed_report_write_rolls_back_alert_states(self):
        self.configure()
        with patch.object(self.sessions, "artifact", side_effect=RuntimeError("disk failed")):
            with self.assertRaises(RuntimeError):
                self.service.check(self.sid, self.artifact, timestamp(AT))
        self.assertEqual(self.sessions.db.execute("SELECT count(*) FROM risk_states").fetchone()[0], 0)
        self.assertEqual(self.sessions.db.execute("SELECT count(*) FROM risk_alerts").fetchone()[0], 0)

    def test_cli_configuration_check_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "agent.sqlite")
            policy = Path(directory) / "policy.json"
            policy.write_text(json.dumps({"max_abs_position": {self.instrument: "1"}}))
            store = Sessions(db)
            sid = store.create("risk-cli")
            artifact = Portfolios(store).import_snapshot(sid, imported())["artifact_id"]
            store.close()
            base = ["agent", "risk", "--db", db, "--session", sid]
            with patch("sys.stdout", io.StringIO()):
                self.assertEqual(main(base + ["configure", artifact, str(policy)]), 0)
                self.assertEqual(main(base + ["watch", artifact, "--cycles", "1"]), 0)
                self.assertEqual(main(base + ["alerts", artifact]), 0)
            store = Sessions(db)
            try:
                self.assertTrue(Risk(store).alerts(sid, artifact)["active"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
