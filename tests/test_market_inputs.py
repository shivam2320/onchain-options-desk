import unittest
from unittest.mock import Mock
from urllib.error import URLError

from options_harness.agent.sessions import Sessions
from options_harness.market_inputs import MarketInputs, normalize_definition, normalize_quote
from options_harness.models import timestamp
from options_harness.portfolio import Portfolios
from test_risk import imported
from test_derive_account import AT


def definition(name):
    return {"instrument_name": name, "instrument_type": "option", "is_active": True,
            "base_currency": "ETH", "quote_currency": "USDC", "amount_step": "0.1",
            "minimum_amount": "0.1", "maximum_amount": "1000", "tick_size": "0.01",
            "option_details": {"option_type": "C", "expiry": 1800000000, "strike": "3000"}}


def quote():
    return {"t": int(timestamp(AT).timestamp() * 1000), "I": "3000", "M": "100",
            "option_pricing": {"i": "0.6", "f": "3010", "df": "0.99", "r": "123"}}


class MarketInputTests(unittest.TestCase):
    def test_ticker_identity_is_request_bound_and_rho_is_not_rate(self):
        result = normalize_quote(quote(), "call", "option", timestamp(AT))
        self.assertTrue(result["fresh"])
        self.assertEqual(result["option_pricing"]["forward"], "3010")
        self.assertNotIn("rate", result["option_pricing"])
        with self.assertRaises(ValueError):
            normalize_quote(dict(quote(), instrument_name="other"), "call", "option", timestamp(AT))

    def test_definition_rejects_mismatch_and_bad_increment(self):
        for raw in (definition("other"), dict(definition("call"), amount_step="0")):
            with self.assertRaises(ValueError):
                normalize_definition(raw, "call", "option")

    def test_stale_quote_flag(self):
        raw = quote()
        raw["t"] -= 301000
        self.assertFalse(normalize_quote(raw, "call", "option", timestamp(AT))["fresh"])

    def test_partial_capture_is_saved_sanitized_and_session_scoped(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("inputs")
            snapshot = imported()
            snapshot["protocol"] = "derive"
            artifact = Portfolios(store).import_snapshot(sid, snapshot)["artifact_id"]
            name = snapshot["positions"][0]["instrument"]
            client = Mock()
            client.read.side_effect = [definition(name), URLError("secret upstream body")]
            service = MarketInputs(store, client)
            result = service.capture(sid, artifact, now=timestamp(AT))
            self.assertEqual(result["coverage"]["definitions"], 1)
            self.assertEqual(result["coverage"]["quotes"], 0)
            self.assertEqual(result["instruments"][0]["issues"], ["quote-request-failed"])
            self.assertNotIn("secret", str(result))
            self.assertEqual(service.read(sid, result["artifact_id"])["source_artifact"], artifact)
            self.assertEqual(client.read.call_args.args[1], {"instrument_name": name})
            with self.assertRaises(ValueError):
                service.read(store.create("other"), result["artifact_id"])
        finally:
            store.close()
