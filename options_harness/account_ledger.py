"""Decimal cash postings and direct lifecycle joins; no inferred settlement finality."""

from .models import ZERO, number
from .reconciliation import milliseconds


def event_issues(event, history, before, after):
    issues = []
    if not history["coverage"][event["kind"]]["complete"]:
        issues.append("source-coverage-incomplete")
    if not milliseconds(before["received_at"]) < event["timestamp_ms"] < milliseconds(after["observed_at"]):
        issues.append("snapshot-boundary")
    if event["time_basis"] != "venue-event":
        issues.append("execution-time-unavailable")
    if event["kind"] not in ("interest", "settlement") and event.get("batch_status") != "Settled":
        issues.append("batch-not-settled")
    return issues


def cash_ledger(before, after, history, definitions):
    entries, unresolved = [], []
    for event in history["events"]:
        kind = event["kind"]
        issues = event_issues(event, history, before, after)
        postings = []

        def post(asset, component, value):
            postings.append({"asset": asset, "component": component, "delta": str(value)})

        if kind in ("deposit", "withdrawal", "transfer", "interest"):
            if event.get("asset"):
                asset = event["asset"]
                fee = number(event.get("fee", "0"))
                if kind == "deposit":
                    post(asset, "deposit-gross", number(event["amount"]))
                    post(asset, "deposit-fee", -fee)
                elif kind == "withdrawal":
                    post(asset, "withdrawal-to-recipient", -number(event["amount"]) + fee)
                    post(asset, "withdrawal-fee", -fee)
                elif kind == "transfer" and event.get("is_outgoing") is True:
                    post(asset, "transfer-to-recipient", -number(event["amount"]) + fee)
                    post(asset, "transfer-fee", -fee)
                else:
                    post(asset, kind, number(event["cash_delta"]))
            else:
                issues.append("cash-asset-unidentified")
        else:
            definition = definitions.get(event["instrument"])
            if definition is None or definition["quote_currency"] != "USDC":
                issues.append("unsupported-or-missing-cash-convention")
            elif (after["venue"].get("risk_universe_id") is not None and
                  definition.get("risk_universe_id") != after["venue"]["risk_universe_id"]):
                issues.append("instrument-risk-universe-unverified")
            elif kind == "trade":
                asset_kind = definition["kind"]
                # Perp notional and reported realized PnL are NOT cash postings:
                # funding history owns the actual perp settlement cashflows.
                if event["is_transfer"]:
                    issues.append("position-transfer-cash-semantics-unverified")
                elif asset_kind in ("option", "erc20"):
                    post("USDC", "premium" if asset_kind == "option" else "spot-consideration",
                         -number(event["position_delta"]) * number(event["price"]))
                    if asset_kind == "erc20":
                        post(definition["base_currency"], "spot-quantity", number(event["position_delta"]))
                elif asset_kind != "perp":
                    issues.append("unsupported-instrument-type")
                post("USDC", "trade-fee-including-extra-fee", -number(event["fee"]))
            elif kind == "funding":
                if definition["kind"] != "perp":
                    issues.append("funding-instrument-type-conflict")
                else:
                    post("USDC", "funding", number(event["funding"]))
                    post("USDC", "perp-pnl-settlement", number(event["pnl"]))
            elif kind == "settlement":
                if definition["kind"] != "option":
                    issues.append("settlement-instrument-type-conflict")
                else:
                    post("USDC", "option-settlement", number(event["settlement_value"]))
        identity = {"kind": kind, "id": event["id"], "timestamp_ms": event["timestamp_ms"]}
        entries.append({**identity, "postings": postings, "issues": issues,
                        "status": "candidate" if issues else "confirmed-interval-event"})
        if issues or not postings:
            unresolved.append({**identity, "issues": issues or ["no-supported-postings"]})
    old = {b["asset"]: number(b["quantity"]) for b in before["balances"]}
    new = {b["asset"]: number(b["quantity"]) for b in after["balances"]}
    assets = set(old) | set(new) | {p["asset"] for e in entries for p in e["postings"]}
    balances = []
    for asset in sorted(assets):
        confirmed = sum((number(p["delta"]) for e in entries if not e["issues"]
                         for p in e["postings"] if p["asset"] == asset), ZERO)
        candidate = sum((number(p["delta"]) for e in entries if e["issues"]
                        for p in e["postings"] if p["asset"] == asset), ZERO)
        observed = new.get(asset, ZERO) - old.get(asset, ZERO)
        balances.append({"asset": asset, "before": str(old.get(asset, ZERO)), "after": str(new.get(asset, ZERO)),
                         "observed_change": str(observed), "confirmed_cash_change": str(confirmed),
                         "candidate_cash_change": str(candidate), "residual": str(observed - confirmed),
                         "residual_if_candidates_applied": str(observed - confirmed - candidate),
                         "status": "numerically_consistent" if observed == confirmed else "unexplained_change"})
    return {"entries": entries, "balances": balances, "unresolved": unresolved,
            "complete_cash_accounting": False,
            "convention": "derive-usdc-cash-v1",
            "limitations": [
                "Confirmed means settled venue evidence within the interval, not independent chain verification.",
                "Fees include extra_fee; expected rebates, quote totals and realized_pnl are not added again.",
                "Perp funding/PnL cash is posted from funding history, never from trade notional or pending funding.",
                "Expiry-only settlement rows remain candidates, even when applying them would eliminate a residual.",
                "Liquidation, loss socialization, vault flows and other unlisted cash changes remain residuals.",
                "Missing balances are treated as zero only within the two complete account collections.",
            ]}


