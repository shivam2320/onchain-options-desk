"""Built-in capabilities. Runtime imports no strategy-specific behavior."""

from .analytics import expiry_payoff, option_price
from .memory import Memory, KINDS
from .tools import Registry, Tool, object_schema
from ..derive import Derive
from ..protocols import DeriveProtocol, Protocols
from ..portfolio import Portfolios
from ..reconciliation import Reconciliation
from ..risk import Risk
from ..order_risk import OrderRisk
from ..stress import Stress, STRESS_SPEC
from ..market_inputs import MarketInputs
from ..market_stress import MarketStress, MARKET_STRESS_SPEC
from ..order_evidence import OrderEvidence


DECIMAL = {"type": "string", "minLength": 1, "maxLength": 64,
           "description": "Finite decimal string, e.g. '0.65'. Volatility uses annualized fractions."}
KIND = {"type": "string", "enum": ["C", "P"]}


def build_registry(skills, market=None, protocols=None):
    market = market or Derive()
    protocols = protocols or Protocols([DeriveProtocol(market)])
    registry = Registry()

    def add(name, description, parameters, handler, permission="read"):
        registry.register(Tool(name, description, parameters, permission, handler))

    add("order_evidence_report", "Read saved book, trigger, algo and terminal-order evidence. "
        "Check coverage, timing and overlaps. Reported filled amounts are not proof of settled trades; "
        "current order observations are not an atomic snapshot or complete RFQ coverage.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: OrderEvidence(c["sessions"]).read(c["session_id"], a["artifact_id"]))

    add("market_stress", "Run stress using saved market evidence linked to its account snapshot. Requires "
        "explicit model, currency and multiplier per holding, option rates, collateral assumptions and scenarios. "
        "Both sources must be fresh; quotes must be within 60 seconds of the account observation. "
        "Ask for missing assumptions; this is not venue margin or trading permission.",
        object_schema({"market_artifact": {"type": "string", "minLength": 1, "maxLength": 64},
                       "inputs": MARKET_STRESS_SPEC}, ["market_artifact", "inputs"]),
        lambda a, c: MarketStress(c["sessions"]).run(c["session_id"], a["market_artifact"], a["inputs"]))

    add("portfolio_market_inputs", "Fetch exact Derive contract definitions and current market inputs for "
        "saved nonzero holdings (maximum 25). Saves evidence with quote timestamps and account-time offsets. "
        "Check gaps and timing before using in hypothetical stress; rates and multipliers are not inferred.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: MarketInputs(c["sessions"], market).capture(c["session_id"], a["artifact_id"]))

    protocol_name = {"type": "string", "enum": list(protocols.adapters),
                     "description": "Connected protocol name; defaults to derive."}
    add("protocol_capabilities", "Discover connected protocol interfaces and implemented capabilities.",
        object_schema(), lambda a, c: protocols.catalog())
    add("discover_accounts", "Discover account IDs for a supplied wallet; this does not read holdings.",
        object_schema({"wallet": {"type": "string", "minLength": 42, "maxLength": 42},
                       "protocol": protocol_name}, ["wallet"]),
        lambda a, c: protocols.get(a.get("protocol", "derive")).accounts(a["wallet"]))
    add("portfolio_list", "List imported or authenticated account snapshots in this session, newest first.",
        object_schema(), lambda a, c: Portfolios(c["sessions"]).list(c["session_id"]))
    add("portfolio_summary", "Inspect a stored account snapshot. Imported v1 options have grouped exposure; "
        "authenticated v2 accounts retain venue values, mixed positions and snapshot differences. "
        "Flags staleness. Does not sync or calculate available margin.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: Portfolios(c["sessions"]).summary(c["session_id"], a["artifact_id"]))
    add("reconciliation_report", "Read saved activity evidence and snapshot comparisons. Check source "
        "coverage, uncertain events and residuals; numerical agreement is not complete reconciliation.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: Reconciliation(c["sessions"]).read(c["session_id"], a["artifact_id"]))
    add("risk_check", "Evaluate the latest saved snapshot of this account against its operator-configured "
        "policy. Records alert transitions; never refreshes account data or grants trading permission.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: Risk(c["sessions"]).check(c["session_id"], a["artifact_id"], latest=True))
    add("risk_alerts", "Read last-evaluated risk alerts for this account. Use risk_check to update freshness.",
        object_schema({"artifact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["artifact_id"]),
        lambda a, c: Risk(c["sessions"]).alerts(c["session_id"], a["artifact_id"]))
    proposal = object_schema({
        "instrument": {"type": "string", "minLength": 1, "maxLength": 100},
        "side": {"type": "string", "enum": ["buy", "sell"]},
        "quantity": {"type": "string", "minLength": 1, "maxLength": 64,
                     "description": "Positive finite decimal quantity in native instrument units."},
    }, ["instrument", "side", "quantity"])
    add("order_impact", "Calculate hypothetical quantity impact alongside known pending orders on an exact "
        "saved snapshot. Shows buy-only, sell-only and both-fill scenarios. Never submits orders or determines "
        "affordability, margin, tradability or trading permission. Proposals add to existing orders.",
        object_schema({
            "artifact_id": {"type": "string", "minLength": 1, "maxLength": 64},
            "orders": {"type": "array", "items": proposal, "minItems": 1, "maxItems": 50},
        }, ["artifact_id", "orders"]),
        lambda a, c: OrderRisk(c["sessions"]).impact(c["session_id"], a["artifact_id"], a["orders"]))
    add("portfolio_stress", "Estimate model-to-model holdings changes under price, IV and time shocks. "
        "Requires explicit baseline spot/IV/rate and collateral assumptions; v2 authenticated positions also "
        "require contract metadata. Ask for missing assumptions. Never interprets changes as venue NAV, margin "
        "or trading permission. Spot changes are relative; IV changes are additive fractions.",
        object_schema({
            "artifact_id": {"type": "string", "minLength": 1, "maxLength": 64},
            "spec": STRESS_SPEC,
        }, ["artifact_id", "spec"]),
        lambda a, c: Stress(c["sessions"]).run(c["session_id"], a["artifact_id"], a["spec"]))
    add("load_skill", "Load the workflow for an available skill by exact name.",
        object_schema({"name": {"type": "string", "enum": list(skills.items)}}, ["name"]),
        lambda args, ctx: skills.load(args["name"]))
    add("artifact_list", "Discover saved evidence in this session, including reports and failed tool results. "
        "Newest insertion first, not market observation order. Filter by exact producing tool name; use "
        "next_before to page older results. Read contents before drawing conclusions.",
        object_schema({
            "tool": {"type": "string", "minLength": 1, "maxLength": 100},
            "before": {"type": "string", "minLength": 1, "maxLength": 64},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }, []),
        lambda a, c: c["sessions"].list_artifacts(c["session_id"], **a))
    add("artifact_read", "Read a bounded slice of full tool evidence stored in this session.",
        object_schema({
            "artifact_id": {"type": "string", "minLength": 1, "maxLength": 64},
            "offset": {"type": "integer", "minimum": 0, "maximum": 10_000_000},
            "limit": {"type": "integer", "minimum": 1, "maximum": 4000},
        }, ["artifact_id"]),
        lambda a, c: c["sessions"].read_artifact(
            c["session_id"], a["artifact_id"], a.get("offset", 0), a.get("limit", 4000)))

    memory_key = {"type": "string", "minLength": 1, "maxLength": 64}
    add("memory_search", "Search this session's durable notes. Expired/deleted notes are omitted.",
        object_schema({"query": {"type": "string", "maxLength": 200},
                       "limit": {"type": "integer", "minimum": 1, "maximum": 20}}),
        lambda a, c: Memory(c["sessions"]).search(c["session_id"], a.get("query", ""), a.get("limit", 10)))
    add("memory_get", "Read one session memory key with provenance and an explicit expired flag.",
        object_schema({"key": memory_key}, ["key"]),
        lambda a, c: Memory(c["sessions"]).get(c["session_id"], a["key"]))
    add("memory_put", "Save or revise a short session note, decision, preference or observation. "
        "Observation entries require a source_artifact. Never store credentials or hidden reasoning.",
        object_schema({
            "key": memory_key, "content": {"type": "string", "minLength": 1, "maxLength": 2000},
            "kind": {"type": "string", "enum": list(KINDS)},
            "source_artifact": {"type": "string", "minLength": 1, "maxLength": 64},
            "expires_at": {"type": "string", "minLength": 1, "maxLength": 40,
                           "description": "Optional ISO 8601 timestamp with timezone."},
        }, ["key", "content", "kind"]),
        lambda a, c: Memory(c["sessions"]).put(c["session_id"], origin="agent", **a),
        permission="memory")

    def task_status(args, context):
        from .tasks import Tasks
        queue = Tasks(context["sessions"])
        if args.get("task_id"):
            return queue.inspect(args["task_id"], context["session_id"])
        return queue.list(context["session_id"], limit=10)
    add("task_status", "Inspect background tasks and results belonging to this session. "
        "Task creation and cancellation are operator CLI actions.",
        object_schema({"task_id": {"type": "string", "minLength": 1, "maxLength": 64}}), task_status)

    add("option_price", "Calculate theoretical European option premium and Greeks. "
        "Not a quote or margin estimate. Required: kind, spot, strike, days, annualized volatility.",
        object_schema({
            "kind": KIND, "spot": DECIMAL, "strike": DECIMAL, "days": DECIMAL,
            "volatility": DECIMAL, "rate": DECIMAL,
        }, ["kind", "spot", "strike", "days", "volatility"]),
        lambda args, ctx: option_price(args))

    leg = object_schema({"kind": KIND, "strike": DECIMAL, "premium": DECIMAL,
                         "quantity": DECIMAL, "multiplier": DECIMAL},
                        ["kind", "strike", "premium", "quantity"])
    add("expiry_payoff", "Compute expiry P&L scenarios for same-underlying, same-expiry option legs. "
        "Signed quantities: positive long, negative short. Inputs must share a settlement currency.",
        object_schema({
            "legs": {"type": "array", "items": leg, "minItems": 1, "maxItems": 8},
            "spots": {"type": "array", "items": DECIMAL, "minItems": 1, "maxItems": 30},
            "fees": DECIMAL,
        }, ["legs", "spots"]), lambda args, ctx: expiry_payoff(args))

    add("market_snapshot", "Read current Derive ETH calls 7–30 days out, nearest ATM. "
        "Captures sequential ticker snapshots, not an atomic market image; may return no quotes.",
        object_schema({"limit": {"type": "integer", "minimum": 1, "maximum": 12}}),
        lambda args, ctx: market.capture(args.get("limit", 6)))

    add("list_instruments", "Discover Derive option instruments, including active flags and expiry. "
        "Non-expired does not necessarily mean active. Paginated public read.",
        object_schema({
            "protocol": protocol_name,
            "currency": {"type": "string", "enum": ["ETH", "BTC", "HYPE"]},
            "page": {"type": "integer", "minimum": 1, "maximum": 100},
        }, ["currency"]),
        lambda a, c: protocols.get(a.get("protocol", "derive")).instruments(a["currency"], a.get("page", 1)))
    add("get_ticker", "Read one exact Derive instrument ticker; discover its name first.",
        object_schema({"instrument_name": {"type": "string", "minLength": 1, "maxLength": 100},
                       "protocol": protocol_name},
                      ["instrument_name"]),
        lambda a, c: protocols.get(a.get("protocol", "derive")).ticker(a["instrument_name"]))

    def paper_example(args, context):
        from ..demo import snapshots
        from ..engine import Engine
        from ..store import Store
        from ..strategy import LongCallStrategy
        from ..cli import report
        store = Store(":memory:")
        try:
            engine = Engine(store, LongCallStrategy())
            for snapshot in snapshots():
                engine.run(snapshot, replay=True)
            return {"source": "synthetic-paper-example", "account": report(store),
                    "fills": [e["payload"] for e in store.events() if e["kind"] == "fill"],
                    "note": "Fresh temporary account; no live orders or persistent paper positions."}
        finally:
            store.close()
    add("paper_example", "Run the isolated synthetic call strategy example. "
        "This demonstrates execution/accounting, not historical performance.",
        object_schema(), paper_example, permission="paper")
    return registry
