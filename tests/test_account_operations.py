import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

from options_harness.account_ledger import cash_ledger, match_trades
from options_harness.account_operations import AccountOperations
from options_harness.agent.sessions import Sessions
from options_harness.derive_account import DeriveAccount, WalletOperationsAccount, AccountReadError
from options_harness.market_inputs import normalize_definition
from options_harness.order_evidence import capture_orders
from options_harness.package_evidence import capture_packages, normalize_package, dependencies
from options_harness.portfolio import Portfolios
from options_harness.reconciliation import capture_history, normalize_event
from options_harness.settlement_evidence import capture_transactions
from options_harness.venue_conventions import review
from options_harness.wallet_connect import WalletConnection
from test_derive_account import WALLET
from test_market_inputs import definition
from test_order_evidence import Client as OrdersClient, order
from test_reconciliation import HistoryClient, snapshots, trade, START, END


OPTION = "ETH-20270115-3000-C"


def package(kind="rfq", **changes):
    result = {"subaccount_id": 7, kind + "_id": kind + "-1", "status": "open",
              "creation_timestamp": START - 100000, "last_update_timestamp": START + 30000,
              "legs": [{"instrument_name": OPTION, "amount": "2", "direction": "buy", "price": "100"}],
              "filled_pct": "0", "fill_pct": "0.5", "valid_until": END + 100000,
              "signature": "SECRET", "legs_hash": "SECRET"}
    if kind == "quote":
        result.update(rfq_id="rfq-1", direction="sell", fee="2", extra_fee="1")
    return dict(result, **changes)


class PackagesClient:
    wallet = WALLET

    def __init__(self):
        self.calls = []

    def read(self, method, params):
        self.calls.append((method, params))
        kind, collection = ("rfq", "rfqs") if method.endswith("rfqs") else ("quote", "quotes")
        return {collection: [package(kind)], "pagination": {"count": 1, "num_pages": 1}}


def definitions():
    return {OPTION: normalize_definition(definition(OPTION), OPTION, "option"),
            "ETH-PERP": normalize_definition(dict(definition("ETH-PERP"), instrument_type="perp"),
                                             "ETH-PERP", "perp")}


