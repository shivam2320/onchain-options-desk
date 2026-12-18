import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from options_harness.models import timestamp
from options_harness.portfolio import Portfolios, summarize, validate_snapshot
from options_harness.protocols import DeriveProtocol, Protocols
from options_harness.agent.sessions import Sessions


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((Path(__file__).parent.parent / "examples/portfolio.json").read_text())
        self.at = timestamp(self.raw["observed_at"])

    def summary(self):
        return summarize(self.raw, now=self.at)

    def test_signed_exposure_and_equity(self):
        short = deepcopy(self.raw["positions"][0])
        short.update(instrument="second-call", quantity="-1", mark="50", delta="0.3")
        self.raw["positions"].append(short)
        result = self.summary()
        self.assertEqual(result["valuations"][0]["equity_estimate"], "10150")
        self.assertEqual(result["exposures"][0]["totals"]["delta"], "0.7")
        self.assertEqual(result["exposures"][0]["totals"]["vega"], "3.4")
        self.assertIsNone(result["margin_available"])

    def test_missing_mark_not_zero(self):
        del self.raw["positions"][0]["mark"]
        result = self.summary()
        self.assertIsNone(result["valuations"][0]["equity_estimate"])
        self.assertEqual(len(result["valuations"][0]["unvalued_positions"]), 1)

    def test_missing_greek_not_zero(self):
        del self.raw["positions"][0]["gamma"]
        result = self.summary()
        self.assertIsNone(result["exposures"][0]["totals"]["gamma"])
        self.assertEqual(result["exposures"][0]["totals"]["delta"], "1.0")

    def test_currencies_and_underlyings_stay_separate(self):
        other = deepcopy(self.raw["positions"][0])
        other.update(instrument="BTC-call", underlying="BTC", currency="USD")
        self.raw["positions"].append(other)
        result = self.summary()
        self.assertEqual(len(result["exposures"]), 2)
        usd = next(v for v in result["valuations"] if v["currency"] == "USD")
        self.assertIsNone(usd["cash_balance"])
        self.assertIsNone(usd["equity_estimate"])

    def test_stale_partial_and_expired_are_not_complete(self):
        self.raw["complete"] = False
        self.assertIsNone(self.summary()["valuations"][0]["equity_estimate"])
        self.raw["complete"] = True
        result = summarize(self.raw, now=timestamp("2026-12-18T12:10:00+00:00"))
        self.assertIn("account-snapshot-stale-or-future", result["issues"])
        self.assertIsNone(result["exposures"][0]["totals"]["delta"])
        self.raw["positions"][0]["expiry"] = "2026-12-18T11:00:00+00:00"
        self.assertTrue(any(i.startswith("settlement-required:") for i in self.summary()["issues"]))
        self.assertIsNone(self.summary()["valuations"][0]["equity_estimate"])

    def test_stale_quote_in_fresh_account(self):
        self.raw["positions"][0]["priced_at"] = "2026-12-18T11:00:00+00:00"
        self.assertIsNone(self.summary()["valuations"][0]["equity_estimate"])

    def test_validation_duplicate_nonfinite_and_future(self):
        for change in (
            lambda r: r["positions"].append(deepcopy(r["positions"][0])),
            lambda r: r["positions"][0].update(mark="NaN"),
            lambda r: r["positions"][0].update(priced_at="2026-12-18T12:01:00+00:00"),
        ):
            raw = deepcopy(self.raw)
            change(raw)
            with self.assertRaises(ValueError):
                validate_snapshot(raw)

    def test_import_session_scope_and_no_forged_tool_artifact(self):
        store = Sessions(":memory:")
        try:
            first, second = store.create("first"), store.create("second")
            portfolios = Portfolios(store)
            imported = portfolios.import_snapshot(first, self.raw)
            self.assertEqual(portfolios.read(first, imported["artifact_id"])["source"], "operator-import")
            with self.assertRaises(ValueError):
                portfolios.read(second, imported["artifact_id"])
            fake, _ = store.artifact(first, "memory_put", {"snapshot": self.raw})
            with self.assertRaises(ValueError):
                portfolios.read(first, fake)
            self.assertEqual(len(portfolios.list(first)), 1)
        finally:
            store.close()


class ProtocolTests(unittest.TestCase):
    def test_capabilities_version_and_unsupported_account(self):
        adapter = DeriveProtocol(Mock())
        protocols = Protocols([adapter])
        self.assertIn("portfolio", protocols.catalog()[0]["unsupported"])
        with self.assertRaises(ValueError):
            protocols.register(adapter)
        with self.assertRaises(ValueError):
            adapter.portfolio("1")
        self.assertFalse(adapter.client.read.called)

    def test_wallet_validation_and_public_endpoint(self):
        client = Mock()
        client.read.return_value = {"subaccount_ids": [1]}
        adapter = DeriveProtocol(client)
        with self.assertRaises(ValueError):
            adapter.accounts("bad")
        wallet = "0x" + "1" * 40
        adapter.accounts(wallet)
        client.read.assert_called_once_with("public/get_subaccounts", {"wallet": wallet})

    def test_empty_ticker_side_preserved(self):
        client = Mock()
        client.read.return_value = {"t": 1800000000000, "b": "90", "B": "1", "a": "0",
                                    "A": "0", "M": "100", "I": "3000"}
        result = DeriveProtocol(client).ticker("test")
        self.assertEqual(result["ask"], "0")
        self.assertEqual(result["ask_size"], "0")


if __name__ == "__main__":
    unittest.main()
