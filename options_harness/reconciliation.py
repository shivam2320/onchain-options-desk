"""Bounded history evidence and conservative comparison of two account snapshots."""

import json
from datetime import datetime, timezone

from .derive_account import AccountReadError
from .models import ZERO, number, timestamp
from .portfolio import Portfolios


SOURCES = {
    "trade": ("get_trade_history", "trades", True),
    "funding": ("get_funding_history", "events", True),
    "transfer": ("get_erc20_transfer_history", "transfers", False),
    "settlement": ("get_option_settlement_history", "settlements", False),
    "deposit": ("get_deposit_history", "deposits", False),
    "withdrawal": ("get_withdrawal_history", "withdrawals", False),
    "interest": ("get_interest_history", "events", False),
}


def milliseconds(value):
    return int(timestamp(value).timestamp() * 1000)


def normalize_event(kind, row, account):
    """Keep only known evidence fields, never raw response/authentication material."""
    def text(key):
        value = row[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise ValueError("Invalid history string")
        return value

    def decimal(key):
        return str(number(row[key]))

    if kind == "transfer":
        outgoing = row["is_outgoing"]
        if type(outgoing) is not bool:
            raise ValueError("Invalid transfer side")
        owner_field = "from_subaccount_id" if outgoing else "to_subaccount_id"
    else:
        owner_field = "subaccount_id"
    if type(row[owner_field]) is not int or row[owner_field] != account:
        raise ValueError("History account mismatch")
    time_key = "expiry" if kind == "settlement" else "timestamp"
    at = row[time_key]
    if type(at) is not int or not 0 <= at < 2**63:
        raise ValueError("Invalid history timestamp")
    at = at * 1000 if kind == "settlement" else at
    event = {"kind": kind, "timestamp_ms": at,
             "time_basis": "option-expiry-not-execution" if kind == "settlement" else "venue-event"}
    if kind not in ("interest", "settlement"):
        status = row.get("batch_status")
        allowed = {"Batching", "Executing", "Da", "Proving", "Settling", "Settled",
                   "BatchingError", "ExecutingError", "DaError", "ProvingError", "SettlingError", "SettledError"}
        if status is not None and status not in allowed:
            raise ValueError("Unknown batch status")
        event["batch_status"] = status
        tx = row.get("tx_hash")
        if tx is not None:
            if not isinstance(tx, str) or len(tx) > 100:
                raise ValueError("Invalid transaction reference")
            event["tx_hash"] = tx
    if kind == "trade":
        direction = row["direction"]
        amount = number(row["trade_amount"])
        if (direction not in ("buy", "sell") or amount <= ZERO or number(row["trade_price"]) < ZERO
                or type(row["is_transfer"]) is not bool):
            raise ValueError("Invalid trade")
        event.update(id=text("trade_id"), instrument=text("instrument_name"), order_id=text("order_id"),
                     position_delta=str(amount if direction == "buy" else -amount),
                     price=decimal("trade_price"), fee=decimal("trade_fee"),
                     is_transfer=row["is_transfer"], realized_pnl=decimal("realized_pnl"))
        for key in ("quote_id", "rfq_id", "block_trade_id", "op_uuid"):
            if row.get(key) is not None:
                event[key] = text(key)
        for key in ("extra_fee", "expected_rebate", "realized_pnl_excl_fees"):
            if row.get(key) is not None:
                event[key] = decimal(key)
    elif kind == "settlement":
        instrument = text("instrument_name")
        event.update(id=instrument + ":" + str(at), instrument=instrument,
                     position_delta=str(-number(row["amount"])),
                     settlement_value=decimal("settlement_value"), settlement_price=decimal("settlement_price"))
    elif kind == "funding":
        instrument = text("instrument_name")
        event.update(id=text("batch_uuid") + ":" + instrument + ":" + str(at), instrument=instrument,
                     funding=decimal("funding"), pnl=decimal("pnl"))
    elif kind == "interest":
        asset = row["asset"]
        if asset is not None and (not isinstance(asset, str) or not 1 <= len(asset) <= 100):
            raise ValueError("Invalid interest asset")
        event.update(id=str(at) + ":" + str(asset), asset=asset, cash_delta=decimal("interest"),
                     identity_basis="derived-timestamp-and-asset")
    else:
        amount, fee = number(row["amount"]), number(row["fee"])
        if amount < ZERO or fee < ZERO or fee > amount:
            raise ValueError("Invalid cash movement")
        delta = amount - fee if kind == "deposit" else -amount
        if kind == "transfer":
            delta = -amount if outgoing else amount  # incoming amount is already net
        event.update(id=text("operation_id"), asset=text("asset"), cash_delta=str(delta),
                     amount=str(amount), fee=str(fee), op_uuid=text("operation_id"))
        if kind == "transfer":
            event["is_outgoing"] = outgoing
    return event


def capture_history(client, account, start, end):
    if not 0 <= end - start <= 31 * 86400 * 1000:
        raise ValueError("Snapshots must be within 31 days for activity reconciliation")
    events, coverage = [], {}
    for kind, (method, collection, paginated) in SOURCES.items():
        seen, items, reason, completed = {}, [], None, False
        expected_pages, expected_count, raw_count = None, None, 0
        try:
            for page in range(1, 3 if paginated else 2):
                params = {"subaccount_id": account}
                if kind != "settlement":
                    keys = ("from_timestamp", "to_timestamp") if kind == "trade" else (
                        "start_timestamp", "end_timestamp")
                    params.update({keys[0]: start, keys[1]: end})
                if paginated:
                    params.update(page=page, page_size=100)
                result = client.read("private/" + method, params)
                if kind == "trade" and (
                    type(result.get("subaccount_id")) is not int or result["subaccount_id"] != account
                ):
                    raise ValueError("History response account mismatch")
                rows = result[collection]
                if not isinstance(rows, list) or len(rows) > (100 if paginated else 1000):
                    raise ValueError("Invalid history collection")
                # Validate the entire page before admitting any event from it.
                normalized = [normalize_event(kind, row, account) for row in rows]
                raw_count += len(rows)
                for event in normalized:
                    key = event["id"]
                    if key in seen:
                        if seen[key] != event or kind == "interest":
                            reason = "ambiguous-or-conflicting-event-identity"
                        else:
                            reason = reason or "overlapping-pages"
                        continue
                    seen[key] = event
                    if start <= event["timestamp_ms"] <= end:
                        items.append(event)
                    elif kind != "settlement":
                        reason = reason or "out-of-window-response"
                if not paginated:
                    if len(rows) >= 1000:
                        reason = reason or "endpoint-row-cap"
                    # Settlement endpoint has no pagination/time filter or completeness guarantee.
                    if kind == "settlement":
                        reason = reason or "unpaged-settlement-history"
                    completed = reason is None
                    break
                pagination = result["pagination"]
                pages, count = pagination["num_pages"], pagination["count"]
                if any(type(v) is not int or v < 0 for v in (pages, count)):
                    raise ValueError("Invalid pagination")
                if expected_pages is not None and (pages, count) != (expected_pages, expected_count):
                    reason = reason or "pagination-changed-during-read"
                expected_pages, expected_count = pages, count
                if page >= pages:
                    if raw_count != count:
                        reason = reason or "pagination-count-mismatch"
                    completed = reason is None
                    break
                if page == 2:
                    reason = reason or "page-budget"
        except AccountReadError as error:
            reason = error.code
        except (ValueError, KeyError, TypeError):
            reason = "invalid-history-response"
        events.extend(items)
        coverage[kind] = {"complete": completed, "reason": reason, "events": len(items)}
    return {"window": {"from_ms": start, "to_ms": end}, "events": events, "coverage": coverage}


def compare(before, after, history):
    lower = milliseconds(before["received_at"])
    upper = milliseconds(after["observed_at"])
    accepted, uncertain = [], []
    for event in history["events"]:
        event = dict(event)
        if not history["coverage"][event["kind"]]["complete"]:
            event["uncertainty"] = "history-coverage-incomplete"
        elif not lower < event["timestamp_ms"] < upper:
            event["uncertainty"] = "snapshot-request-boundary"
        elif event["time_basis"] != "venue-event":
            event["uncertainty"] = "expiry-is-not-execution-time"
        elif event.get("batch_status") != "Settled" and event["kind"] != "interest":
            event["uncertainty"] = "batch-not-confirmed-settled"
        if "uncertainty" in event:
            uncertain.append(event)
        else:
            accepted.append(event)
    positions = []
    old = {p["instrument"]: number(p["quantity"]) for p in before["positions"]}
    new = {p["instrument"]: number(p["quantity"]) for p in after["positions"]}
    instruments = set(old) | set(new) | {e["instrument"] for e in accepted if "position_delta" in e}
    for instrument in sorted(instruments):
        matching = [e for e in accepted if e.get("instrument") == instrument and "position_delta" in e]
        observed = new.get(instrument, ZERO) - old.get(instrument, ZERO)
        explained = sum((number(e["position_delta"]) for e in matching), ZERO)
        positions.append({"instrument": instrument, "observed_change": str(observed),
                          "confirmed_history_change": str(explained), "residual": str(observed - explained),
                          "events": [{"kind": e["kind"], "id": e["id"]} for e in matching],
                          "status": "unexplained_change" if observed != explained else "numerically_consistent"})
    balances = []
    old_cash = {b["asset"]: number(b["quantity"]) for b in before["balances"]}
    new_cash = {b["asset"]: number(b["quantity"]) for b in after["balances"]}
    for asset in sorted(set(old_cash) | set(new_cash) | {e["asset"] for e in accepted if e.get("asset")}):
        matching = [e for e in accepted if e.get("asset") == asset and "cash_delta" in e]
        observed = new_cash.get(asset, ZERO) - old_cash.get(asset, ZERO)
        known = sum((number(e["cash_delta"]) for e in matching), ZERO)
        balances.append({"asset": asset, "observed_change": str(observed), "known_cash_movements": str(known),
                         "residual": str(observed - known), "status": "partial_cash_reconciliation"})
    old_orders = {o["id"] for o in before["open_orders"]}
    new_orders = {o["id"] for o in after["open_orders"]}
    orders = [{"id": order, "status": "removed_reason_unverified",
               "trade_ids": [e["id"] for e in history["events"] if e.get("order_id") == order]}
              for order in sorted(old_orders - new_orders)]
    return {"positions": positions, "balances": balances, "removed_orders": orders,
            "uncertain_events": uncertain, "status": "evidence_compared",
            "limitations": [
                "Numerical agreement is not proof of complete history or final onchain reconciliation.",
                "Only settled batch events strictly between snapshot request windows affect confirmed changes.",
                "Option expiry is not an execution timestamp; settlement entries remain candidate evidence.",
                "Cash excludes trade premium/fees, funding/PnL and settlement-value allocation: settlement currency is not normalized.",
                "Removed orders are not assumed filled; order lifecycle history is not fetched.",
            ]}


class Reconciliation:
    def __init__(self, sessions):
        self.sessions = sessions

    def pair(self, session_id, artifact_id):
        portfolios = Portfolios(self.sessions)
        after = portfolios.read(session_id, artifact_id)
        if after["source"] != "derive-authenticated" or not after.get("previous_artifact"):
            raise ValueError("Sync this account twice before reconciling activity")
        before = portfolios.read(session_id, after["previous_artifact"])
        a, b = before["snapshot"], after["snapshot"]
        if (before["source"] != "derive-authenticated" or a["account"] != b["account"]
                or a["wallet"].lower() != b["wallet"].lower()):
            raise ValueError("Snapshot account identity mismatch")
        if not milliseconds(a["observed_at"]) < milliseconds(b["observed_at"]):
            raise ValueError("Snapshots must advance in time")
        if milliseconds(b["received_at"]) - milliseconds(a["observed_at"]) > 31 * 86400 * 1000:
            raise ValueError("Snapshots must be within 31 days")
        return before, after

    def run(self, session_id, artifact_id, client):
        with self.sessions.lock():
            before, after = self.pair(session_id, artifact_id)
            a, b = before["snapshot"], after["snapshot"]
            if client.wallet.lower() != b["wallet"].lower():
                raise ValueError("Activity client wallet does not match snapshot")
            history = capture_history(client, int(b["account"]),
                                      milliseconds(a["observed_at"]), milliseconds(b["received_at"]))
            report = {"source": "derive-authenticated-history", "account": b["account"],
                      "before_artifact": after["previous_artifact"], "after_artifact": artifact_id,
                      "retrieved_at": datetime.now(timezone.utc).isoformat(),
                      **history, "comparison": compare(a, b, history)}
            report_id, _ = self.sessions.artifact(session_id, "account_reconciliation", report)
            return {"artifact_id": report_id, "source": report["source"], "account": b["account"],
                    "events": len(history["events"]), "coverage": history["coverage"],
                    "status": "evidence_compared"}

    def read(self, session_id, artifact_id):
        row = self.sessions.db.execute(
            "SELECT content FROM artifacts WHERE id=? AND session_id=? AND tool='account_reconciliation'",
            (artifact_id, session_id)).fetchone()
        if row is None:
            raise ValueError("Reconciliation report not found in this session")
        return json.loads(row["content"])
