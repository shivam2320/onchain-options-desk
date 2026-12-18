import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from options_harness.agent.sessions import Sessions
from options_harness.derive_account import DeriveAccount, WalletHistoryAccount, AccountReadError, normalize_account
from options_harness.portfolio import Portfolios
from options_harness.reconciliation import SOURCES, capture_history, compare, normalize_event, Reconciliation
from options_harness.wallet_connect import WalletConnection
from test_derive_account import response, WALLET


START = 1797595200000
END = START + 120000


def trade(**overrides):
    return dict({
        "subaccount_id": 7, "timestamp": START + 30000, "trade_id": "trade-1",
        "instrument_name": "ETH-20270115-3000-C", "direction": "buy", "trade_amount": "1",
        "trade_price": "100", "trade_fee": "1", "realized_pnl": "0", "order_id": "order-1",
        "is_transfer": False, "batch_status": "Settled", "signature": "SHOULD-NOT-PERSIST",
    }, **overrides)


class HistoryClient:
    wallet = WALLET

    def __init__(self):
        self.calls = []
        self.results = {method: {field: [], **({"pagination": {"count": 0, "num_pages": 0}} if pages else {})}
                        for method, field, pages in SOURCES.values()}
        self.results["get_trade_history"] = {"subaccount_id": 7, "trades": [trade()],
                                            "pagination": {"count": 1, "num_pages": 1}}

    def read(self, method, params):
        self.calls.append((method, params))
        return deepcopy(self.results[method.split("/")[1]])


def snapshots():
    raw = response()
    before = normalize_account(raw, 7, WALLET, "2026-12-18T12:00:00+00:00", "2026-12-18T12:00:01+00:00")
    raw["positions"][0]["amount"] = "-1"
    raw["open_orders"] = []
    after = normalize_account(raw, 7, WALLET, "2026-12-18T12:02:00+00:00", "2026-12-18T12:02:01+00:00")
    return before, after


