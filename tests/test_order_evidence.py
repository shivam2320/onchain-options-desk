import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from options_harness.agent.sessions import Sessions
from options_harness.derive_account import DeriveAccount, WalletOrderAccount, AccountReadError
from options_harness.order_evidence import capture_orders, compare_orders, normalize_order, OrderEvidence
from options_harness.portfolio import Portfolios
from options_harness.wallet_connect import WalletConnection
from test_reconciliation import snapshots, START, END
from test_derive_account import WALLET


def order(**overrides):
    return dict({
        "subaccount_id": 7, "order_id": "order-1", "instrument_name": "ETH-PERP",
        "direction": "buy", "amount": "2", "filled_amount": "0.5",
        "order_status": "cancelled", "order_type": "limit", "time_in_force": "gtc",
        "creation_timestamp": START - 1000, "last_update_timestamp": START + 30000,
        "limit_price": "1900", "average_price": "1899", "cancel_reason": "user_request",
        "signature": "SECRET", "signer": "SECRET", "trigger_reject_message": "SECRET",
    }, **overrides)


class Client:
    wallet = WALLET

    def __init__(self):
        self.calls = []
        self.results = {
            "get_open_orders": {"subaccount_id": 7, "orders": []},
            "get_trigger_orders": {"subaccount_id": 7, "orders": []},
            "get_algo_orders": [],
            "get_order_history": {"subaccount_id": 7, "orders": [order()],
                                  "pagination": {"count": 1, "num_pages": 1}},
        }

    def read(self, method, params):
        self.calls.append((method, params))
        return deepcopy(self.results[method.split("/")[-1]])


