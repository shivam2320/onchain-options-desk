"""Explicit-assumption price/IV stress models, never venue margin or fill simulation."""

from datetime import datetime, timedelta, timezone

from .agent.analytics import option_price, bounded
from .agent.tools import object_schema, validate
from .models import ZERO, number, timestamp
from .portfolio import Portfolios


TEXT = {"type": "string", "minLength": 1, "maxLength": 100}
DECIMAL = {"type": "string", "minLength": 1, "maxLength": 64}
CONTRACT = object_schema({
    "instrument": TEXT, "spot": DECIMAL, "volatility": DECIMAL, "rate": DECIMAL,
    "model": {"type": "string", "enum": ["european_option", "linear_perp"]},
    "underlying": TEXT, "currency": TEXT, "multiplier": DECIMAL,
    "kind": {"type": "string", "enum": ["C", "P"]}, "strike": DECIMAL, "expiry": TEXT,
}, ["instrument", "spot"])
COLLATERAL = object_schema({
    "asset": TEXT, "underlying": TEXT, "currency": TEXT, "spot": DECIMAL,
}, ["asset", "underlying", "currency", "spot"])
SHOCK = object_schema({
    "underlying": TEXT, "spot_change": DECIMAL, "iv_change": DECIMAL,
}, ["underlying", "spot_change", "iv_change"])
SCENARIO = object_schema({
    "name": TEXT, "days_forward": DECIMAL,
    "shocks": {"type": "array", "items": SHOCK, "minItems": 0, "maxItems": 100},
}, ["name", "days_forward", "shocks"])
STRESS_SPEC = object_schema({
    "contracts": {"type": "array", "items": CONTRACT, "minItems": 0, "maxItems": 100},
    "collateral": {"type": "array", "items": COLLATERAL, "minItems": 0, "maxItems": 100},
    "scenarios": {"type": "array", "items": SCENARIO, "minItems": 1, "maxItems": 20},
}, ["contracts", "collateral", "scenarios"])


def contract_inputs(snapshot, inputs):
    positions = {p["instrument"]: p for p in snapshot["positions"]}
    resolved = {}
    for item in inputs:
        name = item["instrument"]
        if name in resolved or name not in positions:
            raise ValueError("Duplicate or unknown snapshot instrument: " + name)
        position = positions[name]
        c = dict(item)
        if snapshot["schema_version"] == 1:
            metadata = {k: position[k] for k in ("underlying", "currency", "multiplier", "kind", "strike", "expiry")}
            metadata["model"] = "european_option"
            for key, expected in metadata.items():
                if key in c:
                    actual = c[key]
                    if key in ("strike", "multiplier"):
                        matches = number(actual) == number(expected)
                    elif key == "expiry":
                        matches = timestamp(actual) == timestamp(expected)
                    else:
                        matches = actual == expected
                    if not matches:
                        raise ValueError("Contract assumption conflicts with snapshot: " + key)
            c.update(metadata)
        else:
            required = {"model", "underlying", "currency", "multiplier"}
            if not required <= set(c):
                raise ValueError("Authenticated positions require explicit model, underlying, currency and multiplier")
            expected_kind = "option" if c["model"] == "european_option" else "perp"
            if position["kind"] != expected_kind:
                raise ValueError("Model does not match the snapshot position type")
        bounded(c["spot"], "spot", 0.000001, 1e12)
        if number(c["multiplier"]) <= ZERO:
            raise ValueError("Multiplier must be positive")
        if c["model"] == "european_option":
            if not {"kind", "strike", "expiry", "volatility", "rate"} <= set(c):
                raise ValueError("Options require kind, strike, expiry, volatility and rate")
            bounded(c["strike"], "strike", 0.000001, 1e12)
            bounded(c["volatility"], "volatility", 0.000001, 5)
            bounded(c["rate"], "rate", -1, 1)
            timestamp(c["expiry"])
        elif any(k in c for k in ("kind", "strike", "expiry", "volatility", "rate")):
            raise ValueError("Linear perpetual assumptions must not include option pricing fields")
        c["quantity"] = str(number(position["quantity"]))
        resolved[name] = c
    return resolved


