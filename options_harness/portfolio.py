"""Read-only, evidence-backed option portfolio snapshots and exposure summaries."""

import json
from datetime import datetime, timezone

from .models import ZERO, number, timestamp


def validate_snapshot(raw):
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("Expected portfolio schema_version 1")
    if set(raw) - {"schema_version", "protocol", "account", "observed_at", "complete",
                   "balances", "positions", "open_orders"}:
        raise ValueError("Unknown portfolio fields; v1 accepts option-only account snapshots")
    for key in ("protocol", "account"):
        if not isinstance(raw.get(key), str) or not 1 <= len(raw[key]) <= 100:
            raise ValueError("Portfolio %s is required" % key)
    at = timestamp(raw["observed_at"])
    if type(raw.get("complete")) is not bool:
        raise ValueError("Declare complete=true only for a complete account snapshot")
    for key in ("balances", "positions", "open_orders"):
        if not isinstance(raw.get(key), list) or len(raw[key]) > 1000:
            raise ValueError("%s must be an array of at most 1000 entries" % key)
    currencies, instruments, orders = set(), set(), set()

    def text(item, key):
        if not isinstance(item, dict):
            raise ValueError("Snapshot entries must be objects")
        if not isinstance(item.get(key), str) or not 1 <= len(item[key]) <= 100:
            raise ValueError("Invalid or missing " + key)
        return item[key]

    for balance in raw["balances"]:
        currency = text(balance, "currency")
        if set(balance) - {"currency", "total"}:
            raise ValueError("Unknown balance fields")
        if currency in currencies:
            raise ValueError("Duplicate balance currency")
        currencies.add(currency)
        number(balance["total"])
    for p in raw["positions"]:
        instrument = text(p, "instrument")
        if set(p) - {"instrument", "underlying", "currency", "kind", "expiry", "strike",
                     "multiplier", "quantity", "priced_at", "mark", "delta", "gamma", "vega", "theta"}:
            raise ValueError("Unknown position fields")
        if instrument in instruments:
            raise ValueError("Duplicate position instrument")
        instruments.add(instrument)
        for key in ("underlying", "currency"):
            text(p, key)
        if p.get("kind") not in ("C", "P"):
            raise ValueError("Portfolio v1 supports option positions only")
        timestamp(p["expiry"])
        if number(p["strike"]) <= ZERO or number(p["multiplier"]) <= ZERO:
            raise ValueError("Strike and multiplier must be positive")
        if number(p["quantity"]) == ZERO:
            raise ValueError("Position quantity cannot be zero")
        if "mark" in p or any(k in p for k in ("delta", "gamma", "vega", "theta")):
            if timestamp(p["priced_at"]) > at:
                raise ValueError("Position pricing cannot be later than the account snapshot")
        if "mark" in p and number(p["mark"]) < ZERO:
            raise ValueError("Mark cannot be negative")
        for key in ("delta", "gamma", "vega", "theta"):
            if key in p:
                number(p[key])
    for order in raw["open_orders"]:
        order_id = text(order, "id")
        if set(order) - {"id", "instrument", "side", "remaining", "limit_price"}:
            raise ValueError("Unknown open order fields")
        if order_id in orders:
            raise ValueError("Duplicate open order ID")
        orders.add(order_id)
        text(order, "instrument")
        if order.get("side") not in ("buy", "sell"):
            raise ValueError("Invalid open order side")
        if number(order["remaining"]) <= ZERO or number(order["limit_price"]) <= ZERO:
            raise ValueError("Open order remaining quantity and price must be positive")
    # Reject non-JSON and nonfinite values, including unrecognized supplemental metadata.
    json.dumps(raw, allow_nan=False)
    return raw


