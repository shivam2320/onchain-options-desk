# Harness architecture and remaining work

The product is an extensible operating environment for onchain-options agents.
Research, monitoring, portfolio analysis, and execution are capabilities of that
environment; no single strategy defines the harness.

## Component boundaries

```text
CLI / local workspace and API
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
| Context management | Implemented core | Evidence compaction, pruning, retrieval, optional tokenizer-based context sizing and token budgets; semantic summaries and provider-exact sizing are optional extensions |
| Provider integration | Implemented foundation | Chat Completions, native Anthropic/Ollama and local Claude Code/Codex bridges; provider-specific live coverage remains ongoing |
| Domain tools | Partial | Pricing, payoff, and public Derive reads exist; volatility surfaces and portfolio-wide analytics remain |
| Protocol capabilities | Partial | Versioned read interface, public Derive tools, and operator authenticated sync exist; execution and margin admission remain |
| Portfolio state | Partial | Cash postings, trade/order/RFQ links, operation statuses and dependencies implemented; full cash coverage, algo child IDs and settlement timing remain unverified |
| Account risk monitoring | Partial | Policies, monitoring, pending-order scenarios and explicit-assumption price/IV/time stress exist; verified venue metadata/Greek normalization and complete order coverage remain |
| Execution coordinator | Planned | Route single orders and atomic packages, persist intent IDs, reconcile ambiguous outcomes |
| Signing and margin | Planned | Scoped signer boundary and venue-aware admission independent of agent reasoning |
| Settlement/accounting | Planned | Distinguish fills, chain settlement, option expiry, and final cash flows |
| Workspace/API | Implemented local core | Session browsing, queue controls, bounded evidence and run inspection, traces, memory and risk alerts |
| Operational diagnostics | Implemented local core | Integrity/readiness checks, usage overview, verified SQLite backups and explicit abandoned-work recovery |
| Evaluation | Implemented foundation / ongoing | Deterministic invariants and persisted real-model suite for tool selection, grounding, failure handling, permissions and compacted evidence recovery |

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

Combined account refresh captures snapshots, history, orders and account RFQs/
quotes and builds linked decimal cash and lifecycle reports. Browser scheduling
requests wallet approval each cycle; the CLI supports finite unattended refresh
with existing local credentials. See [account operations](account-operations.md).

Outstanding verification includes full cash-source coverage, Greek units,
algorithm child identity and option settlement execution timestamps. The full
refresh was live-verified on 2026-12-22 with unchanged USDC and empty activity/
order/package lists. Activity-bearing paths have fixture coverage.
