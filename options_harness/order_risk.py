"""Independent-fill quantity scenarios; no pricing, signing, or execution."""

from datetime import datetime, timezone

from .models import ZERO, number, timestamp
from .portfolio import Portfolios, validate_snapshot


def validate_proposals(orders):
    if not isinstance(orders, list) or not 1 <= len(orders) <= 50:
        raise ValueError("Provide 1–50 hypothetical orders")
    result = []
    for order in orders:
        if not isinstance(order, dict) or set(order) != {"instrument", "side", "quantity"}:
            raise ValueError("Hypothetical orders require only instrument, side, and quantity")
        instrument = order["instrument"]
        if not isinstance(instrument, str) or not 1 <= len(instrument) <= 100:
            raise ValueError("Invalid instrument name")
        if order["side"] not in ("buy", "sell"):
            raise ValueError("Order side must be buy or sell")
        quantity = number(order["quantity"])
        if quantity <= ZERO:
            raise ValueError("Hypothetical quantity must be positive")
        result.append(dict(order, quantity=str(quantity)))
    return result


def project_orders(snapshot, proposals=None, now=None, max_age=300, instruments=()):
    if snapshot["schema_version"] == 1:
        validate_snapshot(snapshot)
    elif snapshot["schema_version"] != 2:
        raise ValueError("Unsupported portfolio snapshot version")
    if type(max_age) is not int or max_age <= 0:
        raise ValueError("max_age must be a positive integer")
    proposals = validate_proposals(proposals) if proposals is not None else []
    clock = now or datetime.now(timezone.utc)
    age = (clock - timestamp(snapshot["observed_at"])).total_seconds()
    fresh = 0 <= age <= max_age
    complete_positions = snapshot.get("complete") is True
    quantities = {p["instrument"]: number(p["quantity"]) for p in snapshot["positions"]}
    groups = {}

    def group(instrument):
        return groups.setdefault(instrument, {
            "pending_buy": ZERO, "pending_sell": ZERO, "proposed_buy": ZERO, "proposed_sell": ZERO,
            "order_ids": [], "unknown_order_ids": [], "expired": False,
        })

    for instrument in set(quantities) | set(instruments):
        group(instrument)
    for p in snapshot["positions"]:
        if "expiry" in p and timestamp(p["expiry"]) <= clock:
            group(p["instrument"])["expired"] = True
    ignored = []
    for order in snapshot["open_orders"]:
        g = group(order["instrument"])
        status = order.get("status", "open") if snapshot["schema_version"] == 1 else order.get("status")
        if status in ("filled", "cancelled", "rejected", "expired"):
            ignored.append(order["id"])
            continue
        if status not in ("open", "untriggered", "algo_active") or order["side"] not in ("buy", "sell"):
            g["unknown_order_ids"].append(order["id"])
            continue
        remaining = number(order["remaining"])
        if remaining < ZERO:
            raise ValueError("Remaining order quantity cannot be negative")
        if remaining:
            g["pending_" + order["side"]] += remaining
            g["order_ids"].append(order["id"])
    for order in proposals:
        group(order["instrument"])["proposed_" + order["side"]] += number(order["quantity"])
    rows = []
    for instrument, g in sorted(groups.items()):
        current = quantities.get(instrument, ZERO) if complete_positions or instrument in quantities else None
        baseline = current is not None and complete_positions and not g["expired"]
        existing_buy = current + g["pending_buy"] if current is not None else None
        existing_sell = current - g["pending_sell"] if current is not None else None
        buys = existing_buy + g["proposed_buy"] if current is not None else None
        sells = existing_sell - g["proposed_sell"] if current is not None else None
        both = current + g["pending_buy"] + g["proposed_buy"] - g["pending_sell"] - g["proposed_sell"] \
            if current is not None else None
        existing_max = max(abs(existing_buy), abs(existing_sell)) if current is not None else None
        worst = max(abs(buys), abs(sells)) if current is not None else None
        rows.append({
            "instrument": instrument, "current_quantity": str(current) if current is not None else None,
            **{k: str(g[k]) for k in ("pending_buy", "pending_sell", "proposed_buy", "proposed_sell")},
            "buy_fills_only": str(buys) if buys is not None else None,
            "sell_fills_only": str(sells) if sells is not None else None,
            "all_known_orders_fill": str(both) if both is not None else None,
            "known_order_worst_abs": str(worst) if worst is not None else None,
            "existing_order_worst_abs": str(existing_max) if existing_max is not None else None,
            "incremental_worst_abs": str(worst - existing_max) if worst is not None else None,
            "order_ids": g["order_ids"], "unknown_order_ids": g["unknown_order_ids"],
            "baseline_usable": baseline and fresh,
            "complete_bound": baseline and fresh and snapshot["schema_version"] == 1 and not g["unknown_order_ids"],
            "expired_holding": g["expired"],
        })
    return {
        "observed_at": snapshot["observed_at"], "evaluated_at": clock.isoformat(),
        "snapshot_fresh": fresh, "position_coverage_complete": complete_positions,
        "order_coverage": "operator-declared-complete" if snapshot["schema_version"] == 1 and complete_positions
                          else "partial-or-unverified",
        "hypothetical_orders": proposals, "instruments": rows, "ignored_terminal_order_ids": ignored,
        "trade_eligible": None, "margin_impact": None,
        "assumptions": "Each listed order may independently fill any amount up to its remaining quantity. "
                       "Proposals are additive, not replacements. Quantities are native units per exact instrument.",
        "limitations": [
            "Scenarios are not predicted fills or verified executable outcomes.",
            "Opposing orders are not netted when calculating worst absolute exposure.",
            "Reduce-only, OCO, RFQ atomicity and algo/child dependencies are not modeled; scenarios may overestimate risk.",
            "Authenticated snapshots omit separately queried trigger/algo/RFQ orders; bounds cannot certify total exposure.",
            "No venue quantity-step validation, price/slippage, fees, cash, Greeks, collateral or margin simulation.",
            "Expiry is checked only when metadata is present; authenticated v2 snapshot instruments lack expiry metadata.",
        ],
    }


class OrderRisk:
    def __init__(self, sessions):
        self.sessions = sessions

    def impact(self, session_id, artifact_id, orders, now=None):
        evidence = Portfolios(self.sessions).read(session_id, artifact_id)
        report = dict(project_orders(evidence["snapshot"], orders, now=now),
                      source="hypothetical-order-impact", source_artifact=artifact_id,
                      snapshot_source=evidence["source"], account=evidence["snapshot"]["account"])
        report_id, _ = self.sessions.artifact(session_id, "order_impact", report)
        return dict(report, artifact_id=report_id)
