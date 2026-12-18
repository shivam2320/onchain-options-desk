import json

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
    for p in (ask, demo, listing, show):
        p.add_argument("--db", default="data/agent.sqlite")


def run(args):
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
        limits = Limits(max_steps=args.max_steps, max_tool_calls=args.max_tool_calls)
    else:
        model, limits = DemoModel(), Limits()
    sessions = Sessions(args.db)
    try:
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
