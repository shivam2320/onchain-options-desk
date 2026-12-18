import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from options_harness.derive_account import (
    AccountReadError, DeriveAccount, NoRedirect, TimestampSigner, normalize_account,
)
from options_harness.portfolio import Portfolios, summarize_account
from options_harness.protocols import DeriveProtocol
from options_harness.agent.sessions import Sessions
from options_harness.cli import main
from options_harness.models import timestamp


WALLET = "0x" + "1" * 40
AT = "2026-12-18T12:00:00+00:00"


def response():
    """Synthetic subset of documented get_subaccount fields; never a real account."""
    return {
        "subaccount_id": 7, "failed_to_fetch": False, "margin_type": "PM2",
        "is_under_liquidation": False, "subaccount_value": "10400",
        "positions_value": "200", "collaterals_value": "10200",
        "initial_margin": "9000", "maintenance_margin": "9500", "open_orders_margin": "100",
        "collaterals": [
            {"asset_name": "USDC", "currency": "USDC", "amount": "10000", "mark_value": "10000"},
            {"asset_name": "ETH", "currency": "ETH", "amount": "0.1", "mark_value": "200"},
        ],
        "positions": [
            {"instrument_name": "ETH-20270115-3000-C", "instrument_type": "option",
             "amount": "-2", "mark_price": "100", "mark_value": "-200", "delta": "-1",
             "gamma": "-0.002", "vega": "-6", "theta": "4", "unrealized_pnl": "-10",
             "pending_funding": "0"},
            {"instrument_name": "ETH-PERP", "instrument_type": "perp",
             "amount": "1", "mark_price": "2000", "mark_value": "400", "delta": "1",
             "gamma": "0", "vega": "0", "theta": "0", "unrealized_pnl": "400",
             "pending_funding": "-1"},
        ],
        "open_orders": [
            {"order_id": "order-1", "instrument_name": "ETH-PERP", "amount": "2",
             "filled_amount": "0.5", "direction": "buy", "limit_price": "1900",
             "order_status": "open", "order_type": "limit", "signature": "SECRET-SIGNATURE"},
        ],
    }


