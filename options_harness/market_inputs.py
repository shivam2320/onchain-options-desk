"""Exact-instrument public evidence linked to account holdings."""

import json
from datetime import datetime, timezone
from urllib.error import URLError

from .derive import Derive, iso
from .models import number, timestamp
from .portfolio import Portfolios


def normalize_definition(raw, name, kind):
    if raw["instrument_name"] != name or raw["instrument_type"] != kind:
        raise ValueError("Instrument identity mismatch")
    if type(raw["is_active"]) is not bool:
        raise ValueError("Invalid active flag")
    result = {"instrument": name, "kind": kind, "active": raw["is_active"]}
    if "risk_universe_id" in raw:
        if type(raw["risk_universe_id"]) is not int or not 0 <= raw["risk_universe_id"] < 2**32:
            raise ValueError("Invalid instrument risk universe")
        result["risk_universe_id"] = raw["risk_universe_id"]
    for key in ("base_currency", "quote_currency"):
        if not isinstance(raw[key], str) or not 1 <= len(raw[key]) <= 100:
            raise ValueError("Invalid currency")
        result[key] = raw[key]
    for key in ("amount_step", "minimum_amount", "maximum_amount", "tick_size"):
        value = number(raw[key])
        if value <= 0:
            raise ValueError("Invalid trading increment")
        result[key] = str(value)
    if number(result["maximum_amount"]) < number(result["minimum_amount"]):
        raise ValueError("Invalid amount bounds")
    if kind == "option":
        detail = raw["option_details"]
        if detail["option_type"] not in ("C", "P") or type(detail["expiry"]) is not int:
            raise ValueError("Invalid option definition")
        strike = number(detail["strike"])
        if strike <= 0:
            raise ValueError("Invalid strike")
        result.update(option_type=detail["option_type"], strike=str(strike),
                      expiry=iso(detail["expiry"]))
    return result


def normalize_quote(raw, name, kind, clock):
    if ("instrument_name" in raw and raw["instrument_name"] != name) or type(raw["t"]) is not int:
        raise ValueError("Ticker identity or timestamp invalid")
    result = {"instrument": name, "identity_basis": "exact-instrument-request",
              "observed_at": iso(raw["t"] / 1000)}
    for source, target in (("I", "index_price"), ("M", "mark_price")):
        value = number(raw[source])
        if value < 0 or (source == "I" and value == 0):
            raise ValueError("Invalid market price")
        result[target] = str(value)
    if kind == "option":
        pricing = raw["option_pricing"]
        result["option_pricing"] = {}
        for source, target in (("i", "iv"), ("f", "forward"), ("df", "discount_factor")):
            value = number(pricing[source])
            if value <= 0:
                raise ValueError("Invalid option pricing input")
            result["option_pricing"][target] = str(value)
    age = (clock - timestamp(result["observed_at"])).total_seconds()
    result.update(age_seconds=age, fresh=0 <= age <= 300)
    return result


class MarketInputs:
    def __init__(self, sessions, client=None):
        self.sessions = sessions
        self.client = client or Derive()

    def capture(self, session_id, artifact_id, now=None):
        evidence = Portfolios(self.sessions).read(session_id, artifact_id)
        snapshot = evidence["snapshot"]
        if snapshot["protocol"] != "derive":
            raise ValueError("Market capture currently supports Derive snapshots")
        holdings = [p for p in snapshot["positions"] if number(p["quantity"])]
        if len(holdings) > 25:
            raise ValueError("Market capture supports at most 25 nonzero positions")
        rows = []
        for position in holdings:
            name = position["instrument"]
            kind = position.get("kind") if snapshot["schema_version"] == 2 else "option"
            row = {"instrument": name, "definition": None, "quote": None, "issues": []}
            if kind not in ("option", "perp"):
                row["issues"].append("unsupported-position-type")
                rows.append(row)
                continue
            for field, endpoint in (("definition", "get_instrument"), ("quote", "get_ticker")):
                try:
                    raw = self.client.read("public/" + endpoint, {"instrument_name": name})
                    clock = now or datetime.now(timezone.utc)
                    row[field] = (normalize_definition(raw, name, kind) if field == "definition"
                                  else normalize_quote(raw, name, kind, clock))
                except (ValueError, KeyError, TypeError, OverflowError):
                    row["issues"].append(field + "-invalid-response")
                except (URLError, TimeoutError, OSError):
                    row["issues"].append(field + "-request-failed")
            if row["quote"] and not row["quote"]["fresh"]:
                row["issues"].append("stale-or-future-quote")
            if row["definition"] and not row["definition"]["active"]:
                row["issues"].append("inactive-instrument")
            if row["quote"]:
                row["quote_snapshot_offset_seconds"] = (
                    timestamp(row["quote"]["observed_at"]) - timestamp(snapshot["observed_at"])
                ).total_seconds()
            rows.append(row)
        report = {
            "source": "derive-public-market-inputs", "source_artifact": artifact_id,
            "account": snapshot["account"], "retrieved_at": (now or datetime.now(timezone.utc)).isoformat(),
            "instruments": rows, "coverage": {
                "requested": len(holdings), "definitions": sum(r["definition"] is not None for r in rows),
                "quotes": sum(r["quote"] is not None for r in rows),
            },
            "limitations": [
                "Public reads are sequential, not an atomic account/market snapshot.",
                "Quote timestamps and offsets must be checked before combining with account evidence.",
                "Forward and discount factor are venue inputs; rho is not an interest rate.",
                "Contract multipliers, collateral valuation and spot-model rates are not inferred.",
                "No automatic stress calibration, trading permission or account mutation.",
            ],
        }
        report_id, _ = self.sessions.artifact(session_id, "market_inputs", report)
        return dict(report, artifact_id=report_id)

    def read(self, session_id, artifact_id):
        row = self.sessions.db.execute(
            "SELECT content FROM artifacts WHERE session_id=? AND id=? AND tool='market_inputs'",
            (session_id, artifact_id)).fetchone()
        if row is None:
            raise ValueError("Market input report not found in this session")
        return json.loads(row["content"])
