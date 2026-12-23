"""Source-attributed venue conventions and numerical consistency checks."""

from .models import ZERO, number


SOURCES = {
    "schema": "https://docs.derive.xyz/openapi.json",
    "settlement": "https://docs.derive.xyz/settlement",
    "funding": "https://docs.derive.xyz/reference/post_private-get-funding-history",
    "fees": "https://docs.derive.xyz/reference/private-get_trade_history",
    "margin": "https://docs.derive.xyz/api-reference/subaccounts/privateget_margin",
    "algos": "https://docs.derive.xyz/api-reference/orderbook/privateget_open_orders",
}


def review(snapshot):
    venue = snapshot["venue"]
    checks = []
    for field, observed in (
        ("collaterals_value", sum((number(b["venue_mark_value"]) for b in snapshot["balances"]), ZERO)),
        ("positions_value", sum((number(p["venue_mark_value"]) for p in snapshot["positions"]), ZERO)),
        ("subaccount_value", number(venue["collaterals_value"]) + number(venue["positions_value"])),
    ):
        reported = number(venue[field])
        checks.append({"field": field, "component_sum": str(observed), "reported": str(reported),
                       "residual": str(reported - observed),
                       "status": "numerically_consistent" if reported == observed else "requires_explanation"})
    return {"version": "derive-conventions-2026-12-22", "sources": SOURCES,
            "documented": {
                "margin": "Net MtM minus requirement; positive is a buffer, not spendable cash.",
                "margin_parameters": "Initial/open-order margin use manager parameters; delayed-liquidation overrides can differ.",
                "option_settlement": "Cash asset of the hosting universe; current documented cash asset is USDC.",
                "perp_settlement": "Funding history reports signed funding and PnL cashflows.",
                "trade_fee": "Includes base/unit fees and extra_fee; do not add extra_fee a second time.",
                "algo": "IOC slices never rest on the book; parent filled_amount is cumulative.",
            },
            "checks": checks,
            "greeks": {"status": "units-not-verified",
                       "reason": "The v3 Position schema does not specify per-contract versus position scale, vega bump or theta time unit.",
                       "normalized_totals": None},
            "valuation": {"status": "venue-native",
                          "note": "Component comparisons are diagnostics, not independently reconstructed NAV. Perp mark_value is not notional."},
            "execution_admission": False}
