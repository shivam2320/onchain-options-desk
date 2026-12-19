# Harness architecture and remaining work

The product is an extensible operating environment for onchain-options agents.
Research, monitoring, portfolio analysis, and execution are capabilities of that
environment; no single strategy defines the harness.

## Component boundaries

```text
CLI / future workspace
    ├── foreground task ─────────────────────────────┐
    └── durable queue → worker → bounded agent run ──┤
                                                    ↓
                         model ↔ context ↔ typed tools
                                   │          │
                          sessions/memory     permissions
                                   │          │
                         evidence/events      integrations
                                              ├── options analytics
                                              ├── protocol market data
                                              ├── paper executor
                                              └── future portfolio/execution services
```

The model proposes tool calls. The registry validates inputs and permissions.
The runtime owns budgets and dispatch. Sessions retain evidence and messages.
Workers use the same runtime rather than maintaining a second agent loop.

## Build sequence

| Layer | Status | Completion criterion |
|---|---|---|
| Model/tool loop | Implemented foundation | Typed calls, errors, limits, and traces work with deterministic tests |
| Session persistence | Implemented foundation | Complete tool rounds survive restart and remain inspectable |
| Durable memory | Implemented foundation | Session-scoped notes with provenance, revisions, expiration, and explicit retrieval |
| Background work | Implemented foundation | Persistent queue, bounded recurring runs, cancellation, and crash recovery |
| Context management | Partial | Pruning, memory retrieval, evidence rediscovery and reported token accounting/budgets exist; evidence-aware compaction and tokenizer-aware context sizing remain |
| Provider integration | Partial | Chat Completions adapter exists; real-model behavioral evaluations and other provider adapters remain |
| Domain tools | Partial | Pricing, payoff, and public Derive reads exist; volatility surfaces and portfolio-wide analytics remain |
| Protocol capabilities | Partial | Versioned read interface, public Derive tools, and operator authenticated sync exist; execution and margin admission remain |
| Portfolio state | Partial | Authenticated snapshots, history evidence and conservative residual comparisons exist; complete cash and order lifecycle reconciliation remain |
| Account risk monitoring | Partial | Policies, monitoring, pending-order scenarios and explicit-assumption price/IV/time stress exist; verified venue metadata/Greek normalization and complete order coverage remain |
| Execution coordinator | Planned | Route single orders and atomic packages, persist intent IDs, reconcile ambiguous outcomes |
| Signing and margin | Planned | Scoped signer boundary and venue-aware admission independent of agent reasoning |
| Settlement/accounting | Planned | Distinguish fills, chain settlement, option expiry, and final cash flows |
| Workspace/API | Planned | Inspect tasks, evidence, portfolios, and action status from one interface |
| Evaluation | Ongoing | Deterministic invariants plus real-model tool selection, numeric grounding, and task-completion tests |

Implementation and validation proceed together. A real-model check is evidence
about an integration, not a substitute for implementing the remaining layers.

## Ownership rules

- **Runtime:** tool dispatch, context construction, per-run limits.
- **Memory store:** versioned session facts/notes; never grants execution authority.
- **Task queue:** scheduling and run state; never invents a successful agent result.
- **Worker:** one claimed run at a time, same model/tool path as foreground work.
- **Tool adapters:** domain calculations and protocol-specific I/O.
- **Future execution coordinator:** account-wide intent and idempotency ownership.

Task parameters are chosen by the operator at enqueue time. Workers load
credentials from their environment, not the task record. Agent tools cannot
silently enqueue more tasks or enlarge the task's permissions.

## Persistence and failure semantics

Session-scoped evidence catalogs support bounded metadata discovery and exact
tool filters. Stable insertion-order cursors let agents recover report IDs even
after earlier turns leave context. Full contents remain available through bounded
artifact reads; catalog presence does not establish success or freshness.

SQLite remains the local persistence layer. One canonical database file has one
active agent writer, enforced with an OS file lock. Queue control operations use
short SQLite transactions so tasks can be enqueued or cancelled during a run.

The worker holds the writer lock from claim through completion. A running task
found after reacquiring that lock is an abandoned run, not an expired lease:
it is marked interrupted and is not automatically redispatched. Operator retry
creates a new task with a link to the original.

Recurring work is finite and fixed-delay: a successful run schedules the next
one after its completion time. Failures, budget halts, interruptions, and
cancellations stop recurrence. There is no catch-up burst after downtime.

Cancellation is cooperative at model/tool boundaries. An in-flight synchronous
HTTP request is not forcibly killed, and already-completed effects are retained.
Future external-write tools still need their own idempotency and reconciliation.

## Memory semantics

Memory is structured local context, not hidden model reasoning. Notes have a
key, kind, text, origin, optional source artifact, and optional expiration.
Every update or deletion appends a revision. Observation entries require an
artifact from the same session. This is provenance, not automatic fact checking.

The model receives a bounded catalog of active memory keys. Full contents are
retrieved with tools and remain subject to context limits. Stored content never
changes mode, risk limits, or tool permissions. Expired notes are omitted from
search/catalog by default and explicitly marked when retrieved by key.

## Next implementation slice

Exact-instrument market evidence now feeds stress preparation with freshness,
account-time alignment and explicit model-convention checks. Extend conservative
account monitoring with verified venue valuation/Greek conventions
and complete order/conditional-order coverage. Cash-accounting and order-lifecycle
reconciliation also remain prerequisites for execution admission. The user verified
live snapshot and empty-interval history retrieval; activity-bearing paths currently
have synthetic-fixture coverage.