class CashLedgerTests(unittest.TestCase):
    def test_option_premium_fee_funding_and_interest_are_not_double_counted(self):
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [
            trade(extra_fee="0.4", expected_rebate="5", realized_pnl="9999"),
            trade(trade_id="perp", instrument_name="ETH-PERP", trade_price="3000", trade_amount="10",
                  trade_fee="3", realized_pnl="1000")]
        client.results["get_trade_history"]["pagination"]["count"] = 2
        client.results["get_funding_history"]["events"] = [{
            "subaccount_id": 7, "timestamp": START + 40000, "batch_uuid": "batch",
            "instrument_name": "ETH-PERP", "funding": "-4", "pnl": "20", "batch_status": "Settled"}]
        client.results["get_funding_history"]["pagination"] = {"count": 1, "num_pages": 1}
        client.results["get_interest_history"]["events"] = [{
            "subaccount_id": 7, "timestamp": START + 50000, "asset": "USDC", "interest": "2"}]
        before, after = snapshots()
        after["balances"][0]["quantity"] = "9914"
        report = cash_ledger(before, after, capture_history(client, 7, START, END), definitions())
        usd = next(b for b in report["balances"] if b["asset"] == "USDC")
        self.assertEqual(usd["confirmed_cash_change"], "-86")
        self.assertEqual(usd["residual"], "0")
        self.assertFalse(report["complete_cash_accounting"])
        self.assertNotIn("9999", json.dumps(report))

    def test_short_premium_and_signed_rebate(self):
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [trade(direction="sell", trade_fee="-0.1")]
        result = cash_ledger(*snapshots(), capture_history(client, 7, START, END), definitions())
        usd = next(b for b in result["balances"] if b["asset"] == "USDC")
        self.assertEqual(usd["confirmed_cash_change"], "100.1")

    def test_settlement_can_explain_candidate_but_not_confirmed_cash(self):
        client = HistoryClient()
        client.results["get_option_settlement_history"]["settlements"] = [{
            "subaccount_id": 7, "expiry": (START + 60000) // 1000, "instrument_name": OPTION,
            "amount": "-2", "settlement_value": "-200", "settlement_price": "100"}]
        report = cash_ledger(*snapshots(), capture_history(client, 7, START, END), definitions())
        candidate = next(e for e in report["entries"] if e["kind"] == "settlement")
        self.assertIn("execution-time-unavailable", candidate["issues"])
        self.assertEqual(candidate["postings"][0]["delta"], "-200")
        self.assertEqual(candidate["status"], "candidate")

    def test_partial_history_nonsettled_and_missing_definition_are_not_cash(self):
        for row, defs in ((trade(batch_status="Settling"), definitions()), (trade(), {})):
            client = HistoryClient()
            client.results["get_trade_history"]["trades"] = [row]
            result = cash_ledger(*snapshots(), capture_history(client, 7, START, END), defs)
            usd = next(b for b in result["balances"] if b["asset"] == "USDC")
            self.assertEqual(usd["confirmed_cash_change"], "0")
            self.assertTrue(result["unresolved"])

    def test_transfer_fee_stays_candidate_and_null_interest_asset_is_unallocated(self):
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [trade(is_transfer=True)]
        client.results["get_interest_history"]["events"] = [{
            "subaccount_id": 7, "timestamp": START + 30000, "asset": None, "interest": "5"}]
        report = cash_ledger(*snapshots(), capture_history(client, 7, START, END), definitions())
        self.assertEqual(len(report["unresolved"]), 2)
        self.assertEqual(next(b for b in report["balances"] if b["asset"] == "USDC")["confirmed_cash_change"], "0")

    def test_spot_trade_posts_asset_and_cash_separately(self):
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [trade(instrument_name="ETH", trade_price="2000")]
        defs = {"ETH": dict(definitions()[OPTION], kind="erc20", base_currency="ETH")}
        report = cash_ledger(*snapshots(), capture_history(client, 7, START, END), defs)
        values = {b["asset"]: b["confirmed_cash_change"] for b in report["balances"]}
        self.assertEqual(values, {"ETH": "1", "USDC": "-2001"})

    def test_universe_mismatch_is_not_a_known_cash_posting(self):
        before, after = snapshots()
        after["venue"]["risk_universe_id"] = 2
        report = cash_ledger(before, after, capture_history(HistoryClient(), 7, START, END), definitions())
        self.assertIn("instrument-risk-universe-unverified", report["entries"][0]["issues"])