def model_price(c, at, spot, volatility):
    days = number((timestamp(c["expiry"]) - at).total_seconds()) / number(86400)
    if days <= ZERO:
        intrinsic = max(ZERO, spot - number(c["strike"]) if c["kind"] == "C" else number(c["strike"]) - spot)
        return intrinsic, "expiry-intrinsic-proxy"
    value = option_price({"kind": c["kind"], "spot": str(spot), "strike": c["strike"],
                          "days": str(days), "volatility": str(volatility), "rate": c["rate"]})
    return number(value["premium"]), "Black-Scholes"


def stress(snapshot, spec, now=None):
    validate(spec, STRESS_SPEC)
    if snapshot["schema_version"] not in (1, 2):
        raise ValueError("Unsupported snapshot version")
    clock = now or datetime.now(timezone.utc)
    base_time = timestamp(snapshot["observed_at"])
    age = (clock - base_time).total_seconds()
    fresh = 0 <= age <= 300
    contracts = contract_inputs(snapshot, spec["contracts"])
    native = snapshot["schema_version"] == 2
    assets = {b["asset"] if native else b["currency"]:
              number(b["quantity"] if native else b["total"]) for b in snapshot["balances"]}
    collateral = {}
    for item in spec["collateral"]:
        if item["asset"] in collateral or item["asset"] not in assets:
            raise ValueError("Duplicate or unknown collateral asset")
        bounded(item["spot"], "collateral spot", 0.000001, 1e12)
        collateral[item["asset"]] = item
    spots = {}
    for item in list(contracts.values()) + list(collateral.values()):
        key = (item["underlying"], item["currency"])
        if key in spots and spots[key] != number(item["spot"]):
            raise ValueError("Conflicting baseline spots for underlying/currency")
        spots[key] = number(item["spot"])
    underlyings = {key[0] for key in spots}
    baseline_missing = [
        {"component": "position", "id": p["instrument"], "reason": "missing-model-inputs"}
        for p in snapshot["positions"] if number(p["quantity"]) and p["instrument"] not in contracts
    ] + [
        {"component": "collateral", "id": asset, "reason": "missing-valuation-inputs"}
        for asset, quantity in assets.items() if quantity and asset not in collateral
    ]
    baseline = {}
    for name, c in contracts.items():
        if c["model"] == "european_option":
            if timestamp(c["expiry"]) <= base_time:
                baseline_missing.append({"component": "position", "id": name, "reason": "already-expired-needs-settlement"})
                continue
            baseline[name] = model_price(c, base_time, number(c["spot"]), number(c["volatility"]))[0]
    names, results = set(), []
    for scenario in spec["scenarios"]:
        if scenario["name"] in names:
            raise ValueError("Scenario names must be unique")
        names.add(scenario["name"])
        days = bounded(scenario["days_forward"], "days_forward", 0, 3650)
        at = base_time + timedelta(days=days)
        shocks = {}
        for shock in scenario["shocks"]:
            underlying = shock["underlying"]
            if underlying not in underlyings or underlying in shocks:
                raise ValueError("Duplicate or unmodeled shock underlying")
            bounded(shock["spot_change"], "spot_change", -0.99, 10)
            bounded(shock["iv_change"], "iv_change", -5, 5)
            shocks[underlying] = shock
        contributions, totals = [], {}
        missing = list(baseline_missing)
        expiry_proxy = False

        def changes(underlying):
            shock = shocks.get(underlying, {})
            return number(shock.get("spot_change", "0")), number(shock.get("iv_change", "0"))

        def add(component, identifier, currency, change, model, **detail):
            totals[currency] = totals.get(currency, ZERO) + change
            contributions.append({"component": component, "id": identifier, "currency": currency,
                                  "model_change": str(change), "model": model, **detail})

        for name, c in contracts.items():
            shift, iv_shift = changes(c["underlying"])
            original = number(c["spot"])
            shocked = original * (1 + shift)
            bounded(shocked, "shocked spot", 0.000001, 1e12)
            units = number(c["quantity"]) * number(c["multiplier"])
            if c["model"] == "linear_perp":
                # P&L change only; never interpret quantity × price as the perpetual's account value.
                add("position", name, c["currency"], units * (shocked - original), "linear-perp-price-change",
                    baseline_spot=str(original), scenario_spot=str(shocked))
            else:
                if name not in baseline:
                    continue
                volatility = number(c["volatility"]) + iv_shift
                bounded(volatility, "shocked volatility", 0.000001, 5)
                price, model = model_price(c, at, shocked, volatility)
                expiry_proxy = expiry_proxy or model == "expiry-intrinsic-proxy"
                add("position", name, c["currency"], units * (price - baseline[name]), model,
                    baseline_model_price=str(baseline[name]), scenario_model_price=str(price),
                    scenario_spot=str(shocked), scenario_iv=str(volatility))
        for asset, c in collateral.items():
            shift, _ = changes(c["underlying"])
            original = number(c["spot"])
            shocked = original * (1 + shift)
            bounded(shocked, "shocked collateral spot", 0.000001, 1e12)
            add("collateral", asset, c["currency"], assets[asset] * (shocked - original),
                "collateral-price-change")
        complete = snapshot.get("complete") is True and not missing
        results.append({
            "name": scenario["name"], "scenario_time": at.isoformat(), "contributions": contributions,
            "by_currency": [{"currency": currency, "covered_model_change": str(total),
                             "modeled_holdings_change": str(total) if complete else None}
                            for currency, total in sorted(totals.items())],
            "modeled_holdings_complete": complete, "missing_inputs": missing,
            "uses_expiry_proxy": expiry_proxy,
            "issues": (["stale-or-future-source-snapshot"] if not fresh else []) +
                      (["partial-source-snapshot"] if not snapshot.get("complete") else []) +
                      (["expiry-payoff-is-not-actual-settlement"] if expiry_proxy else []),
        })
    return {
        "source": "hypothetical-portfolio-stress", "evaluated_at": clock.isoformat(),
        "baseline_time": snapshot["observed_at"], "snapshot_fresh": fresh,
        "model_inputs": spec, "resolved_contracts": list(contracts.values()), "scenarios": results,
        "nav": None, "margin_impact": None, "trade_eligible": None,
        "limitations": [
            "Changes are model-to-model, not entry-cost P&L, venue NAV or an executable liquidation quote.",
            "Authenticated contract metadata and all spot/IV/rate/collateral prices are caller assumptions, not verified venue data.",
            "Spot shocks are relative fractions; IV shocks are additive annualized fractions. Unlisted modeled underlyings are unchanged.",
            "Option pricing uses floating-point Black-Scholes, zero dividends and ACT/365; signed quantity aggregation uses Decimal.",
            "Expiry uses an intrinsic-value proxy at scenario spot, not venue settlement TWAP or chain settlement.",
            "Linear perpetual changes exclude funding, basis and fees; collateral changes exclude interest and haircuts.",
            "Pending orders, future trades, cashflows, skew changes and cross-currency conversion are excluded.",
        ],
    }


class Stress:
    def __init__(self, sessions):
        self.sessions = sessions

    def run(self, session_id, artifact_id, spec, now=None):
        evidence = Portfolios(self.sessions).read(session_id, artifact_id)
        report = dict(stress(evidence["snapshot"], spec, now), source_artifact=artifact_id,
                      snapshot_source=evidence["source"], account=evidence["snapshot"]["account"])
        report_id, _ = self.sessions.artifact(session_id, "portfolio_stress", report)
        return dict(report, artifact_id=report_id)
