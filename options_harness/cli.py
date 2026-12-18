import argparse
import json
import sys
from pathlib import Path
from urllib.error import URLError

from .demo import snapshots
from .derive import Derive
from .engine import Engine
from .store import Store
from .strategy import LongCallConfig, LongCallStrategy


def report(store):
    portfolio = store.portfolio()
    fills = [e["payload"] for e in store.events() if e["kind"] == "fill"]
    from .models import ZERO, number
    return {
        "cash": str(portfolio.cash),
        "open_positions": [
            {"instrument": p.instrument, "quantity": str(p.quantity), "cost": str(p.cost)}
            for p in portfolio.positions.values()
        ],
        "realized_pnl": str(sum((number(f["realized_pnl"]) for f in fills), ZERO)),
        "fills": len(fills),
        "note": "Cash is not NAV. Open positions are listed at cost, not current value.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extensible onchain-options agent harness")
    sub = parser.add_subparsers(dest="command", required=True)
    from .agent.cli import configure
    configure(sub.add_parser("agent", help="Agent runtime, sessions, tools, skills, and evaluations"))
    demo = sub.add_parser("demo", help="Replay two synthetic observations into a fresh in-memory account")
    demo.add_argument("--json", action="store_true")
    capture = sub.add_parser("capture", help="Save a read-only Derive ETH call snapshot")
    capture.add_argument("--output", required=True)
    capture.add_argument("--limit", type=int, default=12)
    run = sub.add_parser("run", help="Run a strategy on one snapshot or an ordered JSON array")
    run.add_argument("snapshot")
    run.add_argument("--db", default="data/paper.sqlite")
    run.add_argument("--config", help="Example strategy JSON configuration")
    run.add_argument("--replay", action="store_true", help="Use observation time as simulated clock")
    run.add_argument("--max-open-cost", default="500")
    for command in ("status", "journal"):
        p = sub.add_parser(command)
        p.add_argument("--db", default="data/paper.sqlite")
    args = parser.parse_args(argv)
    store = None
    try:
        if args.command == "agent":
            from .agent.cli import run
            return run(args)
        if args.command == "capture":
            raw = Derive().capture(args.limit)
            path = Path(args.output)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive creation avoids replacing a previous market recording.
            with path.open("x") as f:
                json.dump(raw, f, indent=2)
                f.write("\n")
            print("Saved %d option quotes to %s" % (len(raw["quotes"]), path))
            return 0
        if args.command in ("status", "journal") and not Path(args.db).is_file():
            raise ValueError("Account does not exist: %s" % args.db)
        store = Store(":memory:" if args.command == "demo" else args.db)
        if args.command == "demo":
            engine = Engine(store, LongCallStrategy())
            results = [engine.run(s, replay=True) for s in snapshots()]
            output = {"data": "synthetic demonstration", "runs": results, **report(store)}
            if args.json:
                print(json.dumps(output, indent=2))
            else:
                print("Synthetic demo — paper trading, not a historical backtest")
                for event in store.events():
                    if event["kind"] == "fill":
                        f = event["payload"]
                        print("%s %s %s @ %s | fee %s | %s" % (
                            f["side"].upper(), f["quantity"], f["instrument"],
                            f["price"], f["fee"], f["reason"],
                        ))
                print("Cash: $%s | Realized P&L: $%s | Open positions: %d" % (
                    output["cash"], output["realized_pnl"], len(output["open_positions"]),
                ))
        elif args.command == "run":
            config = LongCallConfig.parse(json.loads(Path(args.config).read_text())) if args.config else LongCallConfig()
            raw = json.loads(Path(args.snapshot).read_text())
            batch = raw if isinstance(raw, list) else [raw]
            # Validate the full batch before committing its first observation.
            from .models import Snapshot
            for item in batch:
                Snapshot.parse(item)
            engine = Engine(store, LongCallStrategy(config), args.max_open_cost)
            results = [engine.run(item, replay=args.replay) for item in batch]
            print(json.dumps({"runs": results, **report(store)}, indent=2))
        elif args.command == "status":
            print(json.dumps(report(store), indent=2))
        elif args.command == "journal":
            for event in store.events():
                print(json.dumps(event))
        return 0
    except (ValueError, KeyError, TypeError, OSError, URLError) as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()