class PackageAndLifecycleTests(unittest.TestCase):
    def test_open_packages_are_not_time_filtered_and_signing_material_is_excluded(self):
        client = PackagesClient()
        report = capture_packages(client, 7, START, END)
        self.assertTrue(all(c["complete"] for c in report["coverage"].values()))
        self.assertNotIn("SECRET", json.dumps(report))
        for _, params in client.calls:
            if params.get("status") == "open":
                self.assertNotIn("from_timestamp", params)
        self.assertEqual(report["observations"]["quote_open"][0]["fraction_basis"], "fraction-of-rfq-offered")

    def test_invalid_account_and_fraction_fail_before_accepting_records(self):
        for row in (package(subaccount_id=8), package(filled_pct="1.1"),
                    package(legs=[]), package(last_update_timestamp=1)):
            with self.assertRaises(ValueError):
                normalize_package(row, 7, "rfq")

    def test_package_pagination_budget_and_failure_remain_visible(self):
        client = PackagesClient()
        original = client.read
        def read(method, params):
            if method.endswith("quotes"):
                raise AccountReadError("SECRET", "LOGIN_EXPIRED")
            result = original(method, params)
            result["pagination"] = {"count": 300, "num_pages": 3}
            return result
        client.read = read
        report = capture_packages(client, 7, START, END)
        self.assertFalse(any(c["complete"] for c in report["coverage"].values()))
        self.assertNotIn("SECRET", str(report))
        self.assertEqual(report["coverage"]["quote_open"]["reason"], "LOGIN_EXPIRED")

    def test_partial_fill_cancel_links_settled_quantity_without_inventing_new_fills(self):
        before, after = snapshots()
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [trade(instrument_name="ETH-PERP", trade_amount="0.25")]
        oc = OrdersClient()
        oc.results["get_order_history"]["orders"] = [order(filled_amount="0.75")]
        report = match_trades(before, after, capture_history(client, 7, START, END),
                              capture_orders(oc, 7, START, END), capture_packages(PackagesClient(), 7, START, END))
        result = report["orders"][0]
        self.assertEqual(result["reported_fill_change"], "0.25")
        self.assertEqual(result["fill_residual"], "0.00")
        self.assertEqual(result["status"], "quantity_matched")
        self.assertEqual(result["terminal_state"], "cancelled")

    def test_pending_settlement_is_distinct_from_quantity_match(self):
        before, after = snapshots()
        client = HistoryClient()
        client.results["get_trade_history"]["trades"] = [
            trade(instrument_name="ETH-PERP", trade_amount="0.25", batch_status="Executing")]
        oc = OrdersClient()
        oc.results["get_order_history"]["orders"] = [order(filled_amount="0.75")]
        result = match_trades(before, after, capture_history(client, 7, START, END),
                              capture_orders(oc, 7, START, END), capture_packages(PackagesClient(), 7, START, END))
        self.assertEqual(result["orders"][0]["status"], "quantity_matched")
        self.assertEqual(result["orders"][0]["settled_fill_residual"], "0.25")

    def test_identity_conflict_and_old_baseline_remain_unresolved(self):
        before, after = snapshots()
        del before["open_orders"][0]["filled_amount"]
        result = match_trades(before, after, capture_history(HistoryClient(), 7, START, END),
                              capture_orders(OrdersClient(), 7, START, END),
                              capture_packages(PackagesClient(), 7, START, END))
        self.assertIn("trade-order-identity-conflict", result["orders"][0]["issues"])
        self.assertIn("cumulative-fill-window-unbounded", result["orders"][0]["issues"])

    def test_dependency_graph_preserves_package_edges_and_algo_ambiguity(self):
        oc = OrdersClient()
        oc.results["get_order_history"]["orders"] = [order(quote_id="quote-1", replaced_order_id="old")]
        oc.results["get_algo_orders"] = [order(order_id="algo", order_status="algo_active", algo_type="twap")]
        result = dependencies(capture_orders(oc, 7, START, END),
                              capture_packages(PackagesClient(), 7, START, END))
        self.assertIn({"from": "order:order-1", "to": "quote:quote-1", "relation": "quote-leg",
                       "target_observed": True}, result["edges"])
        self.assertTrue(any(e["reason"] == "child-ids-not-exposed" for e in result["issues"]))
        self.assertFalse(result["complete_order_exposure"])


