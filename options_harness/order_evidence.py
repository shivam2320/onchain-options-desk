"""Bounded order lifecycle evidence; current lists are not a historical atomic snapshot."""

import json
from datetime import datetime, timezone

from .derive_account import AccountReadError
from .models import number
from .reconciliation import Reconciliation, milliseconds


SOURCES = {"book": "get_open_orders", "trigger": "get_trigger_orders",
           "algo": "get_algo_orders", "terminal": "get_order_history"}
STATES = {"book": {"open"}, "trigger": {"untriggered"}, "algo": {"algo_active"},
          "terminal": {"filled", "cancelled", "expired"}}


def normalize_order(raw, account):
    if type(raw["subaccount_id"]) is not int or raw["subaccount_id"] != account:
        raise ValueError("Order account mismatch")

    def text(key, optional=False):
        value = raw.get(key) if optional else raw[key]
        if optional and value is None:
            return None
        if not isinstance(value, str) or len(value) > 200 or (not optional and not value):
            raise ValueError("Invalid order string")
        return value

    amount, filled = number(raw["amount"]), number(raw["filled_amount"])
    if not 0 <= filled <= amount:
        raise ValueError("Invalid order quantity")
    status, side = text("order_status"), text("direction")
    if status not in {"open", "filled", "cancelled", "expired", "rejected", "untriggered", "algo_active"}:
        raise ValueError("Unknown order status")
    if side not in ("buy", "sell"):
        raise ValueError("Invalid direction")
    times = [raw["creation_timestamp"], raw["last_update_timestamp"]]
    if any(type(t) is not int or not 0 <= t < 2**63 for t in times) or times[0] > times[1]:
        raise ValueError("Invalid order timestamps")
    if status == "filled" and filled != amount:
        raise ValueError("Filled status contradicts amount")
    result = {
        "id": text("order_id"), "instrument": text("instrument_name"), "side": side,
        "status": status, "amount": str(amount), "filled_amount": str(filled),
        "remaining": str(amount - filled), "created_ms": times[0], "updated_ms": times[1],
        "order_type": text("order_type"), "time_in_force": text("time_in_force"),
        "cancel_reason": text("cancel_reason", True), "replaced_order_id": text("replaced_order_id", True),
        "quote_id": text("quote_id", True), "trigger_type": text("trigger_type", True),
        "trigger_price_type": text("trigger_price_type", True), "algo_type": text("algo_type", True),
    }
    for key in ("limit_price", "average_price"):
        value = number(raw[key])
        if value < 0:
            raise ValueError("Invalid order price")
        result[key] = str(value)
    value = raw.get("trigger_price")
    result["trigger_price"] = str(number(value)) if value is not None else None
    for key in ("algo_duration_sec", "algo_num_slices", "algo_slices_completed"):
        value = raw.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Invalid algo metadata")
        result[key] = value
    if (result["algo_slices_completed"] is not None and result["algo_num_slices"] is not None
            and result["algo_slices_completed"] > result["algo_num_slices"]):
        raise ValueError("Completed slices exceed algorithm size")
    # Deliberately exclude signature, signer, nonce, label and raw rejection messages.
    return result


def capture_orders(client, account, start, end):
    if not 0 <= end - start <= 31 * 86400 * 1000:
        raise ValueError("Order history window must be within 31 days")
    observations, coverage = {}, {}
    for source, method in SOURCES.items():
        items, seen, reason = [], {}, None
        finished, raw_count, pagination_previous = False, 0, None
        started = datetime.now(timezone.utc).isoformat()
        try:
            for page in range(1, 3 if source == "terminal" else 2):
                params = {"subaccount_id": account}
                if source == "terminal":
                    params.update(from_timestamp=start, to_timestamp=end, page=page, page_size=100)
                result = client.read("private/" + method, params)
                if source == "algo":
                    rows = result
                else:
                    if type(result["subaccount_id"]) is not int or result["subaccount_id"] != account:
                        raise ValueError("Response account mismatch")
                    rows = result["orders"]
                cap = 100 if source == "terminal" else 1000
                if not isinstance(rows, list) or len(rows) > cap:
                    raise ValueError("Invalid order collection")
                normalized = [normalize_order(row, account) for row in rows]
                if any(row["status"] not in STATES[source] for row in normalized):
                    raise ValueError("Order status outside endpoint contract")
                if source == "terminal":
                    p = result["pagination"]
                    pages, count = p["num_pages"], p["count"]
                    if any(type(v) is not int or v < 0 for v in (pages, count)):
                        raise ValueError("Invalid pagination")
                    if pagination_previous is not None and pagination_previous != (pages, count):
                        reason = reason or "pagination-changed"
                    pagination_previous = pages, count
                raw_count += len(rows)
                for row in normalized:
                    if row["id"] in seen:
                        reason = reason or ("conflicting-order-identity" if seen[row["id"]] != row else "duplicate-order")
                        continue
                    seen[row["id"]] = row
                    items.append(row)
                if source != "terminal":
                    if len(rows) == cap:
                        reason = reason or "local-row-cap"
                    finished = True
                    break
                if page >= pages:
                    if raw_count != count:
                        reason = reason or "pagination-count-mismatch"
                    finished = True
                    break
                if page == 2:
                    reason = reason or "page-budget"
        except AccountReadError as error:
            reason = error.code
        except (KeyError, TypeError, ValueError):
            reason = "invalid-order-response"
        observations[source] = items
        coverage[source] = {"complete": finished and reason is None, "reason": reason,
                            "orders": len(items), "requested_at": started,
                            "received_at": datetime.now(timezone.utc).isoformat()}
    return {"observations": observations, "coverage": coverage,
            "history_window": {"from_ms": start, "to_ms": end}}


