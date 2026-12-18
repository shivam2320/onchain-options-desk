"""Synthetic observations demonstrate mechanics, not historical performance."""

from copy import deepcopy


def snapshots():
    quote = {
        "instrument": "ETH-20270115-3000-C", "underlying": "ETH", "kind": "C",
        "strike": "3000", "expiry": "2027-01-15T08:00:00+00:00",
        "observed_at": "2026-12-18T12:00:00+00:00",
        "bid": "95", "bid_size": "10", "ask": "100", "ask_size": "10",
        "mark": "97", "spot": "3000", "iv": "0.55", "amount_step": "0.1",
        "minimum_amount": "0.1", "multiplier": "1", "taker_fee_rate": "0.0003",
        "fee_cap": "0.125", "base_fee": "0.5",
    }
    first = {"schema_version": 1, "source": "synthetic",
             "observed_at": quote["observed_at"], "quotes": [quote]}
    second = deepcopy(first)
    second["observed_at"] = "2026-12-19T12:00:00+00:00"
    second["quotes"][0].update(
        observed_at=second["observed_at"], bid="140", ask="145", mark="142", spot="3200",
    )
    return [first, second]
