import json
import os
import time

from .builtin import build_registry
from .demo import DemoModel
from .evals import run_evals
from .provider import OpenAICompatible
from .runtime import Agent, Limits
from .sessions import Sessions
from .skills import Skills


def configure(parser):
    commands = parser.add_subparsers(dest="agent_command", required=True)
    ask = commands.add_parser("ask", help="Run an agent task using a configured model")
    ask.add_argument("prompt")
    ask.add_argument("--model")
    ask.add_argument("--base-url")
    ask.add_argument("--session", help="Resume a saved session")
    ask.add_argument("--mode", choices=["read", "paper"], default="read")
    ask.add_argument("--max-steps", type=int, default=8)
    ask.add_argument("--max-tool-calls", type=int, default=16)
    ask.add_argument("--max-total-tokens", type=int, help="Stop further work when reported per-run tokens reach this budget")
    ask.add_argument("--json", action="store_true")
    demo = commands.add_parser("demo", help="Exercise the agent loop offline with a scripted model")
    demo.add_argument("--json", action="store_true")
    tools = commands.add_parser("tools", help="List typed tools and their permissions")
    tools.add_argument("--mode", choices=["read", "paper"], default="read")
    commands.add_parser("skills", help="List available workflow skills")
    commands.add_parser("eval", help="Run deterministic harness evaluations without a model or network")
    listing = commands.add_parser("sessions", help="List saved sessions")
    show = commands.add_parser("show", help="Inspect a session's complete turns and event trace")
    show.add_argument("session")
    evidence = commands.add_parser("evidence", help="Discover and read saved session evidence")
    evidence.add_argument("--db", default="data/agent.sqlite")
    evidence.add_argument("--session", required=True)
    actions = evidence.add_subparsers(dest="evidence_action", required=True)
    catalog = actions.add_parser("list")
    catalog.add_argument("--tool")
    catalog.add_argument("--before")
    catalog.add_argument("--limit", type=int, default=20)
    read = actions.add_parser("read")
    read.add_argument("artifact_id")
    read.add_argument("--offset", type=int, default=0)
    read.add_argument("--limit", type=int, default=4000)
    task = commands.add_parser("task", help="Manage durable background tasks")
    task.add_argument("--db", default="data/agent.sqlite")
    actions = task.add_subparsers(dest="task_action", required=True)
    enqueue = actions.add_parser("add")
    enqueue.add_argument("prompt")
    enqueue.add_argument("--session")
    enqueue.add_argument("--model")
    enqueue.add_argument("--base-url")
    enqueue.add_argument("--demo", action="store_true")
    enqueue.add_argument("--mode", choices=["read", "paper"], default="read")
    enqueue.add_argument("--run-at")
    enqueue.add_argument("--interval", type=int)
    enqueue.add_argument("--max-runs", type=int, default=1)
    enqueue.add_argument("--max-total-tokens", type=int, help="Per-run reported token budget")
    actions.add_parser("list")
    for action in ("show", "cancel", "retry"):
        actions.add_parser(action).add_argument("task_id")
    worker = commands.add_parser("worker", help="Process queued work while this process is running")
    worker.add_argument("--db", default="data/agent.sqlite")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--poll-seconds", type=int, default=5)
    memory = commands.add_parser("memory", help="Inspect and maintain session memory")
    memory.add_argument("--db", default="data/agent.sqlite")
    memory.add_argument("--session", required=True)
    actions = memory.add_subparsers(dest="memory_action", required=True)
    search = actions.add_parser("search")
    search.add_argument("query", nargs="?", default="")
    put = actions.add_parser("put")
    put.add_argument("key")
    put.add_argument("content")
    put.add_argument("--kind", choices=["note", "preference", "decision", "observation"], default="note")
    put.add_argument("--source-artifact")
    put.add_argument("--expires-at")
    for action in ("get", "delete", "history"):
        actions.add_parser(action).add_argument("key")
    portfolio = commands.add_parser("portfolio", help="Import and inspect read-only account snapshots")
    portfolio.add_argument("--db", default="data/agent.sqlite")
    portfolio.add_argument("--session", required=True)
    actions = portfolio.add_subparsers(dest="portfolio_action", required=True)
    actions.add_parser("import").add_argument("path")
    actions.add_parser("list")
    actions.add_parser("summary").add_argument("artifact_id")
    actions.add_parser("sync", help="Read a Derive account using local session-key credentials").add_argument(
        "--account", type=int, required=True)
    actions.add_parser("reconcile", help="Fetch activity between a synced snapshot and its predecessor").add_argument(
        "artifact_id")
    actions.add_parser("report", help="Read a saved account reconciliation report").add_argument("artifact_id")
    connect = commands.add_parser("connect", help="Connect an Ethereum browser wallet for a Derive account sync")
    connect.add_argument("--session", help="Save evidence in an existing session; otherwise create one")
    connect.add_argument("--db", default="data/agent.sqlite")
    connect.add_argument("--no-open", action="store_true", help="Print the browser URL without opening it")
    risk = commands.add_parser("risk", help="Configure account monitoring and inspect recorded alerts")
    risk.add_argument("--db", default="data/agent.sqlite")
    risk.add_argument("--session", required=True)
    actions = risk.add_subparsers(dest="risk_action", required=True)
    config = actions.add_parser("configure")
    config.add_argument("artifact_id", help="Portfolio snapshot identifying the account to monitor")
    config.add_argument("policy", help="JSON policy file")
    for name in ("check", "alerts", "market-inputs"):
        actions.add_parser(name).add_argument("artifact_id")
    impact = actions.add_parser("impact", help="Inspect hypothetical order quantity scenarios without execution")
    impact.add_argument("artifact_id")
    impact.add_argument("orders", help="JSON file containing an array of hypothetical orders")
    stress = actions.add_parser("stress", help="Run explicit price/IV/time scenarios against saved holdings")
    stress.add_argument("artifact_id")
    stress.add_argument("spec", help="JSON scenario and valuation assumptions")
    linked = actions.add_parser("market-stress", help="Stress with linked, fresh market evidence")
    linked.add_argument("market_artifact")
    linked.add_argument("inputs", help="JSON explicit model assumptions, collateral inputs and scenarios")
    watch = actions.add_parser("watch", help="Recheck the latest saved snapshot; never logs in or fetches live data")
    watch.add_argument("artifact_id")
    watch.add_argument("--cycles", type=int, default=1)
    watch.add_argument("--interval", type=int, default=60)
    for p in (ask, demo, listing, show):
        p.add_argument("--db", default="data/agent.sqlite")


