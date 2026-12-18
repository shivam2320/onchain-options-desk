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
        """Return a normalized v1 portfolio snapshot, if supported."""
        ...


class DeriveProtocol:
    name = "derive"
    version = 1

    def __init__(self, client=None):
        self.client = client or Derive()

    def capabilities(self):
        return {
            "protocol": self.name, "interface_version": self.version, "api": "derive-v3",
            "supported": ["instruments", "ticker", "account_discovery", "eth_call_sample"],
            "unsupported": ["portfolio", "margin", "orders", "signing", "settlement"],
            "note": "Adapter support, not the venue's complete feature set. "
                    "Detailed account data requires a separate authenticated adapter.",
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
        raise ValueError("Derive live portfolios are not connected; import an account snapshot")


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
