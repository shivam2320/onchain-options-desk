"""Deterministic analytics tools, independent of any language model."""

import math
from decimal import Decimal

from ..models import ZERO, number


def bounded(value, label, low, high):
    result = float(number(value))
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError("%s must be between %s and %s" % (label, low, high))
    return result


def option_price(args):
    """European Black-Scholes spot model, annualized vol and continuously compounded rate."""
    spot = bounded(args["spot"], "spot", 0.000001, 1e12)
    strike = bounded(args["strike"], "strike", 0.000001, 1e12)
    years = bounded(args["days"], "days", 0.000001, 3650) / 365
    vol = bounded(args["volatility"], "volatility", 0.000001, 5)
    rate = bounded(args.get("rate", "0"), "rate", -1, 1)
    root = math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / (vol * root)
    d2 = d1 - vol * root
    cdf = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    density = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    discount = math.exp(-rate * years)
    if args["kind"] == "C":
        price = spot * cdf(d1) - strike * discount * cdf(d2)
        delta = cdf(d1)
        theta = -spot * density * vol / (2 * root) - rate * strike * discount * cdf(d2)
    else:
        price = strike * discount * cdf(-d2) - spot * cdf(-d1)
        delta = cdf(d1) - 1
        theta = -spot * density * vol / (2 * root) + rate * strike * discount * cdf(-d2)
    return {
        "source": "theoretical-model", "model": "Black-Scholes European spot, zero dividend yield",
        "inputs": args, "premium": max(0, price), "delta": delta,
        "gamma": density / (spot * vol * root),
        "vega_per_vol_point": spot * density * root / 100,
        "theta_per_day": theta / 365,
        "units": "Per one underlying unit. Premium and theta in the spot quote currency; "
                 "delta per unit spot move; gamma per squared unit spot move; "
                 "vega per 1 percentage-point IV increase. ACT/365.",
        "limitations": "Model values are not executable quotes or venue margin. "
                       "No skew, funding basis, transaction costs, or liquidity model.",
    }


def expiry_payoff(args):
    fees = number(args.get("fees", "0"))
    if fees < ZERO:
        raise ValueError("Fees cannot be negative")
    legs = []
    for leg in args["legs"]:
        values = {k: number(leg.get(k, "1")) for k in ("strike", "premium", "quantity", "multiplier")}
        if values["strike"] <= ZERO or values["premium"] < ZERO or values["multiplier"] <= ZERO:
            raise ValueError("Strike/multiplier must be positive and premium nonnegative")
        if values["quantity"] == ZERO:
            raise ValueError("Leg quantity cannot be zero")
        legs.append((leg["kind"], values))
    rows = []
    for raw in args["spots"]:
        spot = number(raw)
        if spot < ZERO:
            raise ValueError("Settlement spot cannot be negative")
        payoff = ZERO
        premium = ZERO
        for kind, leg in legs:
            intrinsic = max(ZERO, spot - leg["strike"] if kind == "C" else leg["strike"] - spot)
            units = leg["quantity"] * leg["multiplier"]
            payoff += units * intrinsic
            premium += units * leg["premium"]
        rows.append({"settlement_spot": str(spot), "payoff": str(payoff),
                     "net_premium_paid": str(premium), "pnl_after_fees": str(payoff - premium - fees)})
    return {
        "source": "expiry-scenario-calculation", "scenarios": rows, "fees": str(fees),
        "assumptions": "All legs share an expiry, underlying and settlement currency. Positive "
                       "quantity is long; negative is short. Premium is per underlying unit.",
        "limitations": "Scenarios are not a worst-case bound. Interim Greeks, margin, liquidation, "
                       "and execution costs beyond the supplied fees are not modeled.",
    }
