"""Operator-owned account refresh and linked accounting/lifecycle evidence."""

import json
import uuid
from datetime import datetime, timezone
from urllib.error import URLError

from .account_ledger import cash_ledger, match_trades
from .derive import Derive
from .market_inputs import normalize_definition
from .order_evidence import OrderEvidence
from .package_evidence import capture_packages, dependencies
from .portfolio import Portfolios
from .protocols import DeriveProtocol
from .reconciliation import Reconciliation, milliseconds
from .venue_conventions import review
from .settlement_evidence import capture_transactions


class AccountOperations:
    def __init__(self, sessions, market=None):
        self.sessions = sessions
        self.market = market or Derive()

    def analyze(self, session_id, activity_id, orders_id, packages_id):
        with self.sessions.lock():
            activity = Reconciliation(self.sessions).read(session_id, activity_id)
            orders = OrderEvidence(self.sessions).read(session_id, orders_id)
            packages = self.read(session_id, packages_id, "package_evidence")
            for report in (orders, packages):
                if any(report[key] != activity[key] for key in ("account", "before_artifact", "after_artifact")):
                    raise ValueError("Evidence must belong to the same snapshot pair")
            portfolios = Portfolios(self.sessions)
            before = portfolios.read(session_id, activity["before_artifact"])["snapshot"]
            after = portfolios.read(session_id, activity["after_artifact"])["snapshot"]
            names = sorted({e["instrument"] for e in activity["events"] if "instrument" in e})
            definitions, definition_issues = {}, []
            for name in names[:100]:
                try:
                    raw = self.market.read("public/get_instrument", {"instrument_name": name})
                    kind = raw["instrument_type"]
                    if kind not in ("option", "perp", "erc20"):
                        raise ValueError("Unknown instrument kind")
                    definitions[name] = normalize_definition(raw, name, kind)
                except (KeyError, ValueError, TypeError, OverflowError):
                    definition_issues.append({"instrument": name, "reason": "invalid-definition"})
                except (URLError, TimeoutError, OSError):
                    definition_issues.append({"instrument": name, "reason": "definition-unavailable"})
            definition_issues.extend({"instrument": name, "reason": "definition-budget"} for name in names[100:])
            report = {
                "source": "derive-account-operations", "account": activity["account"],
                "before_artifact": activity["before_artifact"], "after_artifact": activity["after_artifact"],
                "activity_artifact": activity_id, "orders_artifact": orders_id, "packages_artifact": packages_id,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "definitions": definitions, "definition_issues": definition_issues,
                "cash": cash_ledger(before, after, activity, definitions),
                "lifecycle": match_trades(before, after, activity, orders, packages),
                "dependencies": dependencies(orders, packages), "venue_conventions": review(after),
                "settlement_operations": capture_transactions(self.market, activity["events"]),
                "coverage": {**activity["coverage"], **orders["coverage"], **packages["coverage"]},
            }
            identifier, _ = self.sessions.artifact(session_id, "account_operations", report)
            return {"artifact_id": identifier, "account": report["account"], "coverage": report["coverage"],
                    "cash_balances": report["cash"]["balances"], "status": "evidence_compared",
                    "complete_cash_accounting": report["cash"]["complete_cash_accounting"],
                    "complete_order_exposure": report["dependencies"]["complete_order_exposure"]}

    def packages(self, session_id, artifact_id, client):
        with self.sessions.lock():
            before, after = Reconciliation(self.sessions).pair(session_id, artifact_id)
            a, b = before["snapshot"], after["snapshot"]
            if client.wallet.lower() != b["wallet"].lower():
                raise ValueError("Package client wallet mismatch")
            report = {"source": "derive-authenticated-packages", "account": b["account"],
                      "before_artifact": after["previous_artifact"], "after_artifact": artifact_id,
                      **capture_packages(client, int(b["account"]),
                                         milliseconds(a["observed_at"]), milliseconds(b["received_at"]))}
            identifier, _ = self.sessions.artifact(session_id, "package_evidence", report)
            return {"artifact_id": identifier, "coverage": report["coverage"]}

    def refresh(self, session_id, account, client):
        with self.sessions.lock():
            self.sessions.require(session_id)
            refresh_id = uuid.uuid4().hex
            self.sessions.artifact(session_id, "account_refresh",
                                   {"refresh_id": refresh_id, "account": str(account), "status": "started"})
            try:
                snapshot = Portfolios(self.sessions).sync(session_id, DeriveProtocol(account_client=client), account)
                if not snapshot["previous_artifact"]:
                    result = {"status": "baseline_saved", "snapshot": snapshot, "coverage": {}}
                else:
                    identifier = snapshot["artifact_id"]
                    activity = Reconciliation(self.sessions).run(session_id, identifier, client)
                    orders = OrderEvidence(self.sessions).run(session_id, identifier, client)
                    packages = self.packages(session_id, identifier, client)
                    result = dict(self.analyze(session_id, activity["artifact_id"],
                                              orders["artifact_id"], packages["artifact_id"]), snapshot=snapshot)
            except BaseException:
                self.sessions.artifact(session_id, "account_refresh",
                                       {"refresh_id": refresh_id, "status": "interrupted_or_failed",
                                        "note": "Saved evidence retained; retry requires a new refresh."})
                raise
            self.sessions.artifact(session_id, "account_refresh",
                                   {"refresh_id": refresh_id, "status": result["status"],
                                    "artifact_id": result.get("artifact_id", snapshot["artifact_id"])})
            return dict(result, refresh_id=refresh_id)

    def read(self, session_id, artifact_id, tool="account_operations"):
        if tool not in ("account_operations", "package_evidence"):
            raise ValueError("Unsupported report")
        row = self.sessions.db.execute("SELECT content FROM artifacts WHERE session_id=? AND id=? AND tool=?",
                                       (session_id, artifact_id, tool)).fetchone()
        if row is None:
            raise ValueError("Account operations evidence not found in this session")
        return json.loads(row["content"])