class ReconciliationTests(unittest.TestCase):
    def test_trade_matches_quantity_but_does_not_prove_order_fill(self):
        history = capture_history(HistoryClient(), 7, START, END)
        result = compare(*snapshots(), history)
        option = next(p for p in result["positions"] if p["instrument"].endswith("-C"))
        self.assertEqual(option["residual"], "0")
        self.assertEqual(option["status"], "numerically_consistent")
        self.assertEqual(result["removed_orders"][0]["status"], "removed_reason_unverified")
        self.assertNotIn("SHOULD-NOT-PERSIST", json.dumps(history))
        self.assertFalse(history["coverage"]["settlement"]["complete"])

    def test_failed_history_is_partial_and_not_empty_success(self):
        client = HistoryClient()
        original = client.read

        def read(method, params):
            if "funding" in method:
                raise AccountReadError("SECRET", "LOGIN_EXPIRED")
            return original(method, params)

        client.read = read
        result = capture_history(client, 7, START, END)
        self.assertFalse(result["coverage"]["funding"]["complete"])
        self.assertEqual(result["coverage"]["funding"]["reason"], "LOGIN_EXPIRED")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertTrue(result["coverage"]["trade"]["complete"])

    def test_pagination_limit_and_overlaps_are_not_complete(self):
        client = HistoryClient()
        client.results["get_trade_history"]["pagination"] = {"count": 250, "num_pages": 3}
        result = capture_history(client, 7, START, END)
        self.assertFalse(result["coverage"]["trade"]["complete"])
        self.assertEqual(len([e for e in result["events"] if e["kind"] == "trade"]), 1)
        comparison = compare(*snapshots(), result)
        self.assertTrue(any(e["uncertainty"] == "history-coverage-incomplete"
                            for e in comparison["uncertain_events"]))
        self.assertEqual(len([c for c in client.calls if c[0].endswith("get_trade_history")]), 2)

    def test_snapshot_boundary_and_nonsettled_events_are_uncertain(self):
        for row in (trade(timestamp=START), trade(batch_status="Settling"), trade(batch_status="SettlingError")):
            client = HistoryClient()
            client.results["get_trade_history"]["trades"] = [row]
            result = compare(*snapshots(), capture_history(client, 7, START, END))
            self.assertEqual(len(result["uncertain_events"]), 1)
            self.assertEqual(result["positions"][0]["confirmed_history_change"], "0")

    def test_cash_fee_and_transfer_direction(self):
        row = {"subaccount_id": 7, "timestamp": START + 30000, "operation_id": "cash-1",
               "asset": "USDC", "amount": "100", "fee": "2", "batch_status": "Settled"}
        self.assertEqual(normalize_event("deposit", row, 7)["cash_delta"], "98")
        self.assertEqual(normalize_event("withdrawal", row, 7)["cash_delta"], "-100")
        row.update(from_subaccount_id=7, to_subaccount_id=8, is_outgoing=True)
        self.assertEqual(normalize_event("transfer", row, 7)["cash_delta"], "-100")
        row.update(from_subaccount_id=8, to_subaccount_id=7, is_outgoing=False, amount="98", fee="0")
        self.assertEqual(normalize_event("transfer", row, 7)["cash_delta"], "98")
        with self.assertRaises(ValueError):
            normalize_event("transfer", row, 9)

    def test_settlement_is_candidate_not_assumed_execution(self):
        row = {"subaccount_id": 7, "expiry": (START + 30000) // 1000,
               "instrument_name": "ETH-20270115-3000-C", "amount": "-2",
               "settlement_value": "-200", "settlement_price": "100"}
        event = normalize_event("settlement", row, 7)
        self.assertEqual(event["position_delta"], "2")
        self.assertEqual(event["time_basis"], "option-expiry-not-execution")

    def test_capped_cash_endpoint_and_wrong_account(self):
        client = HistoryClient()
        row = {"subaccount_id": 7, "timestamp": START + 30000, "operation_id": "cash",
               "asset": "USDC", "amount": "100", "fee": "2", "batch_status": "Settled"}
        client.results["get_deposit_history"] = {
            "deposits": [dict(row, operation_id=str(i)) for i in range(1000)]}
        client.results["get_trade_history"]["trades"] = [trade(subaccount_id=8)]
        history = capture_history(client, 7, START, END)
        self.assertEqual(history["coverage"]["deposit"]["reason"], "endpoint-row-cap")
        self.assertEqual(history["coverage"]["trade"]["reason"], "invalid-history-response")
        self.assertEqual(history["coverage"]["trade"]["events"], 0)

    def test_saved_report_session_isolation_and_browser_challenge(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "account.sqlite")
            store = Sessions(db)
            sid = store.create("account")
            adapter = Mock()
            before, after = snapshots()
            adapter.portfolio.side_effect = [before, after]
            portfolios = Portfolios(store)
            first = portfolios.sync(sid, adapter, 7)
            with self.assertRaises(ValueError):
                Reconciliation(store).pair(sid, first["artifact_id"])
            second = portfolios.sync(sid, adapter, 7)
            result = Reconciliation(store).run(sid, second["artifact_id"], HistoryClient())
            report = Reconciliation(store).read(sid, result["artifact_id"])
            self.assertEqual(report["before_artifact"], first["artifact_id"])
            other = store.create("other")
            with self.assertRaises(ValueError):
                Reconciliation(store).read(other, result["artifact_id"])
            store.close()
            market = Mock()
            market.accounts.return_value = {"result": {"wallet": WALLET, "subaccount_ids": [7]}}
            history_factory = Mock(return_value=HistoryClient())
            flow = WalletConnection(db, sid, market=market, clock=lambda: START / 1000,
                                    history_factory=history_factory)
            flow.dispatch("/accounts", {"wallet": WALLET})
            challenge = flow.dispatch("/challenge", {"account": "7", "purpose": "activity",
                                                      "artifact_id": second["artifact_id"]})
            with self.assertRaises(AccountReadError):
                flow.dispatch("/sync", {"id": challenge["id"], "signature": "fake"})
            history_factory.assert_not_called()
            challenge = flow.dispatch("/challenge", {"account": "7", "purpose": "activity",
                                                      "artifact_id": second["artifact_id"]})
            result = flow.dispatch("/reconcile", {"id": challenge["id"], "signature": "fake"})
            self.assertEqual(result["source"], "derive-authenticated-history")

    def test_history_read_validation_and_bounded_wallet_proof(self):
        signer = Mock()
        client = DeriveAccount(WALLET, signer)
        for params in ({"subaccount_id": 7}, {"subaccount_id": 7, "wallet": WALLET},
                       {"subaccount_id": 7, "start_timestamp": START, "end_timestamp": END, "page": 3, "page_size": 100}):
            with self.assertRaises(AccountReadError):
                client.read("private/get_funding_history", params)
        signer.sign_timestamp.assert_not_called()
        proof = WalletHistoryAccount(WALLET, str(START), "0x" + "ab" * 65, clock=lambda: START / 1000)
        for _ in range(9):
            self.assertEqual(proof.authentication()[0], str(START))
        with self.assertRaises(AccountReadError):
            proof.authentication()
        with self.assertRaises(AccountReadError):
            proof.read("private/cancel", {"subaccount_id": 7})


if __name__ == "__main__":
    unittest.main()
