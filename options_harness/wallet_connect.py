"""Loopback browser handoff for one-shot Derive account reads."""

import json
import re
import secrets
import sqlite3
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .agent.sessions import Sessions, RunBusy
from .derive_account import WalletProofAccount, WalletHistoryAccount, WalletOrderAccount, WalletOperationsAccount, AccountReadError
from .portfolio import Portfolios
from .protocols import DeriveProtocol
from .reconciliation import Reconciliation
from .order_evidence import OrderEvidence


class WalletConnection:
    def __init__(self, db, session_id, market=None, account_factory=WalletProofAccount, clock=time.time,
                  history_factory=WalletHistoryAccount, order_factory=WalletOrderAccount,
                  operations_factory=WalletOperationsAccount):
        self.db, self.session_id = db, session_id
        self.market = market or DeriveProtocol()
        self.account_factory, self.clock = account_factory, clock
        self.history_factory = history_factory
        self.order_factory = order_factory
        self.operations_factory = operations_factory
        self.wallet, self.accounts, self.challenge = None, set(), None

    def dispatch(self, path, body):
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        if path == "/accounts":
            self.wallet, self.accounts, self.challenge = None, set(), None
            wallet = body.get("wallet")
            if not isinstance(wallet, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
                raise ValueError("Connect an Ethereum wallet")
            result = self.market.accounts(wallet)["result"]
            if str(result.get("wallet", "")).lower() != wallet.lower():
                raise ValueError("Account discovery returned a different wallet")
            accounts = result["subaccount_ids"]
            if (not isinstance(accounts, list) or len(accounts) > 1000
                    or any(type(a) is not int or not 0 <= a <= 2**53 - 1 for a in accounts)):
                raise ValueError("Account discovery returned unsupported identifiers")
            self.wallet, self.accounts = wallet, set(accounts)
            return {"wallet": wallet, "accounts": [str(a) for a in sorted(self.accounts)]}
        if path == "/challenge":
            account = body.get("account")
            if not isinstance(account, str) or not account.isascii() or not account.isdigit():
                raise ValueError("Select a discovered subaccount")
            account = int(account)
            if self.wallet is None or account not in self.accounts:
                raise ValueError("Connect your wallet and select its subaccount")
            purpose = body.get("purpose", "snapshot")
            if purpose not in ("snapshot", "activity", "orders", "operations"):
                raise ValueError("Unsupported login purpose")
            artifact_id = None
            if purpose in ("activity", "orders"):
                sessions = Sessions(self.db)
                try:
                    artifact_id = body.get("artifact_id")
                    _, after = Reconciliation(sessions).pair(self.session_id, artifact_id)
                    if (after["snapshot"]["account"] != str(account)
                            or after["snapshot"]["wallet"].lower() != self.wallet.lower()):
                        raise ValueError("Selected account does not match activity snapshot")
                except ValueError:
                    raise AccountReadError("Two recent snapshots of the connected account are required",
                                           "ACTIVITY_BASELINE_REQUIRED") from None
                finally:
                    sessions.close()
            self.challenge = {"wallet": self.wallet, "account": account,
                              "timestamp": str(int(self.clock() * 1000)),
                              "id": secrets.token_urlsafe(24), "purpose": purpose, "artifact_id": artifact_id}
            return dict(self.challenge)
        if path in ("/sync", "/reconcile", "/orders", "/refresh"):
            challenge, self.challenge = self.challenge, None
            if challenge is None or body.get("id") != challenge["id"]:
                raise AccountReadError("Request a new wallet login", "LOGIN_REQUIRED")
            if not 0 <= self.clock() * 1000 - int(challenge["timestamp"]) <= 60_000:
                raise AccountReadError("Login expired; approve a new wallet login", "LOGIN_EXPIRED")
            activity = path == "/reconcile"
            orders = path == "/orders"
            operations = path == "/refresh"
            if challenge["purpose"] != ("operations" if operations else "orders" if orders else "activity" if activity else "snapshot"):
                raise AccountReadError("Request a new login for this operation", "LOGIN_REQUIRED")
            factory = self.operations_factory if operations else self.order_factory if orders else self.history_factory if activity else self.account_factory
            client = factory(challenge["wallet"], challenge["timestamp"], body.get("signature"))
            sessions = Sessions(self.db)
            try:
                if operations:
                    from .account_operations import AccountOperations
                    return AccountOperations(sessions).refresh(self.session_id, challenge["account"], client)
                if orders:
                    return OrderEvidence(sessions).run(self.session_id, challenge["artifact_id"], client)
                if activity:
                    return Reconciliation(sessions).run(self.session_id, challenge["artifact_id"], client)
                return Portfolios(sessions).sync(
                    self.session_id, DeriveProtocol(account_client=client), challenge["account"])
            finally:
                sessions.close()
        raise ValueError("Unknown wallet endpoint")


class WalletServer(HTTPServer):
    def __init__(self, connection, port=0):
        super().__init__(("127.0.0.1", port), WalletHandler)
        self.connection = connection
        self.token = secrets.token_urlsafe(32)
        self.origin = "http://127.0.0.1:%d" % self.server_port

    def handle_error(self, request, client_address):
        # Default HTTPServer tracebacks can include request handling context.
        pass


class WalletHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args):
        pass

    def reply(self, status, content, kind="application/json"):
        data = content.encode() if isinstance(content, str) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host") == self.server.origin.removeprefix("http://")

    def do_GET(self):
        if not self.valid_host():
            return self.reply(403, {"error": "Invalid local host"})
        files = {"/": ("index.html", "text/html; charset=utf-8"),
                 "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                 "/style.css": ("style.css", "text/css; charset=utf-8")}
        if self.path not in files:
            return self.reply(404, {"error": "Not found"})
        name, kind = files[self.path]
        self.reply(200, (Path(__file__).parent / "wallet_ui" / name).read_text(), kind)

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != self.server.origin
                or not secrets.compare_digest(self.headers.get("X-Wallet-Token", ""), self.server.token)):
            return self.reply(403, {"error": "Open the wallet link from the terminal", "code": "LOCAL_ACCESS_DENIED"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (not 0 < length <= 4096 or self.headers.get("Content-Type") != "application/json"
                    or self.headers.get("Transfer-Encoding")):
                return self.reply(400, {"error": "Invalid request"})
            body = json.loads(self.rfile.read(length))
            result = self.server.connection.dispatch(self.path, body)
        except AccountReadError as error:
            return self.reply(400, {"code": error.code, "detail": error.detail, "stage": self.path})
        except RunBusy:
            return self.reply(409, {"code": "SESSION_BUSY", "stage": self.path})
        except sqlite3.Error:
            return self.reply(500, {"code": "STORAGE_FAILED", "stage": self.path})
        except Exception:
            # Remote errors, wallet proofs, and request bodies never reach logs or responses.
            return self.reply(400, {"code": "REQUEST_FAILED",
                                   "stage": self.path if self.path in ("/accounts", "/challenge", "/sync", "/reconcile", "/orders", "/refresh") else "unknown"})
        self.reply(200, result)


def connect(db, session_id=None, open_browser=True):
    if str(db) == ":memory:":
        raise ValueError("Wallet connection requires a persistent session database")
    sessions = Sessions(db)
    try:
        if session_id:
            sessions.require(session_id)
        else:
            session_id = sessions.create("Derive wallet connection")
    finally:
        sessions.close()
    server = WalletServer(WalletConnection(db, session_id))
    url = server.origin + "/#token=" + server.token
    print("Open this link in a browser with your Ethereum wallet extension:\n" + url, flush=True)
    print("Session: %s\nStop with Ctrl+C. Each sync requires a new wallet login." % session_id, flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
