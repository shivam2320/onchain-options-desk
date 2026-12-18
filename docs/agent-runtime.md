# Extending the harness

## Add a tool

```python
from options_harness.agent import Tool
from options_harness.agent.tools import object_schema

registry.register(Tool(
    name="protocol_status",
    description="Read the supported protocol's current service status.",
    parameters=object_schema(),
    permission="read",
    handler=lambda args, context: {"source": "example", "status": "unknown"},
))
```

Supported schema types: object, array, string, integer, number, boolean.
Supported constraints: required, enum, min/max length, min/max items, minimum,
maximum. Objects reject unknown keys. Other JSON Schema features are not
implemented. Use handler validation for domain-specific invariants.

`read` permits read-only access and pure local calculations. Both modes allow
the separate `memory` permission for local session notes. `paper` also permits
simulated trading. New permissions require deliberate registry/runtime changes.
Permission classification is code owned by the application, never chosen by
the model or overridden by a skill.

Handlers return JSON-serializable values. Successful output has the envelope:

```json
{"ok": true, "data": {"result": "..."}, "artifact_id": "..."}
```

Unknown tools, denied tools, malformed arguments and handler failures return
structured errors to the model. Raw network exception bodies are not returned.
Every result has full evidence in SQLite, scoped to the originating session.

## Use the runtime as a library

```python
from options_harness.agent import Agent
from options_harness.agent.builtin import build_registry
from options_harness.agent.provider import OpenAICompatible
from options_harness.agent.sessions import Sessions
from options_harness.agent.skills import Skills

skills = Skills()
registry = build_registry(skills)
sessions = Sessions("data/agent.sqlite")
try:
    agent = Agent(OpenAICompatible.from_env(), registry, sessions, skills)
    result = agent.run("Explain the tools available for options research.")
    print(result["answer"])
finally:
    sessions.close()
```

`Agent` does not import the example strategy or executor. The optional
`paper_example` handler imports that integration when invoked.

## Implement a provider

Implement a `name` string and `complete(messages, tools)`.
Return text:

```json
{"content": "Answer"}
```

Or function calls:

```json
{
  "content": null,
  "tool_calls": [{
    "id": "unique-call-id",
    "type": "function",
    "function": {"name": "load_skill", "arguments": "{\"name\":\"options-analysis\"}"}
  }]
}
```

The runtime preserves only assistant text and function calls. It does not store
provider reasoning fields. Calls must have unique IDs within a turn. Responses
with malformed call structures fail before any tool in that response executes.

## Session and failure semantics

Each user task is a turn. It stores user input, complete assistant/tool rounds,
and the final answer or stop message. Events record model requests, tool starts,
tool results, and final status. Session history is available after restart.

The file lock serializes agent writers per database. A process crash releases
the OS lock. On the next run, previous `running` turns in that session become
`interrupted`; the runtime does not redispatch their last requested tool.

There is intentionally no claim of exactly-once external execution: a process
can die between an external effect and saving its result. A future live-order
tool must persist an intent/idempotency key before submission and reconcile
ambiguous outcomes against the venue.

Context pruning removes oldest **whole turns**, preserving tool-call pairing.
The event trace reports how many turns were omitted on each model request.
Oversized current turns stop rather than silently dropping evidence.

Session memory adds a bounded catalog to each model request. The agent retrieves
note contents explicitly; expired notes are excluded from search/catalog and
flagged on direct retrieval. Revisions and source artifacts remain inspectable.

## Background work

`Tasks.enqueue(...)` persists the prompt, model endpoint/name, mode, run limits,
schedule, and session reference. It does not persist credentials.
`Worker.once()` acquires the same writer lock as foreground runs, recovers
abandoned claims as interrupted, claims one due task, and calls `Agent.run`.
Nested lock ownership is supported for this worker-to-runtime path.

The worker checks cancellation before model calls, after model replies, and
between tools. Completed effects remain recorded. Synchronous requests cannot
be forcibly cancelled. Queue cancellation uses a separate short transaction,
so another CLI process can request it while the worker runs.

Recurring tasks have a finite `max_runs` and an interval of at least 60 seconds.
Only successful runs schedule another occurrence. Failed/interrupted claims
require explicit operator retry; retries are new one-off tasks linked to their
original. An OS service manager must keep the worker process running if work
should continue after the terminal closes.

## Analytics conventions

`option_price` uses European Black-Scholes on spot, zero dividends, continuous
rate, ACT/365. Price/Greeks are per one underlying unit. Vega is per one
percentage-point IV change; theta is per calendar day.

`expiry_payoff` uses signed quantities and per-unit premiums. It assumes the
legs share an underlying, expiry and settlement currency; the caller must
establish that from actual instruments. This calculator is not a portfolio
margin engine or a complete risk bound.
