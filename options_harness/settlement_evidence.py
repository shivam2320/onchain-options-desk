"""Request-bound operation status reads, sanitized before persistence."""

from datetime import datetime, timezone
from urllib.error import URLError


STATES = {"Batching", "Executing", "Da", "Proving", "Settling", "Settled",
          "BatchingError", "ExecutingError", "DaError", "ProvingError", "SettlingError", "SettledError"}


def capture_transactions(client, events, limit=50):
    identifiers = sorted({e["op_uuid"] for e in events if e.get("op_uuid")})
    records = []
    for identifier in identifiers[:limit]:
        row = {"operation_id": identifier, "status": None, "transaction_hash": None,
               "observed_at": datetime.now(timezone.utc).isoformat(), "issue": None}
        try:
            result = client.read("public/get_transaction", {"op_uuid": identifier})
            if not isinstance(result, dict):
                raise ValueError("Invalid settlement response")
            status, tx = result.get("status"), result.get("transaction_hash")
            if status is not None and status not in STATES:
                raise ValueError("Unknown settlement state")
            if tx is not None and (not isinstance(tx, str) or not 1 <= len(tx) <= 100):
                raise ValueError("Invalid transaction reference")
            row.update(status=status, transaction_hash=tx)
            if status is None:
                row["issue"] = "not-picked-up-for-settlement"
        except (KeyError, TypeError, ValueError):
            row["issue"] = "invalid-settlement-response"
        except (URLError, TimeoutError, OSError):
            row["issue"] = "settlement-request-failed"
        records.append(row)
    return {"records": records, "omitted_operations": len(identifiers[limit:]),
            "complete": len(identifiers) <= limit and all(r["issue"] is None for r in records),
            "note": "Latest venue status, not historical settlement time or independent chain verification. "
                    "Serialized operation data and remote error logs are never retained."}