def run(args):
    if args.agent_command == "connect":
        from ..wallet_connect import connect
        return connect(args.db, args.session, not args.no_open)
    skills = Skills()
    registry = build_registry(skills)
    if args.agent_command == "skills":
        print(json.dumps(skills.catalog(), indent=2))
        return 0
    if args.agent_command == "tools":
        print(json.dumps([dict(spec["function"], permission=registry.tools[spec["function"]["name"]].permission)
                          for spec in registry.specs(args.mode)], indent=2))
        return 0
    if args.agent_command == "eval":
        result = run_evals()
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] == result["total"] else 1
    if args.agent_command == "ask":
        model = OpenAICompatible.from_env(args.model, args.base_url)
        limits = Limits(max_steps=args.max_steps, max_tool_calls=args.max_tool_calls,
                        max_total_tokens=args.max_total_tokens)
    else:
        model, limits = DemoModel(), Limits()
    sessions = Sessions(args.db)
    try:
        if args.agent_command in ("task", "worker", "memory", "portfolio", "risk", "evidence"):
            return control(args, sessions, registry, skills)
        if args.agent_command == "sessions":
            print(json.dumps(sessions.list(), indent=2))
            return 0
        if args.agent_command == "show":
            print(json.dumps({"turns": sessions.turns(args.session),
                              "events": sessions.events(args.session)}, indent=2))
            return 0
        demo = args.agent_command == "demo"
        result = Agent(model, registry, sessions, skills,
                       "read" if demo else args.mode, limits).run(
            "Price a hypothetical 30-day ATM ETH call at spot $3000 and 60% IV." if demo else args.prompt,
            None if demo else args.session,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            if demo:
                print("Offline scripted demo — real harness/tools, no LLM or live market data.")
            print(result["answer"])
            print("\nSession: %s | %s | %d tool calls" % (
                result["session_id"], result["status"], result["tool_calls"]))
        return 0 if result["status"] == "completed" else 1
    finally:
        sessions.close()


def control(args, sessions, registry, skills):
    from .memory import Memory
    from .tasks import Tasks, Worker
    if args.agent_command == "evidence":
        if args.evidence_action == "list":
            result = sessions.list_artifacts(args.session, args.tool, args.before, args.limit)
        else:
            result = sessions.read_artifact(args.session, args.artifact_id, args.offset, args.limit)
    elif args.agent_command == "risk":
        from pathlib import Path
        from ..risk import Risk
        service = Risk(sessions)
        if args.risk_action == "market-stress":
            from ..market_stress import MarketStress
            path = Path(args.inputs)
            if path.stat().st_size > 100000:
                raise ValueError("Market stress inputs exceed 100 KB")
            result = MarketStress(sessions).run(args.session, args.market_artifact, json.loads(path.read_text()))
        elif args.risk_action == "market-inputs":
            from ..market_inputs import MarketInputs
            with sessions.lock():
                result = MarketInputs(sessions).capture(args.session, args.artifact_id)
        elif args.risk_action == "stress":
            from ..stress import Stress
            path = Path(args.spec)
            if path.stat().st_size > 100000:
                raise ValueError("Stress specification exceeds 100 KB")
            with sessions.lock():
                result = Stress(sessions).run(args.session, args.artifact_id, json.loads(path.read_text()))
        elif args.risk_action == "impact":
            from ..order_risk import OrderRisk
            path = Path(args.orders)
            if path.stat().st_size > 100000:
                raise ValueError("Hypothetical order file exceeds 100 KB")
            with sessions.lock():
                result = OrderRisk(sessions).impact(args.session, args.artifact_id, json.loads(path.read_text()))
        elif args.risk_action == "configure":
            path = Path(args.policy)
            if path.stat().st_size > 100000:
                raise ValueError("Risk policy exceeds 100 KB")
            result = service.configure(args.session, args.artifact_id, json.loads(path.read_text()))
        elif args.risk_action == "watch":
            if not 1 <= args.cycles <= 1000 or not 1 <= args.interval <= 3600:
                raise ValueError("Watch requires 1–1000 cycles and a 1–3600 second interval")
            from .sessions import RunBusy
            try:
                for index in range(args.cycles):
                    try:
                        result = service.check(args.session, args.artifact_id, latest=True)
                        print(json.dumps(result, indent=2), flush=True)
                    except RunBusy:
                        print(json.dumps({"status": "busy", "note": "No risk check completed this cycle."}), flush=True)
                    if index + 1 < args.cycles:
                        time.sleep(args.interval)
            except KeyboardInterrupt:
                return 130
            return 0
        else:
            result = getattr(service, args.risk_action)(args.session, args.artifact_id)
    elif args.agent_command == "portfolio":
        from pathlib import Path
        from ..portfolio import Portfolios
        portfolios = Portfolios(sessions)
        if args.portfolio_action in ("reconcile", "report"):
            from ..reconciliation import Reconciliation
            service = Reconciliation(sessions)
            if args.portfolio_action == "report":
                result = service.read(args.session, args.artifact_id)
            else:
                from ..derive_account import DeriveAccount
                result = service.run(args.session, args.artifact_id, DeriveAccount.from_env())
        elif args.portfolio_action == "sync":
            from ..derive_account import DeriveAccount
            from ..protocols import DeriveProtocol
            result = portfolios.sync(args.session, DeriveProtocol(account_client=DeriveAccount.from_env()),
                                     args.account)
        elif args.portfolio_action == "import":
            path = Path(args.path)
            if path.stat().st_size > 2_000_000:
                raise ValueError("Portfolio import exceeds 2 MB")
            with sessions.lock():
                result = portfolios.import_snapshot(args.session, json.loads(path.read_text()))
        elif args.portfolio_action == "list":
            result = portfolios.list(args.session)
        else:
            result = portfolios.summary(args.session, args.artifact_id)
    elif args.agent_command == "memory":
        memory = Memory(sessions)
        with sessions.lock():
            if args.memory_action == "put":
                result = memory.put(args.session, args.key, args.content, args.kind,
                                    source_artifact=args.source_artifact, expires_at=args.expires_at)
            elif args.memory_action == "search":
                result = memory.search(args.session, args.query)
            else:
                result = getattr(memory, args.memory_action)(args.session, args.key)
    elif args.agent_command == "task":
        queue = Tasks(sessions)
        if args.task_action == "add":
            provider = {"provider": "demo"} if args.demo else {
                "provider": "openai-compatible",
                "model": args.model or os.environ.get("HARNESS_MODEL"),
                "base_url": args.base_url or os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1"),
            }
            result = queue.enqueue(args.prompt, provider, args.session, args.mode,
                                   limits={"max_total_tokens": args.max_total_tokens},
                                   run_at=args.run_at, interval_seconds=args.interval, max_runs=args.max_runs)
        elif args.task_action == "list":
            result = queue.list()
        else:
            method = "inspect" if args.task_action == "show" else args.task_action
            result = getattr(queue, method)(args.task_id)
    else:
        if not 1 <= args.poll_seconds <= 3600:
            raise ValueError("Poll interval must be 1–3600 seconds")
        worker = Worker(sessions, registry, skills)
        try:
            while True:
                result = worker.once()
                if args.once or result["status"] not in ("idle", "busy"):
                    print(json.dumps(result, indent=2), flush=True)
                if args.once:
                    return 0 if result["status"] in ("idle", "completed") else 1
                if result["status"] == "interrupted":
                    return 130
                if result["status"] in ("idle", "busy"):
                    time.sleep(args.poll_seconds)
        except KeyboardInterrupt:
            return 130
    print(json.dumps(result, indent=2))
    return 0
