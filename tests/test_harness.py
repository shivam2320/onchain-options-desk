import json
import tempfile
import unittest
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from options_harness.cli import main, report
from options_harness.demo import snapshots
from options_harness.derive import Derive
from options_harness.engine import Engine
from options_harness.models import Intent, Snapshot, timestamp
from options_harness.store import Store
from options_harness.strategy import LongCallConfig, LongCallStrategy


class FixedStrategy:
    name = "test-strategy"

    def __init__(self, intents):
        self.intents = intents

    def decide(self, snapshot, portfolio):
        return self.intents


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.first, self.second = snapshots()
        self.instrument = self.first["quotes"][0]["instrument"]

    def tearDown(self):
        self.store.close()

    def intent(self, side="buy", quantity="2", limit="100"):
        return Intent(self.instrument, side, Decimal(quantity), Decimal(limit), "test")

    def engine(self, intents=None, **kwargs):
        strategy = LongCallStrategy() if intents is None else FixedStrategy(intents)
        return Engine(self.store, strategy, **kwargs)

    def rejection(self):
        return [e["payload"]["reason"] for e in self.store.events() if e["kind"] == "rejected"]

    def test_round_trip_cash_and_net_pnl(self):
        engine = self.engine()
        self.assertEqual(engine.run(self.first, replay=True)["fills"], 1)
        self.assertEqual(self.store.portfolio().cash, Decimal("9797.70"))
        engine.run(self.second, replay=True)
        self.assertEqual(self.store.portfolio().cash, Decimal("10075.28"))
        self.assertFalse(self.store.portfolio().positions)
        self.assertEqual(Decimal(report(self.store)["realized_pnl"]), Decimal("75.28"))

    def test_duplicate_is_idempotent_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "account.sqlite"
            store = Store(path)
            Engine(store, LongCallStrategy()).run(self.first, replay=True)
            store.close()
            reopened = Store(path)
            try:
                result = Engine(reopened, LongCallStrategy()).run(self.first, replay=True)
                self.assertEqual(result["status"], "duplicate")
                self.assertEqual(len([e for e in reopened.events() if e["kind"] == "fill"]), 1)
            finally:
                reopened.close()

    def test_partial_fill_respects_depth(self):
        self.first["quotes"][0]["ask_size"] = "0.35"
        self.engine([self.intent()]).run(self.first, replay=True)
        position = self.store.portfolio().positions[self.instrument]
        self.assertEqual(position.quantity, Decimal("0.3"))
        fill = [e["payload"] for e in self.store.events() if e["kind"] == "fill"][0]
        self.assertEqual(Decimal(fill["unfilled_cancelled"]), Decimal("1.7"))

    def test_same_quote_cannot_replenish_liquidity(self):
        self.first["quotes"][0]["ask_size"] = "1"
        engine = self.engine([self.intent(quantity="1")])
        engine.run(self.first, replay=True)
        repeated = deepcopy(self.first)
        repeated["observed_at"] = "2026-12-18T12:00:01+00:00"
        engine.run(repeated, replay=True)
        self.assertEqual(self.store.portfolio().positions[self.instrument].quantity, Decimal("1"))
        self.assertIn("insufficient-depth", self.rejection())

    def test_two_intents_share_depth(self):
        self.first["quotes"][0]["ask_size"] = "1"
        self.engine([self.intent(quantity="1"), self.intent(quantity="1")]).run(self.first, replay=True)
        self.assertEqual(self.store.portfolio().positions[self.instrument].quantity, Decimal("1"))
        self.assertIn("insufficient-depth", self.rejection())

    def test_missing_ask_never_fills_from_mark(self):
        self.first["quotes"][0].update(ask="0", ask_size="0")
        self.engine([self.intent()]).run(self.first, replay=True)
        self.assertFalse(self.store.portfolio().positions)
        self.assertIn("no-executable-side", self.rejection())

    def test_stale_quote_is_rejected_even_in_replay(self):
        self.first["quotes"][0]["observed_at"] = "2026-12-18T11:58:00+00:00"
        self.engine([self.intent()]).run(self.first, replay=True)
        self.assertIn("stale-quote", self.rejection())

    def test_live_clock_rejects_old_snapshot(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            self.engine().run(self.first, now=timestamp(self.first["observed_at"]) + timedelta(minutes=5))
        self.assertFalse(self.store.events())

    def test_risk_limit_includes_fees(self):
        self.engine([self.intent()], max_open_cost="200").run(self.first, replay=True)
        self.assertIn("open-premium-limit", self.rejection())
        self.assertEqual(self.store.portfolio().cash, Decimal("10000"))

    def test_insufficient_cash_does_not_mutate_account(self):
        self.store.db.execute("UPDATE account SET cash='100'")
        self.engine([self.intent()]).run(self.first, replay=True)
        self.assertIn("insufficient-cash", self.rejection())
        self.assertFalse(self.store.portfolio().positions)

    def test_partial_exit_preserves_cost_basis(self):
        self.engine([self.intent()]).run(self.first, replay=True)
        self.second["quotes"][0]["bid_size"] = "1"
        self.engine([self.intent("sell", "2", "140")]).run(self.second, replay=True)
        position = self.store.portfolio().positions[self.instrument]
        self.assertEqual(position.quantity, Decimal("1"))
        self.assertEqual(position.cost, Decimal("101.15"))
        self.assertEqual(self.store.portfolio().cash, Decimal("9936.24"))
        self.assertEqual(Decimal(report(self.store)["realized_pnl"]), Decimal("37.39"))

    def test_short_sale_rejected(self):
        self.engine([self.intent("sell", "1", "95")]).run(self.first, replay=True)
        self.assertIn("short-selling-not-supported", self.rejection())

    def test_expiry_retains_position_for_reconciliation(self):
        self.engine().run(self.first, replay=True)
        self.second["observed_at"] = "2027-01-15T09:00:00+00:00"
        self.second["quotes"][0]["observed_at"] = self.second["observed_at"]
        self.engine().run(self.second, replay=True)
        self.assertIn(self.instrument, self.store.portfolio().positions)
        attention = [e["payload"]["reason"] for e in self.store.events() if e["kind"] == "attention"]
        self.assertIn("expiry-requires-settlement", attention)

    def test_strategy_failure_rolls_back_observation(self):
        class Broken:
            name = "broken"

            def decide(self, snapshot, portfolio):
                raise RuntimeError("strategy failed")
        with self.assertRaises(RuntimeError):
            Engine(self.store, Broken()).run(self.first, replay=True)
        self.assertFalse(self.store.events())
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM observations").fetchone()[0], 0)

    def test_failure_after_fill_rolls_back_everything(self):
        engine = self.engine([self.intent()])
        with patch.object(self.store, "event", wraps=self.store.event) as event:
            original = self.store.event
            def fail_on_fill(at, kind, payload):
                if kind == "fill":
                    raise RuntimeError("journal failed")
                return original(at, kind, payload)
            # original is the mock here; use its wrapped underlying method.
            original = event._mock_wraps
            event.side_effect = fail_on_fill
            with self.assertRaises(RuntimeError):
                engine.run(self.first, replay=True)
        self.assertEqual(self.store.portfolio().cash, Decimal("10000"))
        self.assertFalse(self.store.portfolio().positions)
        self.assertFalse(self.store.events())

    def test_nonfinite_and_naive_data_rejected(self):
        self.first["quotes"][0]["ask"] = "NaN"
        with self.assertRaisesRegex(ValueError, "finite"):
            Snapshot.parse(self.first)
        self.first["quotes"][0]["ask"] = "100"
        self.first["observed_at"] = "2026-12-18T12:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            Snapshot.parse(self.first)

    def test_no_future_information(self):
        self.first["quotes"][0]["observed_at"] = "2026-12-18T12:00:01+00:00"
        with self.assertRaisesRegex(ValueError, "later"):
            Snapshot.parse(self.first)

    def test_replay_cannot_go_backwards(self):
        self.engine().run(self.second, replay=True)
        with self.assertRaisesRegex(ValueError, "advance"):
            self.engine().run(self.first, replay=True)

    def test_source_and_clock_mode_are_bound(self):
        self.engine().run(self.first, replay=True)
        self.second["source"] = "derive-v3"
        with self.assertRaisesRegex(ValueError, "separate database"):
            self.engine().run(self.second, replay=True)

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            LongCallConfig.parse({"stop_loss": "1.2"})
        with self.assertRaises(ValueError):
            LongCallConfig.parse({"typo": 1})
        with self.assertRaises(ValueError):
            LongCallConfig.parse({"min_days": 0.5})

    def test_capture_normalizes_compact_wire_and_preserves_empty_side(self):
        instrument = {
            "instrument_name": self.instrument, "is_active": True,
            "option_details": {"option_type": "C", "expiry": 1800000000, "strike": "3000"},
            "amount_step": "0.1", "minimum_amount": "0.1", "taker_fee_rate": "0.0003",
            "mark_price_fee_rate_cap": "0.125", "base_fee": "0.5",
        }
        now = 1800000000 - 14 * 86400
        responses = [
            now * 1000, {"I": "3000"},
            {"instruments": [instrument], "pagination": {"num_pages": 1}},
            {"t": now * 1000, "b": "95", "B": "2", "a": "0", "A": "0",
             "M": "97", "I": "3000", "option_pricing": {"i": "0.55"}},
            now * 1000,
        ]
        with patch.object(Derive, "read", side_effect=responses):
            raw = Derive().capture()
        quote = Snapshot.parse(raw).quotes[0]
        self.assertEqual(quote.ask, Decimal("0"))
        self.assertEqual(quote.bid_size, Decimal("2"))

    def test_cli_persistent_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(snapshots()))
            db = str(Path(directory) / "account.sqlite")
            with patch("builtins.print"):
                self.assertEqual(main(["run", str(path), "--replay", "--db", db]), 0)
                self.assertEqual(main(["status", "--db", db]), 0)
                self.assertEqual(main(["journal", "--db", db]), 0)


if __name__ == "__main__":
    unittest.main()