def match_trades(before, after, history, orders, packages):
    observations = {}
    for source, rows in orders["observations"].items():
        for row in rows:
            observations.setdefault(row["id"], []).append((source, row))
    prior = {o["id"]: o for o in before["open_orders"]}
    current = {o["id"]: o for o in after["open_orders"]}
    trades = {}
    for event in history["events"]:
        if event["kind"] == "trade":
            trades.setdefault(event["order_id"], []).append(event)
    results = []
    for identifier in sorted(set(observations) | set(trades) | (set(prior) - set(current))):
        rows = observations.get(identifier, [])
        matching = trades.get(identifier, [])
        issues = []
        row = rows[0][1] if rows else None
        if not row:
            issues.append("order-record-unavailable")
        if len(rows) > 1:
            issues.append("multiple-order-observations")
        if row and any(e["instrument"] != row["instrument"] or
                       ("buy" if number(e["position_delta"]) >= ZERO else "sell") != row["side"] for e in matching):
            issues.append("trade-order-identity-conflict")
        if row and any(o["instrument"] != row["instrument"] or o["side"] != row["side"]
                       for o in (prior.get(identifier), current.get(identifier)) if o):
            issues.append("snapshot-order-identity-conflict")
        quantity = sum((abs(number(e["position_delta"])) for e in matching), ZERO)
        confirmed = [e for e in matching if not event_issues(e, history, before, after)]
        settled_quantity = sum((abs(number(e["position_delta"])) for e in confirmed), ZERO)
        baseline = prior.get(identifier, {}).get("filled_amount")
        if baseline is None and row and row["created_ms"] > milliseconds(before["received_at"]):
            baseline = "0"
        end_fill = current.get(identifier, {}).get("filled_amount")
        if end_fill is None and row and milliseconds(before["received_at"]) < row["updated_ms"] < milliseconds(after["observed_at"]):
            end_fill = row["filled_amount"]
        if baseline is None or end_fill is None:
            issues.append("cumulative-fill-window-unbounded")
        if not history["coverage"]["trade"]["complete"]:
            issues.append("trade-history-incomplete")
        if any("snapshot-boundary" in event_issues(e, history, before, after) for e in matching):
            issues.append("trade-time-boundary")
        if any(not orders["coverage"][source]["complete"] for source, _ in rows):
            issues.append("order-source-incomplete")
        delta = number(end_fill) - number(baseline) if baseline is not None and end_fill is not None else None
        if delta is not None and delta < ZERO:
            issues.append("filled-amount-decreased")
        if row and row["algo_type"]:
            issues.append("algo-child-ids-not-exposed")
        results.append({"order_id": identifier, "terminal_state": row["status"] if row else None,
                        "trade_ids": [e["id"] for e in matching], "reported_trade_quantity": str(quantity),
                        "settled_interval_quantity": str(settled_quantity),
                        "reported_fill_change": str(delta) if delta is not None else None,
                        "fill_residual": str(delta - quantity) if delta is not None else None,
                        "settled_fill_residual": str(delta - settled_quantity) if delta is not None else None,
                        "issues": issues,
                        "status": "unresolved" if issues else
                        "quantity_matched" if delta == quantity else "quantity_mismatch"})
    quote_ids = {r["id"] for k, rows in packages["observations"].items() if k.startswith("quote")
                 for r in rows}
    rfq_ids = {r["id"] for k, rows in packages["observations"].items() if k.startswith("rfq")
               for r in rows}
    links = [{"trade_id": e["id"], "order_id": e["order_id"], "quote_id": e.get("quote_id"),
              "rfq_id": e.get("rfq_id"), "block_trade_id": e.get("block_trade_id"),
              "quote_observed": e.get("quote_id") in quote_ids,
              "rfq_observed": e.get("rfq_id") in rfq_ids, "batch_status": e.get("batch_status"),
              "tx_hash": e.get("tx_hash"), "operation_id": e.get("op_uuid")}
             for e in history["events"] if e["kind"] == "trade"]
    return {"orders": results, "trade_links": links,
            "note": "Quantity agreement, order terminal state and batch settlement are distinct evidence."}
