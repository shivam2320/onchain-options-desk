"""Read-only Derive V3 adapter. No credentials or order submission."""

import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from .models import number


class Derive:
    base = "https://api.derive.xyz/v3/"

    def read(self, method, params=None):
        if not method.startswith("public/get_"):
            raise ValueError("Only public read endpoints are supported")
        request = Request(
            self.base + method, data=json.dumps(params or {}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "options-harness/0.1"},
        )
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
        if "error" in result:
            raise ValueError("Derive API error: %s" % result["error"])
        return result["result"]

    def capture(self, limit=12):
        if not 1 <= limit <= 50:
            raise ValueError("Capture limit must be between 1 and 50")
        now = int(self.read("public/get_time")) / 1000
        perp = self.read("public/get_ticker", {"instrument_name": "ETH-PERP"})
        spot = number(perp["I"])
        instruments = []
        page = 1
        while True:
            result = self.read("public/get_all_instruments", {
                "expired": False, "instrument_type": "option", "currency": "ETH",
                "page": page, "page_size": 100,
            })
            instruments.extend(result["instruments"])
            if page >= result["pagination"]["num_pages"]:
                break
            page += 1
            if page > 100:
                raise ValueError("Instrument pagination exceeded 100 pages")
        eligible = [
            i for i in instruments
            if i["is_active"] and i["option_details"]["option_type"] == "C"
            and 7 * 86400 <= i["option_details"]["expiry"] - now <= 30 * 86400
        ]
        eligible.sort(key=lambda i: (abs(number(i["option_details"]["strike"]) / spot - 1),
                                     i["option_details"]["expiry"], i["instrument_name"]))
        quotes = []
        for i in eligible[:limit]:
            t = self.read("public/get_ticker", {"instrument_name": i["instrument_name"]})
            pricing = t.get("option_pricing")
            if pricing is None:
                raise ValueError("Missing option pricing for %s" % i["instrument_name"])
            quotes.append({
                "instrument": i["instrument_name"], "underlying": "ETH", "kind": "C",
                "strike": i["option_details"]["strike"],
                "expiry": iso(i["option_details"]["expiry"]),
                "observed_at": iso(int(t["t"]) / 1000),
                "bid": t["b"], "bid_size": t["B"], "ask": t["a"], "ask_size": t["A"],
                "mark": t["M"], "spot": t["I"], "iv": pricing["i"],
                "amount_step": i["amount_step"], "minimum_amount": i["minimum_amount"],
                # Derive options are quoted per unit of underlying, not equity lots.
                "multiplier": "1", "taker_fee_rate": i["taker_fee_rate"],
                "fee_cap": i["mark_price_fee_rate_cap"], "base_fee": i["base_fee"],
            })
        return {"schema_version": 1, "source": "derive-v3",
                "observed_at": iso(int(self.read("public/get_time")) / 1000), "quotes": quotes}


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