def compare_orders(before, after, captured):
    old = {o["id"]: o for o in before["open_orders"]}
    new = {o["id"]: o for o in after["open_orders"]}
    terminal = {o["id"]: o for o in captured["observations"]["terminal"]}
    current = {}
    for source in ("book", "trigger", "algo"):
        for order in captured["observations"][source]:
            current.setdefault(order["id"], []).append(source)
    lower, upper = milliseconds(before["received_at"]), milliseconds(after["observed_at"])
    removed = []
    for identifier in sorted(old.keys() - new.keys()):
        row = terminal.get(identifier)
        status = "removed_reason_unverified"
        if row:
            if row["instrument"] != old[identifier]["instrument"] or row["side"] != old[identifier]["side"]:
                status = "identity_conflict"
            elif not captured["coverage"]["terminal"]["complete"]:
                status = "terminal_evidence_incomplete"
            elif identifier in current:
                status = "cross_source_state_conflict"
            elif lower < row["updated_ms"] < upper:
                status = "terminal_state_reported_within_interval"
            else:
                status = "terminal_state_time_ambiguous"
        removed.append({"id": identifier, "comparison": status,
                        "reported_terminal_state": row["status"] if row else None,
                        "reported_filled_amount": row["filled_amount"] if row else None,
                        "cancel_reason": row["cancel_reason"] if row else None,
                        "current_observation_sources": current.get(identifier, [])})
    overlaps = [{"id": identifier, "sources": sources + (["terminal"] if identifier in terminal else [])}
                for identifier, sources in sorted(current.items())
                if len(sources) > 1 or identifier in terminal]
    return {"removed_orders": removed, "cross_source_overlaps": overlaps,
            "complete_order_exposure": False}


class OrderEvidence:
    def __init__(self, sessions):
        self.sessions = sessions

    def run(self, session_id, artifact_id, client):
        with self.sessions.lock():
            before, after = Reconciliation(self.sessions).pair(session_id, artifact_id)
            a, b = before["snapshot"], after["snapshot"]
            if client.wallet.lower() != b["wallet"].lower():
                raise ValueError("Order client wallet mismatch")
            captured = capture_orders(client, int(b["account"]),
                                      milliseconds(a["observed_at"]), milliseconds(b["received_at"]))
            report = {"source": "derive-authenticated-orders", "account": b["account"],
                      "retrieved_at": datetime.now(timezone.utc).isoformat(),
                      "before_artifact": after["previous_artifact"], "after_artifact": artifact_id,
                      **captured, "comparison": compare_orders(a, b, captured),
                      "limitations": [
                          "Current book/trigger/algo reads are sequential and occur after the saved snapshots.",
                          "Terminal state and accumulated filled amount are venue evidence, not settled trades or cashflows.",
                          "Terminal history has no guaranteed execution chronology; boundary timestamps remain ambiguous.",
                          "RFQ lifecycle and algorithm child-order dependencies are not covered; order exposure is not complete.",
                          "Do not sum overlapping order observations or treat algo parents and children as independent fills.",
                          "Unknown/missing terminal records do not prove cancellation or absence of fills.",
                      ]}
            identifier, _ = self.sessions.artifact(session_id, "order_evidence", report)
            return {"artifact_id": identifier, "source": report["source"], "account": b["account"],
                    "coverage": captured["coverage"], "comparison": report["comparison"]}

    def read(self, session_id, artifact_id):
        row = self.sessions.db.execute(
            "SELECT content FROM artifacts WHERE session_id=? AND id=? AND tool='order_evidence'",
            (session_id, artifact_id)).fetchone()
        if row is None:
            raise ValueError("Order report not found in this session")
        return json.loads(row["content"])