class OrderEvidenceTests(unittest.TestCase):
    def test_partial_fill_then_cancel_retained_without_claiming_settlement(self):
        captured = capture_orders(Client(), 7, START, END)
        row = compare_orders(*snapshots(), captured)["removed_orders"][0]
        self.assertEqual(row["reported_terminal_state"], "cancelled")
        self.assertEqual(row["reported_filled_amount"], "0.5")
        self.assertEqual(row["comparison"], "terminal_state_reported_within_interval")
        self.assertEqual(row["cancel_reason"], "user_request")
        self.assertNotIn("SECRET", json.dumps(captured))
        self.assertFalse(compare_orders(*snapshots(), captured)["complete_order_exposure"])

    def test_boundaries_and_post_snapshot_state_not_assumed_removal_cause(self):
        for at in (START, START + 1000, END, END + 1000):
            client = Client()
            client.results["get_order_history"]["orders"] = [order(last_update_timestamp=at)]
            result = compare_orders(*snapshots(), capture_orders(client, 7, START, END))
            self.assertEqual(result["removed_orders"][0]["comparison"], "terminal_state_time_ambiguous")

    def test_trigger_algo_parent_metadata_preserved_separately(self):
        client = Client()
        client.results["get_trigger_orders"]["orders"] = [
            order(order_id="trigger", order_status="untriggered", trigger_price="2000", trigger_type="stoploss")]
        client.results["get_algo_orders"] = [
            order(order_id="algo", order_status="algo_active", algo_type="twap", algo_num_slices=10,
                  algo_slices_completed=2)]
        result = capture_orders(client, 7, START, END)
        self.assertEqual(result["observations"]["trigger"][0]["trigger_price"], "2000")
        self.assertEqual(result["observations"]["algo"][0]["algo_slices_completed"], 2)
        self.assertTrue(result["coverage"]["algo"]["complete"])

    def test_failed_source_not_empty_success_and_request_budget(self):
        client = Client()
        original = client.read
        def read(method, params):
            if method.endswith("get_algo_orders"):
                raise AccountReadError("SECRET", "LOGIN_EXPIRED")
            return original(method, params)
        client.read = read
        captured = capture_orders(client, 7, START, END)
        self.assertEqual(captured["coverage"]["algo"]["reason"], "LOGIN_EXPIRED")
        self.assertFalse(captured["coverage"]["algo"]["complete"])
        self.assertTrue(captured["coverage"]["terminal"]["complete"])
        self.assertNotIn("SECRET", str(captured))

    def test_conflicting_pages_are_partial_and_deduplicated(self):
        client = Client()
        client.results["get_order_history"]["pagination"] = {"count": 250, "num_pages": 3}
        captured = capture_orders(client, 7, START, END)
        self.assertFalse(captured["coverage"]["terminal"]["complete"])
        self.assertEqual(len(captured["observations"]["terminal"]), 1)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(compare_orders(*snapshots(), captured)["removed_orders"][0]["comparison"],
                         "terminal_evidence_incomplete")

    def test_account_mismatch_and_invalid_filled_quantity_reject_source(self):
        for bad in (order(subaccount_id=8), order(order_status="filled", filled_amount="1")):
            client = Client()
            client.results["get_order_history"]["orders"] = [bad]
            result = capture_orders(client, 7, START, END)
            self.assertFalse(result["coverage"]["terminal"]["complete"])
            self.assertEqual(result["observations"]["terminal"], [])
        with self.assertRaises(ValueError):
            normalize_order(order(filled_amount="3"), 7)

    def test_cross_source_conflict_is_explicit(self):
        client = Client()
        client.results["get_open_orders"]["orders"] = [order(order_status="open")]
        result = compare_orders(*snapshots(), capture_orders(client, 7, START, END))
        self.assertEqual(result["removed_orders"][0]["comparison"], "cross_source_state_conflict")
        self.assertEqual(result["cross_source_overlaps"][0]["id"], "order-1")

    def test_transport_list_contract_and_rejects_unbounded_history(self):
        signer, opener = Mock(), Mock()
        signer.sign_timestamp.return_value = "0x" + "ab" * 65
        opener.open.return_value = io.BytesIO(b'{"result":[]}')
        client = DeriveAccount(WALLET, signer, opener)
        self.assertEqual(client.read("private/get_algo_orders", {"subaccount_id": 7}), [])
        signer.reset_mock()
        with self.assertRaises(AccountReadError):
            client.read("private/get_order_history", {"subaccount_id": 7})
        with self.assertRaises(AccountReadError):
            client.read("private/get_open_orders", {"subaccount_id": 7, "wallet": WALLET})
        signer.sign_timestamp.assert_not_called()

    def test_order_proof_is_scoped_bounded_and_expires(self):
        proof = WalletOrderAccount(WALLET, str(START), "0x" + "ab" * 65, clock=lambda: START / 1000)
        with self.assertRaises(AccountReadError):
            proof.read("private/get_subaccount", {"subaccount_id": 7})
        with self.assertRaises(AccountReadError):
            proof.read("private/get_trade_history", {"subaccount_id": 7})
        for _ in range(5):
            proof.authentication()
        with self.assertRaises(AccountReadError):
            proof.authentication()
        proof = WalletOrderAccount(WALLET, str(START), "0x" + "ab" * 65, clock=lambda: START / 1000 + 61)
        with self.assertRaises(AccountReadError):
            proof.authentication()

    def test_browser_purpose_binding_and_session_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "account.sqlite")
            store = Sessions(db)
            sid = store.create("orders")
            adapter = Mock()
            adapter.portfolio.side_effect = snapshots()
            Portfolios(store).sync(sid, adapter, 7)
            second = Portfolios(store).sync(sid, adapter, 7)["artifact_id"]
            market = Mock()
            market.accounts.return_value = {"result": {"wallet": WALLET, "subaccount_ids": [7]}}
            factory = Mock(return_value=Client())
            flow = WalletConnection(db, sid, market=market, clock=lambda: START / 1000, order_factory=factory)
            flow.dispatch("/accounts", {"wallet": WALLET})
            body = {"account": "7", "purpose": "orders", "artifact_id": second}
            challenge = flow.dispatch("/challenge", body)
            with self.assertRaises(AccountReadError):
                flow.dispatch("/reconcile", {"id": challenge["id"], "signature": "fake"})
            factory.assert_not_called()
            challenge = flow.dispatch("/challenge", body)
            result = flow.dispatch("/orders", {"id": challenge["id"], "signature": "fake"})
            service = OrderEvidence(store)
            self.assertEqual(service.read(sid, result["artifact_id"])["after_artifact"], second)
            with self.assertRaises(ValueError):
                service.read(store.create("other"), result["artifact_id"])
            store.close()
