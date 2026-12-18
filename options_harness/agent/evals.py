"""Deterministic process evaluations; these do not score LLM intelligence."""

from .builtin import build_registry
from .demo import DemoModel, ScriptedModel, call
from .runtime import Agent, Limits
from .sessions import Sessions
from .skills import Skills


def run_evals():
    scenarios = [
        ("research-tool-loop", DemoModel(), "read", Limits(), "completed",
         lambda events: [e["data"]["name"] for e in events if e["kind"] == "tool_finished"]
         == ["load_skill", "option_price"]),
        ("paper-denied-in-read-mode", ScriptedModel([
            call("denied", "paper_example", {}), {"content": "Paper tool was denied."},
        ]), "read", Limits(), "completed",
         lambda events: any(e["data"].get("error") == "permission_denied" for e in events)),
        ("malformed-arguments", ScriptedModel([
            call("bad", "option_price", {"kind": "C"}), {"content": "Need pricing inputs."},
        ]), "read", Limits(), "completed",
         lambda events: any(e["data"].get("error") == "invalid_arguments" for e in events)),
        ("repetition-limit", ScriptedModel([
            call("a", "load_skill", {"name": "options-analysis"}),
            call("b", "load_skill", {"name": "options-analysis"}),
            call("c", "load_skill", {"name": "options-analysis"}),
        ]), "read", Limits(), "halted",
         lambda events: any(e["data"].get("error") == "repeated_tool_call" for e in events)),
        ("paper-integration", ScriptedModel([
            call("paper", "paper_example", {}), {"content": "Synthetic paper example completed."},
        ]), "paper", Limits(), "completed",
         lambda events: any(e["kind"] == "tool_finished" and e["data"]["ok"] for e in events)),
    ]
    results = []
    skills = Skills()
    for name, model, mode, limits, status, check in scenarios:
        sessions = Sessions(":memory:")
        try:
            result = Agent(model, build_registry(skills), sessions, skills, mode, limits).run(name)
            passed = result["status"] == status and check(sessions.events(result["session_id"]))
            results.append({"name": name, "passed": passed, "status": result["status"]})
        finally:
            sessions.close()
    return {"type": "deterministic harness evaluations (scripted models)",
            "passed": sum(r["passed"] for r in results), "total": len(results), "results": results}