def summarize(raw, now=None, max_age=300):
    validate_snapshot(raw)
    if type(max_age) is not int or max_age <= 0:
        raise ValueError("max_age must be a positive integer")
    clock = now or datetime.now(timezone.utc)
    age = (clock - timestamp(raw["observed_at"])).total_seconds()
    fresh = 0 <= age <= max_age
    issues = []
    if not fresh:
        issues.append("account-snapshot-stale-or-future")
    if not raw["complete"]:
        issues.append("partial-account-snapshot")
    balances = {b["currency"]: number(b["total"]) for b in raw["balances"]}
    values = {currency: ZERO for currency in balances}
    missing = {}
    exposures = {}
    for p in raw["positions"]:
        currency = p["currency"]
        values.setdefault(currency, ZERO)
        units = number(p["quantity"]) * number(p["multiplier"])
        priced = timestamp(p["priced_at"]) if "priced_at" in p else None
        usable = fresh and priced is not None and 0 <= (clock - priced).total_seconds() <= max_age
        expired = timestamp(p["expiry"]) <= clock
        if expired:
            issues.append("settlement-required:" + p["instrument"])
        if usable and not expired and "mark" in p:
            values[currency] += units * number(p["mark"])
        else:
            missing.setdefault(currency, []).append(p["instrument"])
        key = (p["underlying"], currency)
        group = exposures.setdefault(key, {
            "underlying": key[0], "currency": key[1],
            "known": {k: ZERO for k in ("delta", "gamma", "vega", "theta")},
            "missing": {k: [] for k in ("delta", "gamma", "vega", "theta")},
        })
        for greek in group["known"]:
            if usable and not expired and greek in p:
                group["known"][greek] += units * number(p[greek])
            else:
                group["missing"][greek].append(p["instrument"])
    valuations = []
    for currency in sorted(values):
        complete = fresh and raw["complete"] and currency in balances and not missing.get(currency)
        valuations.append({
            "currency": currency, "cash_balance": str(balances[currency]) if currency in balances else None,
            "known_position_mark_value": str(values[currency]),
            "unvalued_positions": missing.get(currency, []),
            "equity_estimate": str(balances[currency] + values[currency]) if complete else None,
            "complete": complete,
        })
    for group in exposures.values():
        group["totals"] = {
            k: str(v) if fresh and raw["complete"] and not group["missing"][k] else None
            for k, v in group["known"].items()
        }
        group["known"] = {k: str(v) for k, v in group["known"].items()}
    return {
        "schema_version": 1, "protocol": raw["protocol"], "account": raw["account"],
        "observed_at": raw["observed_at"], "evaluated_at": clock.isoformat(),
        "snapshot_age_seconds": age, "issues": issues, "valuations": valuations,
        "exposures": list(exposures.values()), "open_orders": raw["open_orders"],
        "margin_available": None,
        "assumptions": "Imported option-only snapshot. Cash excludes option mark value. "
                       "Signed quantities; Greeks per underlying unit, vega per IV percentage point, "
                       "theta per day. Currencies and underlyings are never combined.",
        "limitations": "Mark-based estimates, not executable liquidation value. Open-order exposure "
                       "and margin reservations are not included. No settlement reconciliation or P&L.",
    }


