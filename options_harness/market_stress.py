"""Stress preparation from linked market evidence and explicit model conventions."""

from datetime import datetime, timezone

from .agent.tools import object_schema, validate
from .market_inputs import MarketInputs
from .models import number, timestamp
from .portfolio import Portfolios
from .stress import stress, TEXT, DECIMAL, STRESS_SPEC


ASSUMPTION = object_schema({
    "instrument": TEXT,
    "model": {"type": "string", "enum": ["european_option", "linear_perp"]},
    "currency": TEXT, "multiplier": DECIMAL, "rate": DECIMAL,
}, ["instrument", "model", "currency", "multiplier"])
MARKET_STRESS_SPEC = object_schema({
    "assumptions": {"type": "array", "items": ASSUMPTION, "minItems": 0, "maxItems": 25},
    "collateral": STRESS_SPEC["properties"]["collateral"],
    "scenarios": STRESS_SPEC["properties"]["scenarios"],
}, ["assumptions", "collateral", "scenarios"])


class MarketStress:
    def __init__(self, sessions):
        self.sessions = sessions

    def run(self, session_id, market_artifact, inputs, now=None):
        validate(inputs, MARKET_STRESS_SPEC)
        clock = now or datetime.now(timezone.utc)
        with self.sessions.lock():
            market = MarketInputs(self.sessions).read(session_id, market_artifact)
            source_id = market["source_artifact"]
            evidence = Portfolios(self.sessions).read(session_id, source_id)
            snapshot = evidence["snapshot"]
            baseline = timestamp(snapshot["observed_at"])
            if not 0 <= (clock - baseline).total_seconds() <= 300:
                raise ValueError("Account snapshot is stale or future-dated; sync and capture market inputs again")
            if not 0 <= (clock - timestamp(market["retrieved_at"])).total_seconds() <= 300:
                raise ValueError("Market capture is stale or future-dated")
            positions = {p["instrument"]: p for p in snapshot["positions"] if number(p["quantity"])}
            assumptions = {a["instrument"]: a for a in inputs["assumptions"]}
            if len(assumptions) != len(inputs["assumptions"]) or set(assumptions) != set(positions):
                raise ValueError("Provide exactly one model assumption for each nonzero holding")
            rows = {r["instrument"]: r for r in market["instruments"]}
            if len(rows) != len(market["instruments"]) or set(rows) != set(positions):
                raise ValueError("Market evidence must cover every nonzero holding")
            contracts, provenance = [], []
            for name, position in positions.items():
                row, assumption = rows[name], assumptions[name]
                definition, quote = row["definition"], row["quote"]
                if row["issues"] or not definition or not quote:
                    raise ValueError("Incomplete or unusable market evidence for " + name)
                if definition["instrument"] != name or quote["instrument"] != name:
                    raise ValueError("Market instrument identity mismatch")
                at = timestamp(quote["observed_at"])
                if not 0 <= (clock - at).total_seconds() <= 300:
                    raise ValueError("Stale or future quote for " + name)
                offset = (at - baseline).total_seconds()
                if abs(offset) > 60:
                    raise ValueError("Quote is more than 60 seconds from the account snapshot: " + name)
                kind = position["kind"] if snapshot["schema_version"] == 2 else "option"
                expected = "european_option" if kind == "option" else "linear_perp"
                if kind not in ("option", "perp") or definition["kind"] != kind or assumption["model"] != expected:
                    raise ValueError("Model and instrument type mismatch")
                contract = dict(assumption, underlying=definition["base_currency"],
                                spot=quote["index_price"])
                if kind == "option":
                    if "rate" not in assumption:
                        raise ValueError("Explicit spot-model rate required for " + name)
                    if timestamp(definition["expiry"]) <= clock:
                        raise ValueError("Expired option requires settlement evidence")
                    contract.update(kind=definition["option_type"], strike=definition["strike"],
                                    expiry=definition["expiry"], volatility=quote["option_pricing"]["iv"])
                elif "rate" in assumption:
                    raise ValueError("Perpetual assumptions must not include an option rate")
                contracts.append(contract)
                provenance.append({
                    "instrument": name, "quote_observed_at": quote["observed_at"],
                    "quote_snapshot_offset_seconds": offset,
                    "venue_quote_currency": definition["quote_currency"],
                    "model_currency": assumption["currency"],
                    "venue_option_pricing": quote.get("option_pricing"),
                })
            spec = {"contracts": contracts, "collateral": inputs["collateral"],
                    "scenarios": inputs["scenarios"]}
            report = dict(stress(snapshot, spec, now=clock),
                          source_artifact=source_id, market_artifact=market_artifact,
                          snapshot_source=evidence["source"], account=snapshot["account"],
                          preparation="linked-market-evidence", input_provenance=provenance,
                          caller_assumptions=inputs)
            report["limitations"].append(
                "Contract structure and index/IV come from linked venue evidence. Model currency, multiplier, "
                "rate and collateral inputs remain caller assumptions. Venue forwards/discount factors are "
                "preserved for comparison, not used to calibrate this spot-based model.")
            report_id, _ = self.sessions.artifact(session_id, "portfolio_stress", report)
            return dict(report, artifact_id=report_id)
