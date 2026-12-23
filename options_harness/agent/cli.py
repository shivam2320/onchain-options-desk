import json
import os
import time

from .builtin import build_registry
from .demo import DemoModel
from .evals import run_evals
from .providers import configured_model, PROVIDERS, DEFAULT_URLS
from .runtime import Agent, Limits
from .sessions import Sessions
from .skills import Skills


def configure(parser):
    commands = parser.add_subparsers(dest="agent_command", required=True)
    ask = commands.add_parser("ask", help="Run an agent task using a configured model")
    ask.add_argument("prompt")
    ask.add_argument("--model")
    ask.add_argument("--provider", choices=PROVIDERS)
    ask.add_argument("--base-url")
    ask.add_argument("--session", help="Resume a saved session")
    ask.add_argument("--mode", choices=["read", "paper"], default="read")
    ask.add_argument("--max-steps", type=int, default=8)
    ask.add_argument("--max-tool-calls", type=int, default=16)
    ask.add_argument("--max-total-tokens", type=int, help="Stop further work when reported per-run tokens reach this budget")
    ask.add_argument("--max-context-tokens", type=int)
    ask.add_argument("--context-encoding", choices=["cl100k_base", "o200k_base"], default="cl100k_base")
    ask.add_argument("--response-token-reserve", type=int, default=2048)
    ask.add_argument("--json", action="store_true")
    demo = commands.add_parser("demo", help="Exercise the agent loop offline with a scripted model")
    demo.add_argument("--json", action="store_true")
    tools = commands.add_parser("tools", help="List typed tools and their permissions")
    tools.add_argument("--mode", choices=["read", "paper"], default="read")
    commands.add_parser("skills", help="List available workflow skills")
    workspace = commands.add_parser("workspace", help="Open the local operator workspace and API")
    workspace.add_argument("--db", default="data/agent.sqlite")
    workspace.add_argument("--port", type=int, default=0)
    workspace.add_argument("--no-open", action="store_true")
    workspace.add_argument("--worker", action="store_true", help="Run a cooperative task worker with the workspace")
    workspace.add_argument("--provider", choices=PROVIDERS)
    workspace.add_argument("--model")
    workspace.add_argument("--base-url")
    doctor = commands.add_parser("doctor", help="Inspect local integrity, usage, recovery and provider readiness")
    doctor.add_argument("--db", default="data/agent.sqlite")
    doctor.add_argument("--provider", choices=PROVIDERS)
    doctor.add_argument("--model")
    doctor.add_argument("--base-url")
    recovery = commands.add_parser("recover", help="Mark abandoned work interrupted without replaying it")
    recovery.add_argument("--db", default="data/agent.sqlite")
    backup = commands.add_parser("backup", help="Create a consistent SQLite backup at a new path")
    backup.add_argument("--db", default="data/agent.sqlite")
    backup.add_argument("destination")
    commands.add_parser("eval", help="Run deterministic harness evaluations without a model or network")
    live = commands.add_parser("eval-live", help="Run bounded real-model evaluations on synthetic fixtures")
    live.add_argument("--provider", choices=PROVIDERS)
    live.add_argument("--model")
    live.add_argument("--base-url")
    live.add_argument("--db", default="data/agent.sqlite")
    live.add_argument("--repeats", type=int, default=1)
    live.add_argument("--max-total-tokens", type=int)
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
    enqueue.add_argument("--provider", choices=PROVIDERS)
    enqueue.add_argument("--base-url")
    enqueue.add_argument("--demo", action="store_true")
    enqueue.add_argument("--mode", choices=["read", "paper"], default="read")
    enqueue.add_argument("--run-at")
    enqueue.add_argument("--interval", type=int)
    enqueue.add_argument("--max-runs", type=int, default=1)
    enqueue.add_argument("--max-total-tokens", type=int, help="Per-run reported token budget")
    enqueue.add_argument("--max-context-tokens", type=int)
    enqueue.add_argument("--context-encoding", choices=["cl100k_base", "o200k_base"], default="cl100k_base")
    enqueue.add_argument("--response-token-reserve", type=int, default=2048)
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
    actions.add_parser("orders", help="Capture current and terminal order evidence for a snapshot pair").add_argument(
        "artifact_id")
    actions.add_parser("order-report", help="Read saved order lifecycle evidence").add_argument("artifact_id")
    actions.add_parser("packages", help="Capture account RFQs and quotes").add_argument("artifact_id")
    actions.add_parser("operations-report", help="Read linked accounting and lifecycle evidence").add_argument("artifact_id")
    analysis = actions.add_parser("analyze", help="Join activity, order and package evidence for one snapshot pair")
    analysis.add_argument("activity_artifact")
    analysis.add_argument("orders_artifact")
    analysis.add_argument("packages_artifact")
    refresh = actions.add_parser("refresh", help="Refresh authenticated account, history, orders and RFQs")
    refresh.add_argument("--account", type=int, required=True)
    refresh.add_argument("--cycles", type=int, default=1)
    refresh.add_argument("--interval", type=int, default=60)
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
    if args.agent_command == "workspace":
        from ..workspace import serve
        if not 0 <= args.port <= 65535:
            raise ValueError("Port must be 0–65535")
        provider = args.provider or os.environ.get("HARNESS_PROVIDER")
        config = None
        if provider:
            if provider not in PROVIDERS:
                raise ValueError("Unknown provider")
            model = args.model or os.environ.get("HARNESS_MODEL") or (
                "default" if provider in ("claude-code", "codex-cli") else None)
            base = args.base_url or os.environ.get("HARNESS_BASE_URL") or DEFAULT_URLS[provider]
            configured_model(provider, model, base, from_env=False)
            config = {"provider": provider, "model": model, "base_url": base}
        elif args.model or args.base_url:
            raise ValueError("Choose --provider when configuring the workspace model")
        return serve(args.db, config, args.port, args.worker, not args.no_open)
    if args.agent_command in ("doctor", "recover", "backup"):
        from .operations import doctor, recover, backup
        sessions = Sessions(args.db)
        try:
            if args.agent_command == "doctor":
                result = doctor(sessions, args.provider, args.model, args.base_url)
            elif args.agent_command == "recover":
                result = recover(sessions)
            else:
                result = backup(sessions, args.destination)
            print(json.dumps(result, indent=2))
            return 0 if result.get("healthy", True) else 1
        finally:
            sessions.close()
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
    if args.agent_command == "eval-live":
        from .live_evals import run_live_evals
        provider = args.provider or os.environ.get("HARNESS_PROVIDER", "openai-compatible")
        # Validate configuration before creating evaluation records.
        configured_model(provider, args.model, args.base_url)
        sessions = Sessions(args.db)
        try:
            with sessions.lock():
                result = run_live_evals(lambda: configured_model(provider, args.model, args.base_url),
                                        sessions, provider, args.repeats,
                                        Limits(max_steps=5, max_tool_calls=8, max_total_tokens=args.max_total_tokens))
            print(json.dumps(result, indent=2))
            return 0 if result["passed"] == result["total"] else 1
        finally:
            sessions.close()
    if args.agent_command == "ask":
        model = configured_model(args.provider, args.model, args.base_url)
        limits = Limits(max_steps=args.max_steps, max_tool_calls=args.max_tool_calls,
                        max_total_tokens=args.max_total_tokens, max_context_tokens=args.max_context_tokens,
                        context_encoding=args.context_encoding, response_token_reserve=args.response_token_reserve)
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
        if args.portfolio_action in ("refresh", "packages", "analyze", "operations-report"):
            from ..account_operations import AccountOperations
            service = AccountOperations(sessions)
            if args.portfolio_action == "operations-report":
                result = service.read(args.session, args.artifact_id)
            elif args.portfolio_action == "analyze":
                result = service.analyze(args.session, args.activity_artifact,
                                         args.orders_artifact, args.packages_artifact)
            elif args.portfolio_action == "packages":
                from ..derive_account import DeriveAccount
                result = service.packages(args.session, args.artifact_id, DeriveAccount.from_env())
            else:
                from ..derive_account import DeriveAccount
                if not 1 <= args.cycles <= 1000 or not 60 <= args.interval <= 86400:
                    raise ValueError("Refresh requires 1–1000 cycles and a 60–86400 second interval")
                client = DeriveAccount.from_env()
                try:
                    for cycle in range(args.cycles):
                        result = service.refresh(args.session, args.account, client)
                        print(json.dumps(result, indent=2), flush=True)
                        if any(not c["complete"] and c["reason"] in (
                                "LOGIN_EXPIRED", "VENUE_REJECTED", "VENUE_UNREACHABLE", "VENUE_HTTP_ERROR")
                               for c in result["coverage"].values()):
                            return 1
                        if cycle + 1 < args.cycles:
                            time.sleep(args.interval)
                except KeyboardInterrupt:
                    return 130
                return 0
        elif args.portfolio_action in ("orders", "order-report"):
            from ..order_evidence import OrderEvidence
            service = OrderEvidence(sessions)
            if args.portfolio_action == "order-report":
                result = service.read(args.session, args.artifact_id)
            else:
                from ..derive_account import DeriveAccount
                result = service.run(args.session, args.artifact_id, DeriveAccount.from_env())
        elif args.portfolio_action in ("reconcile", "report"):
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
            provider_name = args.provider or os.environ.get("HARNESS_PROVIDER", "openai-compatible")
            if provider_name not in PROVIDERS:
                raise ValueError("Unknown model provider")
            provider = {"provider": "demo"} if args.demo else {
                "provider": provider_name,
                "model": args.model or os.environ.get("HARNESS_MODEL") or
                         ("default" if provider_name in ("claude-code", "codex-cli") else None),
                "base_url": args.base_url or os.environ.get("HARNESS_BASE_URL", DEFAULT_URLS[provider_name]),
            }
            result = queue.enqueue(args.prompt, provider, args.session, args.mode,
                                   limits={"max_total_tokens": args.max_total_tokens,
                                           "max_context_tokens": args.max_context_tokens,
                                           "context_encoding": args.context_encoding,
                                           "response_token_reserve": args.response_token_reserve},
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
