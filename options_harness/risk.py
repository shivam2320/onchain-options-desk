"""Snapshot-based monitoring. Policies are operator-owned, never order admission."""

import json
from datetime import datetime, timezone

from .models import ZERO, number, timestamp
from .portfolio import Portfolios, summarize
from .order_risk import project_orders


def parse_policy(raw):
    defaults = {"max_age_seconds": 300, "min_initial_margin": "0",
                "min_maintenance_margin": "0", "max_abs_position": {},
                "max_abs_position_with_orders": {}, "max_abs_greeks": []}
    allowed = set(defaults) | {"max_open_orders"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ValueError("Unknown risk policy fields")
    policy = dict(defaults, **raw)
    if type(policy["max_age_seconds"]) is not int or not 1 <= policy["max_age_seconds"] <= 86400:
        raise ValueError("max_age_seconds must be 1–86400")
    for key in ("min_initial_margin", "min_maintenance_margin"):
        value = number(policy[key])
        if value < ZERO:
            raise ValueError("Margin floors cannot be negative")
        policy[key] = str(value)
    if "max_open_orders" in policy and (
        type(policy["max_open_orders"]) is not int or not 0 <= policy["max_open_orders"] <= 1000
    ):
        raise ValueError("max_open_orders must be 0–1000")
    for field in ("max_abs_position", "max_abs_position_with_orders"):
        positions = policy[field]
        if not isinstance(positions, dict) or len(positions) > 100:
            raise ValueError("Expected at most 100 instrument quantity limits")
        normalized = {}
        for instrument, limit in positions.items():
            if not isinstance(instrument, str) or not 1 <= len(instrument) <= 100 or number(limit) < ZERO:
                raise ValueError("Invalid instrument quantity limit")
            normalized[instrument] = str(number(limit))
        policy[field] = normalized
    greeks = policy["max_abs_greeks"]
    if not isinstance(greeks, list) or len(greeks) > 100:
        raise ValueError("Expected at most 100 Greek limits")
    seen, normalized = set(), []
    for item in greeks:
        if not isinstance(item, dict) or set(item) != {"underlying", "currency", "greek", "limit"}:
            raise ValueError("Greek limits require underlying, currency, greek and limit")
        if any(not isinstance(item[k], str) or not 1 <= len(item[k]) <= 100
               for k in ("underlying", "currency", "greek")):
            raise ValueError("Invalid Greek group")
        key = (item["underlying"], item["currency"], item["greek"])
        if key in seen or item["greek"] not in ("delta", "gamma", "vega", "theta") or number(item["limit"]) < ZERO:
            raise ValueError("Invalid or duplicate Greek limit")
        seen.add(key)
        normalized.append(dict(item, limit=str(number(item["limit"]))))
    policy["max_abs_greeks"] = normalized
    return policy


def identity(evidence):
    snapshot = evidence["snapshot"]
    return json.dumps([evidence["source"], snapshot["protocol"], snapshot["account"],
                       snapshot.get("wallet", "").lower()], separators=(",", ":"))


def evaluate(snapshot, policy, now=None):
    policy = parse_policy(policy)
    clock = now or datetime.now(timezone.utc)
    age = (clock - timestamp(snapshot["observed_at"])).total_seconds()
    fresh = 0 <= age <= policy["max_age_seconds"]
    complete = snapshot.get("complete") is True
    native = snapshot["schema_version"] == 2
    checks = []

    def check(rule, status, value=None, limit=None, note=None):
        checks.append({"rule": rule, "status": status, "value": value, "limit": limit, "note": note})

    def bound(rule, value, limit, minimum=False, usable=True, note=None):
        if not fresh or not complete or not usable or value is None:
            check(rule, "unknown", str(value) if value is not None else None, str(limit), note)
            return
        value, limit = number(value), number(limit)
        breached = value < limit if minimum else abs(value) > limit
        check(rule, "breach" if breached else "pass", str(value), str(limit), note)

    check("snapshot_freshness", "pass" if fresh else "breach", str(age), str(policy["max_age_seconds"]),
          "Seconds since observation; v2 timestamps bound retrieval, not venue feed freshness.")
    check("snapshot_completeness", "pass" if complete else "unknown", complete)
    venue = snapshot.get("venue", {})
    for metric in ("initial_margin", "maintenance_margin"):
        bound(metric, venue.get(metric) if native else None, policy["min_" + metric], minimum=True,
              note="Venue-native net margin, not free cash or proposed-order capacity.")
    liquidation = venue.get("is_under_liquidation")
    check("liquidation", ("breach" if liquidation else "pass")
          if fresh and complete and type(liquidation) is bool else "unknown", liquidation)
    negative = [b.get("asset", b.get("currency")) for b in snapshot["balances"]
                if number(b["quantity"] if native else b["total"]) < ZERO]
    check("negative_collateral", ("warning" if negative else "pass") if fresh and complete else "unknown",
          negative, note="Debt/negative balances are reported without assuming venue liquidation.")
    if "max_open_orders" in policy:
        # v2 only covers get_subaccount's returned orders; count is a lower bound.
        count = len(snapshot["open_orders"])
        if fresh and count > policy["max_open_orders"]:
            check("open_order_count", "breach", count, policy["max_open_orders"])
        else:
            bound("open_order_count", count, policy["max_open_orders"], usable=not native,
                  note="Authenticated order coverage excludes separately queried trigger/algo/RFQ orders.")
    quantities = {p["instrument"]: number(p["quantity"]) for p in snapshot["positions"]}
    for instrument, limit in policy["max_abs_position"].items():
        bound("position:" + instrument, quantities.get(instrument, ZERO), limit,
              note="Absolute native position units; excludes possible open-order fills.")
    order_scenarios = project_orders(snapshot, now=clock, max_age=policy["max_age_seconds"],
                                    instruments=policy["max_abs_position_with_orders"])
    projected = {row["instrument"]: row for row in order_scenarios["instruments"]}
    for instrument, limit in policy["max_abs_position_with_orders"].items():
        row = projected[instrument]
        value = row["known_order_worst_abs"]
        status = "unknown"
        if row["baseline_usable"] and value is not None:
            if number(value) > number(limit):
                status = "breach"
            elif row["complete_bound"]:
                status = "pass"
        check("position_with_orders:" + instrument, status, value, limit,
              "Independent-fill quantity scenario, not a current position or guaranteed fill. "
              "Partial authenticated order coverage cannot produce a pass.")
    if native:
        exposures = None
        check("normalized_greeks", "unknown", note="Venue Greek units/scaling are not independently verified.")
        collateral = [{"asset": b["asset"], "quantity": b["quantity"],
                       "venue_mark_value": b["venue_mark_value"]} for b in snapshot["balances"]]
    else:
        summary = summarize(snapshot, now=clock, max_age=policy["max_age_seconds"])
        exposures = summary["exposures"]
        collateral = [{"asset": b["currency"], "quantity": b["total"]} for b in snapshot["balances"]]
        for problem in summary["issues"]:
            if problem.startswith("settlement-required:"):
                check(problem, "warning", note="Expired holding needs settlement evidence.")
    for limit in policy["max_abs_greeks"]:
        group = next((g for g in (exposures or []) if
                      (g["underlying"], g["currency"]) == (limit["underlying"], limit["currency"])), None)
        value = None if native else (group["totals"][limit["greek"]] if group else "0")
        rule = "greek:" + json.dumps([limit[k] for k in ("underlying", "currency", "greek")], separators=(",", ":"))
        bound(rule, value, limit["limit"],
              note="Absolute net Greek; currencies/underlyings remain separate. Offsetting legs can hide gross risk.")
    statuses = {c["status"] for c in checks}
    status = next((s for s in ("breach", "unknown", "warning") if s in statuses), "within_configured_limits")
    return {"status": status, "evaluated_at": clock.isoformat(), "observed_at": snapshot["observed_at"],
            "checks": checks, "collateral": collateral, "normalized_exposures": exposures,
            "order_scenarios": order_scenarios,
            "trade_eligible": None,
            "limitations": [
                "Monitoring only; no order admission, signer authority, collateral haircut model or liquidation forecast.",
                "Authenticated v2 Greeks remain unknown in normalized checks; v1 relies on operator-declared units.",
                "Held-position limits exclude pending orders; separate order-aware limits use independent-fill scenarios.",
                "No FX conversion or cross-currency collateral aggregation.",
            ]}


class Risk:
    def __init__(self, sessions):
        self.sessions, self.db = sessions, sessions.db

    def policy(self, session_id, key):
        row = self.db.execute(
            "SELECT revision,policy FROM risk_policies WHERE session_id=? AND identity=? ORDER BY revision DESC LIMIT 1",
            (session_id, key)).fetchone()
        if row is None:
            raise ValueError("Configure a risk policy for this account with the operator risk configure command")
        return row["revision"], json.loads(row["policy"])

    def configure(self, session_id, artifact_id, raw):
        policy = parse_policy(raw)
        evidence = Portfolios(self.sessions).read(session_id, artifact_id)
        key = identity(evidence)
        with self.sessions.lock():
            row = self.db.execute("SELECT MAX(revision) FROM risk_policies WHERE session_id=? AND identity=?",
                                  (session_id, key)).fetchone()
            revision = (row[0] or 0) + 1
            self.db.execute("INSERT INTO risk_policies VALUES (?,?,?,?,?)",
                            (session_id, key, revision, json.dumps(policy), datetime.now(timezone.utc).isoformat()))
        return {"revision": revision, "account": evidence["snapshot"]["account"], "policy": policy}

    def latest(self, session_id, artifact_id):
        reference = Portfolios(self.sessions).read(session_id, artifact_id)
        key, latest_at = identity(reference), timestamp(reference["snapshot"]["observed_at"])
        for row in self.db.execute(
            "SELECT id,content FROM artifacts WHERE session_id=? AND tool IN ('portfolio_sync','portfolio_import') ORDER BY rowid",
            (session_id,)):
            candidate = json.loads(row["content"])
            at = timestamp(candidate["snapshot"]["observed_at"])
            if identity(candidate) == key and at >= latest_at:
                artifact_id, latest_at = row["id"], at
        return artifact_id

    def check(self, session_id, artifact_id, now=None, latest=False):
        with self.sessions.lock():
            if latest:
                artifact_id = self.latest(session_id, artifact_id)
            evidence = Portfolios(self.sessions).read(session_id, artifact_id)
            key = identity(evidence)
            revision, policy = self.policy(session_id, key)
            report = dict(evaluate(evidence["snapshot"], policy, now), source_artifact=artifact_id,
                          source=evidence["source"], account=evidence["snapshot"]["account"],
                          policy_revision=revision, policy=policy)
            states = {r["rule"]: dict(r) for r in self.db.execute(
                "SELECT * FROM risk_states WHERE session_id=? AND identity=? AND revision=?",
                (session_id, key, revision))}
            current = all(
                timestamp(report["observed_at"]) >= timestamp(s["observed_at"])
                and timestamp(report["evaluated_at"]) >= timestamp(s["evaluated_at"])
                and (timestamp(report["observed_at"]) != timestamp(s["observed_at"]) or artifact_id == s["snapshot_id"])
                for s in states.values())
            # Even on its first evaluation, a historical snapshot must not become the monitored state.
            current = current and self.latest(session_id, artifact_id) == artifact_id
            report["updates_alert_state"] = current
            report["alert_transitions"] = []
            self.db.execute("BEGIN IMMEDIATE")
            try:
                if current:
                    for item in report["checks"]:
                        old = states.get(item["rule"])
                        previous = old["status"] if old else None
                        if previous != item["status"] and (previous is not None or item["status"] != "pass"):
                            report["alert_transitions"].append({
                                "rule": item["rule"], "previous_status": previous, "status": item["status"]})
                        self.db.execute("INSERT OR REPLACE INTO risk_states VALUES (?,?,?,?,?,?,?,?,?)",
                                        (session_id, key, revision, item["rule"], item["status"],
                                         report["observed_at"], report["evaluated_at"], artifact_id, json.dumps(item)))
                report_id, _ = self.sessions.artifact(session_id, "risk_report", report)
                for transition in report["alert_transitions"]:
                    self.db.execute(
                        "INSERT INTO risk_alerts(session_id,identity,revision,at,rule,previous_status,status,snapshot_id,report_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (session_id, key, revision, report["evaluated_at"], transition["rule"],
                         transition["previous_status"], transition["status"], artifact_id, report_id))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return dict(report, artifact_id=report_id)

    def alerts(self, session_id, artifact_id):
        key = identity(Portfolios(self.sessions).read(session_id, artifact_id))
        revision, _ = self.policy(session_id, key)
        active = [dict(row, detail=json.loads(row["detail"])) for row in self.db.execute(
            "SELECT rule,status,observed_at,evaluated_at,snapshot_id,detail FROM risk_states "
            "WHERE session_id=? AND identity=? AND revision=? AND status!='pass' ORDER BY rule",
            (session_id, key, revision))]
        transitions = [dict(row) for row in self.db.execute(
            "SELECT id,at,rule,previous_status,status,snapshot_id,report_id FROM risk_alerts "
            "WHERE session_id=? AND identity=? AND revision=? ORDER BY id DESC LIMIT 100",
            (session_id, key, revision))]
        return {"policy_revision": revision, "active": active, "transitions": transitions,
                "note": "Last evaluated state. Run a check/watch to reevaluate freshness; alerts do not refresh market data."}