class AccountTransportTests(unittest.TestCase):
    def client(self, body=None):
        signer = Mock()
        signer.sign_timestamp.return_value = "0x" + "ab" * 65
        opener = Mock()
        opener.open.return_value = io.BytesIO(
            json.dumps(body if body is not None else {"result": response()}).encode())
        return DeriveAccount(WALLET, signer, opener, lambda: 1797595200), opener, signer

    def test_timestamp_headers_and_normalized_result(self):
        client, opener, signer = self.client()
        result = client.portfolio(7)
        request = opener.open.call_args[0][0]
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["x-derivewallet"], WALLET)
        self.assertEqual(headers["user-agent"], "options-harness/0.2")
        self.assertEqual(headers["x-derivetimestamp"], "1797595200000")
        signer.sign_timestamp.assert_called_once_with("1797595200000")
        self.assertEqual(json.loads(request.data), {"subaccount_id": 7})
        self.assertEqual(result["schema_version"], 2)
        self.assertNotIn("SECRET-SIGNATURE", json.dumps(result))

    def test_allowlist_and_account_validation_before_signing(self):
        client, opener, signer = self.client()
        for method, params in (
            ("private/cancel", {"subaccount_id": 7}),
            ("private/get_subaccount", {"subaccount_id": True}),
            ("private/get_subaccount", {"subaccount_id": -1}),
            ("private/get_subaccount", {"subaccount_id": 2**64}),
            ("private/get_subaccount", {"subaccount_id": 7, "wallet": WALLET}),
        ):
            with self.assertRaises(AccountReadError):
                client.read(method, params)
        signer.sign_timestamp.assert_not_called()
        opener.open.assert_not_called()

    def test_errors_do_not_echo_remote_body(self):
        client, _, _ = self.client({"error": {"message": "SECRET-SIGNATURE"}})
        with self.assertRaises(AccountReadError) as caught:
            client.portfolio(7)
        self.assertNotIn("SECRET", str(caught.exception))
        client, opener, _ = self.client()
        opener.open.side_effect = HTTPError(client.base, 401, "SECRET", {}, None)
        with self.assertRaisesRegex(AccountReadError, "HTTP 401$"):
            client.portfolio(7)

    def test_redirect_not_followed(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.example"))

    def test_wrong_account_and_incomplete_response_fail(self):
        for field, value in (("subaccount_id", 8), ("failed_to_fetch", True)):
            raw = response()
            raw[field] = value
            client, _, _ = self.client({"result": raw})
            with self.assertRaises(AccountReadError):
                client.portfolio(7)

    def test_missing_credentials(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(AccountReadError, "Set DERIVE_WALLET"):
                DeriveAccount.from_env()

    def test_schema_failure_reports_field_without_response_body(self):
        raw = response()
        del raw["positions"][0]["pending_funding"]
        client, _, _ = self.client({"result": raw})
        with self.assertRaises(AccountReadError) as caught:
            client.portfolio(7)
        self.assertEqual(caught.exception.code, "VENUE_SCHEMA_MISMATCH")
        self.assertEqual(caught.exception.detail, "missing-field:pending_funding")
        self.assertNotIn("SECRET", str(caught.exception))

    def test_venue_error_retains_only_numeric_code(self):
        client, _, _ = self.client({"error": {"code": 14014, "message": "SECRET", "data": "SECRET"}})
        with self.assertRaises(AccountReadError) as caught:
            client.portfolio(7)
        self.assertEqual(caught.exception.code, "VENUE_REJECTED")
        self.assertEqual(caught.exception.detail, "venue-code:14014")
        self.assertNotIn("SECRET", str(caught.exception))

    def test_real_eip191_signature_recovery(self):
        try:
            from eth_account import Account
            from eth_account.messages import encode_defunct
        except ImportError:
            self.skipTest("Optional derive extra not installed")
        # Publicly known test-only key; never used against a live endpoint.
        key = bytes.fromhex("01" * 32)
        signer = TimestampSigner(key)
        message = "1797595200000"
        sig = signer.sign_timestamp(message)
        self.assertEqual(Account.recover_message(encode_defunct(text=message), signature=sig),
                         Account.from_key(key).address)
        with self.assertRaises(AccountReadError):
            signer.sign_timestamp("sign an order")


class AccountSnapshotTests(unittest.TestCase):
    def normalized(self, raw=None, at=AT):
        return normalize_account(raw or response(), 7, WALLET, at, at)

    def test_mixed_account_preserves_venue_values(self):
        result = self.normalized()
        self.assertEqual([p["kind"] for p in result["positions"]], ["option", "perp"])
        # Perp value is not quantity * mark (which would incorrectly produce 2000).
        self.assertEqual(result["positions"][1]["venue_mark_value"], "400")
        self.assertEqual(result["positions"][0]["venue_greeks"]["delta"], "-1")
        self.assertEqual(result["open_orders"][0]["remaining"], "1.5")
        self.assertEqual(result["venue"]["subaccount_value"], "10400")
        summary = summarize_account(result, now=timestamp(AT))
        self.assertIsNone(summary["margin_available"])
        self.assertFalse(summary["issues"])
        stale = summarize_account(result, now=timestamp("2026-12-18T13:00:00+00:00"))
        self.assertIn("account-snapshot-stale-or-future", stale["issues"])

    def test_malformed_quantities_and_duplicates_rejected(self):
        raw = response()
        raw["open_orders"][0]["filled_amount"] = "3"
        with self.assertRaises(ValueError):
            self.normalized(raw)
        raw = response()
        raw["positions"][0]["amount"] = "NaN"
        with self.assertRaises(ValueError):
            self.normalized(raw)
        raw = response()
        raw["collaterals"].append(deepcopy(raw["collaterals"][0]))
        with self.assertRaises(ValueError):
            self.normalized(raw)

    def test_sync_restart_changes_and_failure_preserve_last_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "account.sqlite"
            sessions = Sessions(db)
            sid = sessions.create("account")
            adapter = Mock()
            adapter.portfolio.return_value = self.normalized()
            first = Portfolios(sessions).sync(sid, adapter, 7)
            sessions.close()
            sessions = Sessions(db)
            try:
                portfolios = Portfolios(sessions)
                raw = response()
                raw["positions"][0]["amount"] = "-1"
                raw["open_orders"] = []
                adapter.portfolio.return_value = self.normalized(raw, "2026-12-18T12:01:00+00:00")
                second = portfolios.sync(sid, adapter, 7)
                self.assertEqual(second["previous_artifact"], first["artifact_id"])
                self.assertEqual(second["changes"]["positions"][0]["fields"]["quantity"]["after"], "-1")
                self.assertEqual(second["changes"]["open_orders"][0]["change"], "removed")
                adapter.portfolio.side_effect = AccountReadError("failed")
                with self.assertRaises(AccountReadError):
                    portfolios.sync(sid, adapter, 7)
                self.assertEqual(len(portfolios.list(sid)), 2)
                self.assertEqual(portfolios.summary(sid, second["artifact_id"])["source"], "derive-authenticated")
                other = sessions.create("other")
                with self.assertRaises(ValueError):
                    portfolios.read(other, second["artifact_id"])
                self.assertNotIn("SECRET-SIGNATURE", json.dumps(sessions.events(sid)))
            finally:
                sessions.close()

    def test_cli_sync_and_capability(self):
        client = Mock()
        client.portfolio.return_value = self.normalized()
        adapter = DeriveProtocol(account_client=client)
        self.assertIn("portfolio", adapter.capabilities()["supported"])
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "agent.sqlite")
            store = Sessions(db)
            sid = store.create("sync")
            store.close()
            with patch("options_harness.derive_account.DeriveAccount.from_env", return_value=client):
                out = io.StringIO()
                with patch("sys.stdout", out):
                    code = main(["agent", "portfolio", "--db", db, "--session", sid, "sync", "--account", "7"])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out.getvalue())["source"], "derive-authenticated")


if __name__ == "__main__":
    unittest.main()