class Portfolios:
    """Immutable imported snapshots stored in existing session-scoped artifacts."""

    def __init__(self, sessions):
        self.sessions = sessions

    def import_snapshot(self, session_id, raw):
        validate_snapshot(raw)
        self.sessions.require(session_id)
        artifact_id, _ = self.sessions.artifact(session_id, "portfolio_import", {
            "source": "operator-import", "snapshot": raw,
        })
        return {"artifact_id": artifact_id, "source": "operator-import",
                "account": raw["account"], "protocol": raw["protocol"]}

    def sync(self, session_id, adapter, account):
        """Operator-owned read; save a new immutable snapshot only after success."""
        self.sessions.require(session_id)
        with self.sessions.lock():
            snapshot = adapter.portfolio(account)
            if snapshot.get("schema_version") != 2 or snapshot.get("protocol") != "derive":
                raise ValueError("Expected normalized Derive account snapshot v2")
            previous = None
            rows = self.sessions.db.execute(
                "SELECT id,content FROM artifacts WHERE session_id=? AND tool='portfolio_sync' "
                "ORDER BY rowid DESC", (session_id,))
            for row in rows:
                candidate = json.loads(row["content"])["snapshot"]
                if (candidate["account"] == snapshot["account"]
                        and candidate["wallet"].lower() == snapshot["wallet"].lower()):
                    if timestamp(candidate["observed_at"]) >= timestamp(snapshot["observed_at"]):
                        raise ValueError("Synced account snapshots must advance in time")
                    previous = row["id"], candidate
                    break
            changes = account_changes(previous[1], snapshot) if previous else None
            artifact_id, _ = self.sessions.artifact(session_id, "portfolio_sync", {
                "source": "derive-authenticated", "snapshot": snapshot,
                "previous_artifact": previous[0] if previous else None, "changes": changes,
            })
            return {"artifact_id": artifact_id, "source": "derive-authenticated",
                    "account": snapshot["account"], "previous_artifact": previous[0] if previous else None,
                    "changes": changes}

    def list(self, session_id):
        self.sessions.require(session_id)
        rows = self.sessions.db.execute(
            "SELECT id,at,content FROM artifacts WHERE session_id=? AND tool IN ('portfolio_import','portfolio_sync') "
            "ORDER BY rowid DESC LIMIT 100", (session_id,))
        return [{"artifact_id": row["id"], "imported_at": row["at"],
                 "source": json.loads(row["content"])["source"],
                 **{k: json.loads(row["content"])["snapshot"][k]
                    for k in ("protocol", "account", "observed_at", "complete")}} for row in rows]

    def read(self, session_id, artifact_id):
        row = self.sessions.db.execute(
            "SELECT content FROM artifacts WHERE id=? AND session_id=? AND tool IN ('portfolio_import','portfolio_sync')",
            (artifact_id, session_id)).fetchone()
        if row is None:
            raise ValueError("Portfolio not found in this session")
        return json.loads(row["content"])

    def summary(self, session_id, artifact_id):
        evidence = self.read(session_id, artifact_id)
        if evidence["source"] == "derive-authenticated":
            return dict(summarize_account(evidence["snapshot"]), source=evidence["source"],
                        source_artifact=artifact_id, previous_artifact=evidence["previous_artifact"],
                        changes=evidence["changes"])
        return dict(summarize(evidence["snapshot"]), source=evidence["source"], source_artifact=artifact_id)


def summarize_account(snapshot, now=None):
    clock = now or datetime.now(timezone.utc)
    age = (clock - timestamp(snapshot["observed_at"])).total_seconds()
    return dict(snapshot, evaluated_at=clock.isoformat(), snapshot_age_seconds=age,
                issues=[] if 0 <= age <= 300 else ["account-snapshot-stale-or-future"],
                margin_available=None,
                limitations="Venue-reported values, not independently reconciled accounting. "
                "Greeks retain venue conventions and are not rescaled or aggregated. "
                "Net margin figures are not free cash or order-admission authorization. "
                "Snapshot differences do not identify fills, funding or settlement events.")


def account_changes(before, after):
    """Quantity and order-state differences, without inventing their causes."""
    changes = {}
    for collection, key, fields in (
        ("balances", "asset", ("quantity",)),
        ("positions", "instrument", ("quantity",)),
        ("open_orders", "id", ("remaining", "limit_price", "status")),
    ):
        old = {item[key]: item for item in before[collection]}
        new = {item[key]: item for item in after[collection]}
        entries = []
        for identifier in sorted(set(old) | set(new)):
            a, b = old.get(identifier), new.get(identifier)
            values = {field: {"before": a.get(field) if a else None,
                              "after": b.get(field) if b else None}
                      for field in fields if (a.get(field) if a else None) != (b.get(field) if b else None)}
            if values:
                entries.append({key: identifier, "fields": values,
                                "change": "added" if a is None else "removed" if b is None else "updated"})
        changes[collection] = entries
    return changes
