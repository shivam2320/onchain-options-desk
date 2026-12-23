"""Account-owned RFQ/quote evidence with explicit package dependencies."""

from datetime import datetime, timezone

from .derive_account import AccountReadError
from .models import number


def normalize_package(row, account, kind):
    if type(row["subaccount_id"]) is not int or row["subaccount_id"] != account:
        raise ValueError("Package account mismatch")

    def text(key):
        value = row[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise ValueError("Invalid package text")
        return value

    status = text("status")
    if status not in ("open", "filled", "cancelled", "expired"):
        raise ValueError("Invalid package state")
    start, end = row["creation_timestamp"], row["last_update_timestamp"]
    if any(type(v) is not int or not 0 <= v < 2**63 for v in (start, end)) or start > end:
        raise ValueError("Invalid package times")
    fraction = number(row["fill_pct" if kind == "quote" else "filled_pct"])
    if not 0 <= fraction <= 1:
        raise ValueError("Invalid package fraction")
    legs = row["legs"]
    if not isinstance(legs, list) or not 1 <= len(legs) <= 100:
        raise ValueError("Invalid package legs")
    normalized = []
    for leg in legs:
        name, side, amount = leg["instrument_name"], leg["direction"], number(leg["amount"])
        if not isinstance(name, str) or not 1 <= len(name) <= 200 or side not in ("buy", "sell") or amount <= 0:
            raise ValueError("Invalid leg")
        item = {"instrument": name, "side": side, "amount": str(amount)}
        if kind == "quote":
            price = number(leg["price"])
            if price < 0:
                raise ValueError("Invalid leg price")
            item["price"] = str(price)
        normalized.append(item)
    result = {"id": text(kind + "_id"), "kind": kind, "status": status, "created_ms": start,
              "updated_ms": end, "legs": normalized, "fraction": str(fraction),
              "fraction_basis": "fraction-of-rfq-offered" if kind == "quote" else "fraction-of-rfq-filled"}
    if kind == "quote":
        side = text("direction")
        if side not in ("buy", "sell"):
            raise ValueError("Invalid quote direction")
        result.update(rfq_id=text("rfq_id"), direction=side)
        # Quote totals are evidence only; leg trades own fees in the cash ledger.
        for key in ("fee", "extra_fee"):
            result[key] = str(number(row[key]))
    else:
        valid = row["valid_until"]
        if type(valid) is not int or valid < start:
            raise ValueError("Invalid RFQ expiry")
        result["valid_until_ms"] = valid
    return result


def capture_packages(client, account, start, end):
    if not 0 <= start <= end < 2**63 or end - start > 31 * 86400000:
        raise ValueError("Package window must be within 31 days")
    observations, coverage = {}, {}
    # Open queries have no creation-time filter: old, still-live quotes must not disappear.
    for kind, collection in (("rfq", "rfqs"), ("quote", "quotes")):
        for scope in ("open", "history"):
            key = kind + "_" + scope
            items, seen, previous, count, finished, reason = [], {}, None, 0, False, None
            requested = datetime.now(timezone.utc).isoformat()
            try:
                for page in (1, 2):
                    params = {"subaccount_id": account, "page": page, "page_size": 100}
                    params.update({"status": "open"} if scope == "open" else
                                  {"from_timestamp": start, "to_timestamp": end})
                    result = client.read("private/get_" + collection, params)
                    rows, pagination = result[collection], result["pagination"]
                    if not isinstance(rows, list) or len(rows) > 100:
                        raise ValueError("Invalid package rows")
                    normalized = [normalize_package(row, account, kind) for row in rows]
                    if scope == "open" and any(r["status"] != "open" for r in normalized):
                        raise ValueError("Invalid open package state")
                    pages, total = pagination["num_pages"], pagination["count"]
                    if any(type(v) is not int or v < 0 for v in (pages, total)):
                        raise ValueError("Invalid package pagination")
                    if previous is not None and previous != (pages, total):
                        reason = reason or "pagination-changed"
                    previous = pages, total
                    count += len(rows)
                    for row in normalized:
                        if row["id"] in seen:
                            reason = reason or "duplicate-or-conflicting-package"
                        else:
                            seen[row["id"]] = row
                            items.append(row)
                    if page >= pages:
                        if count != total:
                            reason = reason or "pagination-count-mismatch"
                        finished = True
                        break
                    if page == 2:
                        reason = reason or "page-budget"
            except AccountReadError as error:
                reason = error.code
            except (KeyError, TypeError, ValueError):
                reason = "invalid-package-response"
            observations[key] = items
            coverage[key] = {"complete": finished and reason is None, "reason": reason,
                             "records": len(items), "requested_at": requested,
                             "received_at": datetime.now(timezone.utc).isoformat()}
    return {"observations": observations, "coverage": coverage}


def dependencies(orders, packages):
    nodes, edges, issues = {}, [], []
    for source, rows in orders["observations"].items():
        for row in rows:
            key = "order:" + row["id"]
            if key in nodes and nodes[key]["record"] != row:
                issues.append({"id": key, "reason": "conflicting-order-observations"})
            nodes[key] = {"type": "algo-parent" if row["algo_type"] else "order", "record": row}
            if row["quote_id"]:
                edges.append({"from": key, "to": "quote:" + row["quote_id"], "relation": "quote-leg"})
            if row["replaced_order_id"]:
                edges.append({"from": key, "to": "order:" + row["replaced_order_id"], "relation": "replaces"})
            if row["algo_type"]:
                issues.append({"id": key, "reason": "child-ids-not-exposed",
                               "note": "IOC slices do not rest on the book; parent filled_amount is cumulative."})
    for rows in packages["observations"].values():
        for row in rows:
            key = row["kind"] + ":" + row["id"]
            if key in nodes and nodes[key]["record"] != row:
                issues.append({"id": key, "reason": "package-changed-between-reads"})
            nodes[key] = {"type": row["kind"], "record": row}
            if row["kind"] == "quote":
                edge = {"from": key, "to": "rfq:" + row["rfq_id"], "relation": "quotes-package"}
                if edge not in edges:
                    edges.append(edge)
    for edge in edges:
        edge["target_observed"] = edge["to"] in nodes
    return {"nodes": nodes, "edges": edges, "issues": issues, "complete_order_exposure": False,
            "aggregation": "Do not sum package legs, quote-derived orders and algo cumulative fills.",
            "limitations": ["RFQs are unsigned intents, not resting orders.",
                            "Sequential reads are not atomic; absent targets are unresolved, not cancelled.",
                            "Off-platform signed blocks and wallet-scoped proposals are not an account order list."]}
