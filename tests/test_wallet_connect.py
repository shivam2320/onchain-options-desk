import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from options_harness.agent.sessions import Sessions
from options_harness.derive_account import AccountReadError, WalletProofAccount
from options_harness.wallet_connect import WalletConnection, WalletServer
from test_derive_account import AT, WALLET, response
from options_harness.derive_account import normalize_account


class WalletFlowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = str(Path(self.directory.name) / "agent.sqlite")
        store = Sessions(self.db)
        self.sid = store.create("wallet")
        store.close()
        self.market = Mock()
        self.market.accounts.return_value = {"result": {"wallet": WALLET, "subaccount_ids": [7, 9]}}
        self.factory = Mock()
        self.factory.return_value.portfolio.return_value = normalize_account(response(), 7, WALLET, AT, AT)
        self.at = 1797595200
        self.flow = WalletConnection(self.db, self.sid, self.market, self.factory, lambda: self.at)

    def tearDown(self):
        self.directory.cleanup()

    def challenge(self):
        accounts = self.flow.dispatch("/accounts", {"wallet": WALLET})
        self.assertEqual(accounts["accounts"], ["7", "9"])
        return self.flow.dispatch("/challenge", {"account": "7"})

    def test_discover_login_sync_and_no_proof_persistence(self):
        challenge = self.challenge()
        proof = "0x" + "ab" * 65
        result = self.flow.dispatch("/sync", {"id": challenge["id"], "signature": proof})
        self.assertEqual(result["source"], "derive-authenticated")
        self.factory.assert_called_once_with(WALLET, challenge["timestamp"], proof)
        store = Sessions(self.db)
        try:
            content = store.db.execute("SELECT content FROM artifacts").fetchone()[0]
            self.assertNotIn(proof, content)
            self.assertNotIn(challenge["id"], content)
        finally:
            store.close()
        with self.assertRaises(ValueError):
            self.flow.dispatch("/sync", {"id": challenge["id"], "signature": proof})
        self.assertEqual(self.factory.call_count, 1)

    def test_expired_proof_and_unowned_account_do_not_dispatch(self):
        challenge = self.challenge()
        with self.assertRaises(ValueError):
            self.flow.dispatch("/challenge", {"account": "8"})
        self.at += 61
        with self.assertRaises(ValueError):
            self.flow.dispatch("/sync", {"id": challenge["id"], "signature": "anything"})
        self.factory.assert_not_called()

    def test_reconnect_discards_old_challenge(self):
        challenge = self.challenge()
        self.flow.dispatch("/accounts", {"wallet": WALLET})
        with self.assertRaises(ValueError):
            self.flow.dispatch("/sync", {"id": challenge["id"], "signature": "anything"})
        self.factory.assert_not_called()

    def test_discovery_identity_and_safe_integer_validation(self):
        self.market.accounts.return_value = {"result": {"wallet": "different", "subaccount_ids": [7]}}
        with self.assertRaises(ValueError):
            self.flow.dispatch("/accounts", {"wallet": WALLET})
        self.market.accounts.return_value = {"result": {"wallet": WALLET, "subaccount_ids": [2**53]}}
        with self.assertRaises(ValueError):
            self.flow.dispatch("/accounts", {"wallet": WALLET})

    def test_loopback_http_boundaries(self):
        server = WalletServer(self.flow)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def request(method, path, headers=None, data=None):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                connection.request(method, path, data, headers or {})
                response = connection.getresponse()
                result = response.status, dict(response.getheaders()), response.read().decode()
                connection.close()
                return result
            status, headers, page = request("GET", "/")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertNotIn(server.token, page)
            self.assertEqual(request("GET", "/", {"Host": "attacker.example"})[0], 403)
            headers = {"Content-Type": "application/json", "Origin": server.origin,
                       "X-Wallet-Token": server.token}
            body = json.dumps({"wallet": WALLET})
            self.assertEqual(request("POST", "/accounts", {"Content-Type": "application/json"}, body)[0], 403)
            bad_origin = dict(headers, Origin="https://attacker.example")
            self.assertEqual(request("POST", "/accounts", bad_origin, body)[0], 403)
            self.assertEqual(request("POST", "/accounts", headers, body)[0], 200)
            self.assertEqual(request("POST", "/accounts", headers, "x" * 4097)[0], 400)
            challenge = json.loads(request("POST", "/challenge", headers, '{"account":"7"}')[2])
            self.factory.side_effect = AccountReadError(
                "SECRET must not be shown", "VENUE_HTTP_ERROR", "http:401")
            failed = request("POST", "/sync", headers,
                             json.dumps({"id": challenge["id"], "signature": "SECRET"}))
            self.assertEqual(json.loads(failed[2])["code"], "VENUE_HTTP_ERROR")
            self.assertNotIn("SECRET", failed[2])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


class ProofTransportTests(unittest.TestCase):
    def test_signed_timestamp_preserved_and_proof_consumed(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps({"result": response()}).encode())
        account = WalletProofAccount(WALLET, "1797595200000", "0x" + "ab" * 65,
                                     opener=opener, clock=lambda: 1797595205)
        account.portfolio(7)
        headers = {k.lower(): v for k, v in opener.open.call_args[0][0].header_items()}
        self.assertEqual(headers["x-derivetimestamp"], "1797595200000")
        with self.assertRaises(AccountReadError):
            account.portfolio(7)
        self.assertEqual(opener.open.call_count, 1)

    def test_stale_future_and_malformed_proofs(self):
        for ts in ("1797595100000", "1797595300000"):
            opener = Mock()
            account = WalletProofAccount(WALLET, ts, "0x" + "ab" * 65,
                                         opener=opener, clock=lambda: 1797595200)
            with self.assertRaises(AccountReadError):
                account.portfolio(7)
            opener.open.assert_not_called()
        with self.assertRaises(AccountReadError):
            WalletProofAccount(WALLET, "1797595200000", "bad")


if __name__ == "__main__":
    unittest.main()
