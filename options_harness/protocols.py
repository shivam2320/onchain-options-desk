"""Versioned read interfaces; capabilities describe implemented adapter support."""

from typing import Protocol

from .derive import Derive, iso


class ReadProtocol(Protocol):
    name: str
    version: int

    def capabilities(self) -> dict:
        ...

    def instruments(self, currency: str, page: int = 1) -> dict:
        ...

    def ticker(self, instrument: str) -> dict:
        ...

    def accounts(self, wallet: str) -> dict:
        ...

    def portfolio(self, account: str) -> dict:
        """Return a versioned portfolio snapshot, if configured."""
        ...


class DeriveProtocol:
    name = "derive"
    version = 1

    def __init__(self, client=None, account_client=None):
        self.client = client or Derive()
        self.account_client = account_client

    def capabilities(self):
        return {
            "protocol": self.name, "interface_version": self.version, "api": "derive-v3",
            "supported": ["instruments", "ticker", "account_discovery", "eth_call_sample"] +
                         (["portfolio"] if self.account_client else []),
            "unsupported": ([] if self.account_client else ["portfolio"]) +
                           ["margin", "orders", "signing", "settlement"],
            "note": "Adapter support, not the venue's complete feature set. "
                    "Portfolio reads require an injected authenticated account client.",
        }

    def instruments(self, currency, page=1):
        return {"source": "derive-v3", "result": self.client.read("public/get_all_instruments", {
            "currency": currency, "expired": False, "instrument_type": "option",
            "page": page, "page_size": 25,
        })}

    def ticker(self, instrument):
        t = self.client.read("public/get_ticker", {"instrument_name": instrument})
        return {
            "source": "derive-v3", "instrument": instrument,
            "observed_at": iso(int(t["t"]) / 1000),
            "bid": t["b"], "bid_size": t["B"], "ask": t["a"], "ask_size": t["A"],
            "mark": t["M"], "index": t["I"], "option_pricing": t.get("option_pricing"),
            "note": "Zero price or size means that side is unavailable. "
                    "option_pricing: i=IV, d=delta, g=gamma, v=vega, t=theta, f=forward.",
        }

    def accounts(self, wallet):
        import re
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
            raise ValueError("Wallet must be a 20-byte hex address")
        return {"source": "derive-v3", "result": self.client.read(
            "public/get_subaccounts", {"wallet": wallet})}

    def portfolio(self, account):
        if self.account_client is None:
            raise ValueError("Derive account client is not configured; use the operator portfolio sync command")
        return self.account_client.portfolio(account)


class Protocols:
    def __init__(self, adapters=()):
        self.adapters = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter):
        if adapter.version != 1:
            raise ValueError("Unsupported protocol interface version")
        if adapter.name in self.adapters:
            raise ValueError("Duplicate protocol: " + adapter.name)
        self.adapters[adapter.name] = adapter

    def get(self, name):
        if name not in self.adapters:
            raise ValueError("Protocol not connected: " + name)
        return self.adapters[name]

    def catalog(self):
        return [adapter.capabilities() for adapter in self.adapters.values()]
