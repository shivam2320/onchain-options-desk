"""Authenticated Derive reads. No action signing or write endpoints."""

import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .derive import iso
from .models import number


class AccountReadError(ValueError):
    def __init__(self, message, code="ACCOUNT_READ_FAILED", detail=None):
        super().__init__(message)
        self.code = code
        self.detail = detail


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TimestampSigner:
    """Optional eth-account dependency; signs only decimal millisecond timestamps."""

    def __init__(self, private_key):
        try:
            from eth_account import Account
        except ImportError:
            raise AccountReadError("Install the derive extra: pip install '.[derive]'") from None
        try:
            self._account = Account.from_key(private_key)
        except Exception:
            raise AccountReadError("Invalid DERIVE_SESSION_KEY") from None

    def sign_timestamp(self, timestamp):
        from eth_account.messages import encode_defunct
        if not re.fullmatch(r"[0-9]{13}", timestamp):
            raise AccountReadError("Expected a millisecond timestamp")
        return "0x" + bytes(self._account.sign_message(encode_defunct(text=timestamp)).signature).hex()


class DeriveAccount:
    base = "https://api.derive.xyz/v3/"
    methods = {"private/get_subaccount"}
    history_methods = {
        "private/get_trade_history", "private/get_funding_history",
        "private/get_erc20_transfer_history", "private/get_option_settlement_history",
        "private/get_deposit_history", "private/get_withdrawal_history",
        "private/get_interest_history",
    }
    order_methods = {"private/get_open_orders", "private/get_trigger_orders",
                     "private/get_algo_orders", "private/get_order_history"}
    package_methods = {"private/get_rfqs", "private/get_quotes"}

    def __init__(self, wallet, signer, opener=None, clock=time.time):
        if not isinstance(wallet, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
            raise AccountReadError("DERIVE_WALLET must be a 20-byte hex address")
        self.wallet, self.signer, self.clock = wallet, signer, clock
        self.opener = opener or build_opener(NoRedirect())

    @classmethod
    def from_env(cls):
        wallet = os.environ.get("DERIVE_WALLET")
        key = os.environ.get("DERIVE_SESSION_KEY")
        if not wallet or not key:
            raise AccountReadError("Set DERIVE_WALLET and DERIVE_SESSION_KEY locally before syncing")
        return cls(wallet, TimestampSigner(key))

    def authentication(self):
        ts = str(int(self.clock() * 1000))
        return ts, self.signer.sign_timestamp(ts)

    def read(self, method, params):
        if method not in self.methods | self.history_methods | self.order_methods | self.package_methods:
            raise AccountReadError("Endpoint is not an allowed authenticated read")
        if (not isinstance(params, dict) or type(params.get("subaccount_id")) is not int
                or not 0 <= params["subaccount_id"] < (2**64 if method in self.methods else 2**63)):
            raise AccountReadError("Expected one uint64 subaccount_id")
        allowed = {"subaccount_id"}
        if method in self.package_methods:
            allowed.update(("page", "page_size"))
            if (type(params.get("page")) is not int or not 1 <= params["page"] <= 2
                    or type(params.get("page_size")) is not int or params["page_size"] != 100):
                raise AccountReadError("Package pages are bounded to two pages of 100")
            if params.get("status") == "open":
                allowed.add("status")
            else:
                allowed.update(("from_timestamp", "to_timestamp"))
                start, end = params.get("from_timestamp"), params.get("to_timestamp")
                if (type(start) is not int or type(end) is not int or
                        not 0 <= start <= end < 2**63 or end - start > 31 * 86400000):
                    raise AccountReadError("Package history requires a bounded window")
        if method in (self.history_methods | {"private/get_order_history"}) and method != "private/get_option_settlement_history":
            start, end = ("from_timestamp", "to_timestamp") if method in (
                "private/get_trade_history", "private/get_order_history") else (
                "start_timestamp", "end_timestamp")
            allowed.update((start, end))
            if any(type(params.get(k)) is not int or not 0 <= params[k] < 2**63 for k in (start, end)):
                raise AccountReadError("History requires a bounded millisecond window")
            if not 0 <= params[end] - params[start] <= 31 * 86400 * 1000:
                raise AccountReadError("History window must be at most 31 days")
            if method in ("private/get_trade_history", "private/get_funding_history", "private/get_order_history"):
                allowed.update(("page", "page_size"))
                if (type(params.get("page")) is not int or not 1 <= params["page"] <= 2
                        or params.get("page_size") != 100 or type(params["page_size"]) is not int):
                    raise AccountReadError("History pages are bounded to two pages of 100")
        if set(params) != allowed:
            raise AccountReadError("Unsupported account-read parameters")
        ts, signature = self.authentication()
        if not isinstance(signature, str) or not re.fullmatch(r"0x[0-9a-fA-F]{130}", signature):
            raise AccountReadError("Signer returned an invalid signature")
        request = Request(self.base + method, data=json.dumps(params).encode(), headers={
            "Content-Type": "application/json", "User-Agent": "options-harness/0.2",
            "X-DeriveWallet": self.wallet,
            "X-DeriveTimestamp": ts, "X-DeriveSignature": signature,
        })
        try:
            with self.opener.open(request, timeout=20) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise AccountReadError("Derive account response exceeds 2 MB", "VENUE_RESPONSE_INVALID")
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise AccountReadError("Invalid Derive account response", "VENUE_RESPONSE_INVALID")
            if payload.get("error") is not None:
                # Never return the remote error body: it may echo headers or inputs.
                error = payload["error"]
                code = error.get("code") if isinstance(error, dict) else None
                detail = "venue-code:%d" % code if type(code) is int and abs(code) < 1000000 else None
                raise AccountReadError("Derive rejected the read; check key registration, expiry, scope and account access",
                                       "VENUE_REJECTED", detail)
            expected = list if method == "private/get_algo_orders" else dict
            if not isinstance(payload.get("result"), expected):
                raise AccountReadError("Missing Derive account result", "VENUE_RESPONSE_INVALID")
            return payload["result"]
        except HTTPError as error:
            raise AccountReadError("Derive account read returned HTTP %s" % error.code,
                                   "VENUE_HTTP_ERROR", "http:%d" % error.code) from None
        except (URLError, TimeoutError, OSError):
            raise AccountReadError("Derive account endpoint could not be reached", "VENUE_UNREACHABLE") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise AccountReadError("Invalid Derive account JSON", "VENUE_RESPONSE_INVALID") from None

    def portfolio(self, account):
        started = self.clock()
        result = self.read("private/get_subaccount", {"subaccount_id": account})
        received = self.clock()
        try:
            return normalize_account(result, account, self.wallet, iso(started), iso(received))
        except KeyError as error:
            expected = {"subaccount_id", "failed_to_fetch", "collaterals", "positions", "open_orders",
                        "asset_name", "currency", "amount", "mark_value", "instrument_type",
                        "instrument_name", "mark_price", "delta", "gamma", "vega", "theta",
                        "unrealized_pnl", "pending_funding", "filled_amount", "direction", "order_id",
                        "limit_price", "order_status", "order_type", "is_under_liquidation",
                        "margin_type", "subaccount_value", "positions_value", "collaterals_value",
                        "initial_margin", "maintenance_margin", "open_orders_margin"}
            field = error.args[0]
            detail = "missing-field:" + field if isinstance(field, str) and field in expected else None
            raise AccountReadError("Derive response is missing an expected field",
                                   "VENUE_SCHEMA_MISMATCH", detail) from None
        except (TypeError, ValueError):
            raise AccountReadError("Derive account response failed validation; no snapshot saved",
                                   "VENUE_SCHEMA_MISMATCH") from None


class WalletProofAccount(DeriveAccount):
    """One fresh browser login proof, never a signing key or reusable session."""

    def __init__(self, wallet, timestamp, signature, opener=None, clock=time.time):
        super().__init__(wallet, None, opener, clock)
        if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{13}", timestamp):
            raise AccountReadError("Invalid login timestamp", "LOGIN_INVALID")
        if not isinstance(signature, str) or not re.fullmatch(r"0x[0-9a-fA-F]{130}", signature):
            raise AccountReadError("Invalid wallet login signature", "LOGIN_INVALID")
        self._timestamp, self._signature = timestamp, signature

    def authentication(self):
        age = self.clock() * 1000 - int(self._timestamp)
        if not 0 <= age <= 60_000 or self._signature is None:
            raise AccountReadError("Wallet login expired or already used; approve a new login", "LOGIN_EXPIRED")
        signature, self._signature = self._signature, None
        return self._timestamp, signature


class WalletHistoryAccount(WalletProofAccount):
    """A single activity operation, bounded to nine reads within the login's lifetime."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._remaining = 9

    def read(self, method, params):
        if method not in self.history_methods:
            raise AccountReadError("This proof is limited to activity history")
        return super().read(method, params)

    def authentication(self):
        age = self.clock() * 1000 - int(self._timestamp)
        if not 0 <= age <= 60_000 or self._remaining <= 0:
            raise AccountReadError("Activity login expired or request budget reached", "LOGIN_EXPIRED")
        self._remaining -= 1
        return self._timestamp, self._signature


class WalletOrderAccount(WalletHistoryAccount):
    """One order-evidence operation: three current reads and at most two history pages."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._remaining = 5

    def read(self, method, params):
        if method not in self.order_methods:
            raise AccountReadError("This proof is limited to order evidence")
        return DeriveAccount.read(self, method, params)


class WalletOperationsAccount(WalletHistoryAccount):
    """One account refresh: snapshot, history, orders and RFQ reads within 60 seconds."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._remaining = 23
        self._account = None

    def read(self, method, params):
        account = params.get("subaccount_id") if isinstance(params, dict) else None
        if self._account is not None and account != self._account:
            raise AccountReadError("Refresh proof is bound to one account")
        if type(account) is not int:
            raise AccountReadError("Refresh requires a subaccount")
        self._account = account
        return DeriveAccount.read(self, method, params)


def normalize_account(raw, account, wallet, started_at, received_at):
    """Whitelist response fields; order signatures and unknown fields never persist."""
    if type(raw["subaccount_id"]) is not int or raw["subaccount_id"] != account:
        raise ValueError("Wrong account")
    if raw["failed_to_fetch"] is not False:
        raise ValueError("Account fetch incomplete")

    def text(item, key):
        value = item[key]
        if not isinstance(value, str) or not value or len(value) > 200:
            raise ValueError("Invalid string")
        return value

    def decimal(item, key):
        return str(number(item[key]))

    def rows(key):
        value = raw[key]
        if not isinstance(value, list) or len(value) > 1000 or any(not isinstance(i, dict) for i in value):
            raise ValueError("Invalid account collection")
        return value

    balances = []
    for item in rows("collaterals"):
        balances.append({
            "asset": text(item, "asset_name"), "currency": text(item, "currency"),
            "quantity": decimal(item, "amount"),
            "venue_mark_value": decimal(item, "mark_value"),
            "accounting": {k: decimal(item, k) for k in (
                "pending_interest", "cumulative_interest", "total_fees", "realized_pnl",
            ) if k in item},
        })
    positions = []
    for item in rows("positions"):
        kind = text(item, "instrument_type")
        if kind not in ("option", "perp", "erc20"):
            raise ValueError("Unsupported position type")
        positions.append({
            "instrument": text(item, "instrument_name"), "kind": kind,
            "quantity": decimal(item, "amount"), "mark": decimal(item, "mark_price"),
            "venue_mark_value": decimal(item, "mark_value"),
            "venue_greeks": {k: decimal(item, k) for k in ("delta", "gamma", "vega", "theta")},
            "unrealized_pnl": decimal(item, "unrealized_pnl"),
            "pending_funding": decimal(item, "pending_funding"),
            "accounting": {k: decimal(item, k) for k in (
                "average_price", "average_price_excl_fees", "realized_pnl", "realized_pnl_excl_fees",
                "unrealized_pnl_excl_fees", "total_fees", "net_settlements", "cumulative_funding",
            ) if k in item},
        })
    orders = []
    for item in rows("open_orders"):
        quantity, filled = number(item["amount"]), number(item["filled_amount"])
        if quantity < 0 or filled < 0 or filled > quantity:
            raise ValueError("Invalid order amounts")
        side = text(item, "direction")
        if side not in ("buy", "sell"):
            raise ValueError("Invalid order side")
        orders.append({
            "id": text(item, "order_id"), "instrument": text(item, "instrument_name"),
            "side": side, "remaining": str(quantity - filled),
            "limit_price": decimal(item, "limit_price"),
            "status": text(item, "order_status"), "type": text(item, "order_type"),
            "amount": str(quantity), "filled_amount": str(filled),
        })
    for collection, key in ((balances, "asset"), (positions, "instrument"), (orders, "id")):
        if len({item[key] for item in collection}) != len(collection):
            raise ValueError("Duplicate account entries")
    if type(raw["is_under_liquidation"]) is not bool:
        raise ValueError("Invalid liquidation flag")
    identifiers = {}
    for key in ("manager_id", "risk_universe_id"):
        if key in raw:
            if type(raw[key]) is not int or not 0 <= raw[key] < 2**32:
                raise ValueError("Invalid venue identifier")
            identifiers[key] = raw[key]
    return {
        "schema_version": 2, "protocol": "derive", "account": str(account), "wallet": wallet,
        # Local request start is a conservative age bound, not a venue feed timestamp.
        "observed_at": started_at, "received_at": received_at, "complete": True,
        "timestamp_basis": "local-request-window; underlying feed timestamps unavailable",
        "balances": balances, "positions": positions, "open_orders": orders,
        "venue": {
            **identifiers,
            "margin_type": text(raw, "margin_type"), "is_under_liquidation": raw["is_under_liquidation"],
            **{k: decimal(raw, k) for k in (
                "subaccount_value", "positions_value", "collaterals_value",
                "initial_margin", "maintenance_margin", "open_orders_margin",
            )},
        },
        "coverage": "Collections returned by private/get_subaccount; trigger/algo/RFQ orders "
                    "are not separately reconciled.",
    }