class RefreshTests(unittest.TestCase):
    def test_interrupted_refresh_keeps_snapshot_and_audit_without_replay(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("interrupted refresh")
            client = Mock(wallet=WALLET)
            client.portfolio.side_effect = snapshots()
            service = AccountOperations(store, Mock())
            service.refresh(sid, 7, client)
            client.read.side_effect = RuntimeError("SECRET")
            with self.assertRaises(RuntimeError):
                service.refresh(sid, 7, client)
            self.assertEqual(len(Portfolios(store).list(sid)), 2)
            rows = store.db.execute("SELECT content FROM artifacts WHERE tool='account_refresh' ORDER BY rowid").fetchall()
            records = [json.loads(r[0]) for r in rows]
            self.assertEqual(records[-1]["status"], "interrupted_or_failed")
            self.assertNotIn("SECRET", str(records))
            self.assertEqual(client.read.call_count, 1)
        finally:
            store.close()

    def test_refresh_saves_baseline_then_linked_report_and_enforces_session(self):
        store = Sessions(":memory:")
        try:
            sid = store.create("refresh")
            hc, oc, pc = HistoryClient(), OrdersClient(), PackagesClient()
            client = Mock(wallet=WALLET)
            client.portfolio.side_effect = snapshots()
            def read(method, params):
                name = method.split("/")[-1]
                if name in hc.results:
                    return hc.read(method, params)
                if name in oc.results:
                    return oc.read(method, params)
                return pc.read(method, params)
            client.read.side_effect = read
            market = Mock()
            market.read.side_effect = lambda method, params: definition(params["instrument_name"])
            service = AccountOperations(store, market)
            baseline = service.refresh(sid, 7, client)
            self.assertEqual(baseline["status"], "baseline_saved")
            result = service.refresh(sid, 7, client)
            report = service.read(sid, result["artifact_id"])
            self.assertEqual(report["before_artifact"], baseline["snapshot"]["artifact_id"])
            self.assertEqual(report["cash"]["entries"][0]["postings"][0]["delta"], "-100")
            self.assertNotIn("SECRET", json.dumps(report))
            with self.assertRaises(ValueError):
                service.read(store.create("other"), result["artifact_id"])
        finally:
            store.close()

    def test_read_allowlist_and_single_account_proof_budget(self):
        proof = WalletOperationsAccount(WALLET, str(START), "0x" + "ab" * 65,
                                        clock=lambda: START / 1000)
        for _ in range(23):
            proof.authentication()
        with self.assertRaises(AccountReadError):
            proof.authentication()
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"result":{}}')
        bound = WalletOperationsAccount(WALLET, str(START), "0x" + "ab" * 65,
                                        opener=opener, clock=lambda: START / 1000)
        bound.read("private/get_subaccount", {"subaccount_id": 7})
        with self.assertRaises(AccountReadError):
            bound.read("private/get_subaccount", {"subaccount_id": 8})
        self.assertEqual(opener.open.call_count, 1)
        signer = Mock()
        signer.sign_timestamp.return_value = "0x" + "ab" * 65
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"result":{"rfqs":[]}}')
        client = DeriveAccount(WALLET, signer, opener, clock=lambda: START / 1000)
        client.read("private/get_rfqs", {"subaccount_id": 7, "status": "open", "page": 1, "page_size": 100})
        for method, params in (
            ("private/send_rfq", {"subaccount_id": 7}),
            ("private/get_quotes", {"subaccount_id": 7}),
            ("private/get_quotes", {"subaccount_id": 7, "status": "open", "page": 3, "page_size": 100}),
        ):
            with self.assertRaises(AccountReadError):
                client.read(method, params)

    def test_browser_operations_proof_cannot_be_used_for_other_purpose(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "account.sqlite")
            store = Sessions(db)
            sid = store.create("refresh")
            store.close()
            market = Mock()
            market.accounts.return_value = {"result": {"wallet": WALLET, "subaccount_ids": [7]}}
            factory = Mock()
            flow = WalletConnection(db, sid, market=market, operations_factory=factory, clock=lambda: START / 1000)
            flow.dispatch("/accounts", {"wallet": WALLET})
            challenge = flow.dispatch("/challenge", {"account": "7", "purpose": "operations"})
            with self.assertRaises(AccountReadError):
                flow.dispatch("/orders", {"id": challenge["id"], "signature": "fake"})
            factory.assert_not_called()
            challenge = flow.dispatch("/challenge", {"account": "7", "purpose": "operations"})
            with patch("options_harness.account_operations.AccountOperations.refresh", return_value={"status": "baseline_saved"}) as refresh:
                flow.dispatch("/refresh", {"id": challenge["id"], "signature": "fake"})
                self.assertEqual(refresh.call_args.args[:2], (sid, 7))

    def test_transaction_lookup_excludes_raw_operation_and_errors(self):
        client = Mock()
        client.read.side_effect = [{"status": "Settled", "transaction_hash": "0xabc",
                                    "data": "SECRET", "error_log": "SECRET"}, URLError("SECRET")]
        report = capture_transactions(client, [{"op_uuid": "a"}, {"op_uuid": "a"}, {"op_uuid": "b"}])
        self.assertEqual(client.read.call_count, 2)
        self.assertEqual(report["records"][0]["status"], "Settled")
        self.assertFalse(report["complete"])
        self.assertNotIn("SECRET", str(report))

    def test_conventions_do_not_turn_numerical_agreement_into_verified_greeks(self):
        result = review(snapshots()[0])
        self.assertTrue(all(c["status"] == "numerically_consistent" for c in result["checks"]))
        self.assertIsNone(result["greeks"]["normalized_totals"])
        self.assertFalse(result["execution_admission"])
