# Options Harness

An extensible **agent harness for onchain options**: connect a model, give it
typed tools and reusable skills, and retain a trace of the work it performs.

```text
User task → Agent loop → Typed tools → Evidence → Answer
                │             │
         sessions/context   permissions
                │             │
              skills      options / venue integrations
```

Research, option analysis, and paper-trading examples are capabilities of the
harness. A strategy is an optional integration.

## Try it without an API key

Python 3.9+; core/offline commands have no external dependencies.
Session-key-based Derive sync uses an optional signing dependency; browser-wallet login does not.
Session locking currently targets macOS/Linux.

```sh
python3 -m options_harness agent demo
python3 -m options_harness agent tools
python3 -m options_harness agent skills
python3 -m options_harness agent eval
```

The offline demo uses a **scripted model substitute** through the real agent loop:
load a skill → call an options calculation → answer from its result → save the
session and evidence. It does not demonstrate LLM reasoning or use live prices.

## Connect a model

The first provider adapter supports the OpenAI-compatible **Chat Completions**
tool-calling format. Select a model that supports function tools.

```sh
export HARNESS_MODEL='your-tool-capable-model-id'
export HARNESS_API_KEY='your-provider-key'
export HARNESS_BASE_URL='https://your-provider.example/v1'

python3 -m options_harness agent ask \
  "Price a hypothetical ETH call: spot 3000, strike 3200, 30 days, 60% IV, zero rate."
```

`HARNESS_BASE_URL` defaults to `https://api.openai.com/v1`.
`OPENAI_API_KEY` is accepted as a fallback. Local servers can use
`http://localhost:PORT/v1` without a key. Keys are read from the environment and
are not stored in sessions. The configured provider receives task context and
tool results. Native Anthropic, Ollama, Claude Code and Codex CLI adapters are
also available; see [provider setup](docs/providers.md).

## Local workspace and operations

```sh
python3 -m options_harness agent workspace --provider codex-cli --worker
python3 -m options_harness agent doctor --provider codex-cli
python3 -m options_harness agent backup data/agent-backup.sqlite
python3 -m options_harness agent recover
```

The workspace opens a local browser interface for sessions, queued tasks, runs,
evidence, traces, memory and risk alerts. Omit `--provider` to use the offline demo.
See [workspace and operations](docs/workspace.md) for API access, recovery and
the local single-user core acceptance scope.

For combined snapshots, cash postings, trade/order/RFQ links and finite
authenticated refresh, see [account operations](docs/account-operations.md).

### Continue a session

```sh
python3 -m options_harness agent ask \
  "Now compare the same assumptions for a put." --session SESSION_ID

python3 -m options_harness agent sessions
python3 -m options_harness agent show SESSION_ID
```

Sessions, turns, tool evidence, and events are stored in `data/agent.sqlite`.
Use `--db` to choose another database.

## Included capabilities

| Tool | Purpose |
|---|---|
| `load_skill` | Load a workflow on demand |
| `artifact_read` | Inspect full evidence from a previous tool result in the session |
| `memory_search` / `memory_get` / `memory_put` | Retrieve and retain revisioned session notes |
| `task_status` | Inspect background work belonging to the session |
| `protocol_capabilities` / `discover_accounts` | Inspect adapter support and discover wallet account IDs |
| `portfolio_list` / `portfolio_summary` | Read imported account snapshots and grouped exposure |
| `reconciliation_report` | Inspect saved activity evidence, coverage gaps, and snapshot residuals |
| `order_evidence_report` | Inspect saved book, trigger, algo and terminal-order lifecycle evidence |
| `risk_check` / `risk_alerts` | Evaluate operator-owned limits and inspect recorded risk alerts |
| `order_impact` | Inspect hypothetical order quantity scenarios alongside known pending orders |
| `portfolio_stress` | Model holdings changes under explicit price, IV, and time shocks |
| `portfolio_market_inputs` | Capture exact-instrument Derive definitions and timestamped market inputs |
| `market_stress` | Prepare stress from linked fresh market evidence and explicit model conventions |
| `artifact_list` / `artifact_read` | Discover and inspect saved session evidence after restart or context pruning |
| `option_price` | Theoretical European premium and Greeks |
| `expiry_payoff` | Multi-leg expiry scenarios with decimal accounting |
| `list_instruments` | Discover Derive ETH, BTC, or HYPE option contracts |
| `get_ticker` | Read exact instrument quotes, sizes, and venue pricing |
| `market_snapshot` | Sample active near-ATM ETH calls, 7–30 days out |
| `paper_example` | Run an isolated synthetic paper-trading example |

`read` mode is the default. `paper_example` requires `--mode paper`; the runtime
enforces the permission even if a model calls a hidden tool. There are no live
order, wallet-signing, shell, or arbitrary filesystem tools.
Both modes permit local session-memory writes through the separate `memory`
permission; these do not grant external trading authority.

```sh
python3 -m options_harness agent ask \
  "Inspect a few current ETH call quotes and explain missing liquidity."

python3 -m options_harness agent ask \
  "Run the synthetic paper example and explain its accounting." --mode paper
```

## Core interfaces

**Model:** implement `complete(messages, tools) -> assistant_message` and `name`.
The runtime is independent of provider, strategy, and venue.

**Tool:** register a `Tool(name, description, parameters, permission, handler)`.
The registry validates a strict JSON Schema subset before invoking the handler.
Handlers receive validated arguments plus session-scoped context.

**Skill:** add `skills/<name>/SKILL.md` under `options_harness/agent/` with
single-line `name` and `description` frontmatter fields. Descriptions enter the
agent's context; bodies load through `load_skill`. Skills do not grant authority.
Bundled workflows are initial drafts, not model-benchmarked trading expertise.

See [the extension guide](docs/agent-runtime.md) for examples and runtime semantics.

## Durable tasks and memory

Enqueue an offline example and process one due task:

```sh
python3 -m options_harness agent task add "Run the offline pricing example" --demo
python3 -m options_harness agent worker --once
python3 -m options_harness agent task list
python3 -m options_harness agent task show TASK_ID
```

For real-model tasks, omit `--demo` and configure the model as above. The worker
reads credentials from its environment. To run continuously, start
`python3 -m options_harness agent worker` in a terminal or process supervisor.
Enqueueing alone does not start a worker or install an OS background service.

Use `task add ... --interval 300 --max-runs 12` for finite recurring work,
`--run-at '2026-12-20T12:00:00+00:00'` to defer its first run, and
`--session SESSION_ID` to reuse context. Recurrence is fixed-delay after a
successful run; failure or cancellation stops it. `task cancel TASK_ID` requests
cooperative cancellation. `task retry TASK_ID` creates an explicitly linked
one-off retry of a failed, halted, cancelled, or interrupted task.
Interrupted claims are recorded rather than automatically replayed.

```sh
python3 -m options_harness agent memory --session SESSION_ID put preferred.asset ETH --kind preference
python3 -m options_harness agent memory --session SESSION_ID search
python3 -m options_harness agent memory --session SESSION_ID history preferred.asset
```

Memory supports 50 current keys per session, 2,000 characters per note, revisions,
deletion, optional expiration, and source-artifact references. Observation notes
require evidence from the same session. A bounded key catalog remains available
even when older conversation turns leave context; full notes load through tools.
Notes are context, not verified facts or permission overrides.

For task/memory commands, put `--db PATH` before the subcommand:
`agent task --db data/other.sqlite list`.

## Protocols and portfolios

Market tools use a versioned protocol adapter. Derive supports public
instrument/ticker reads and wallet account-ID discovery. An operator-only
authenticated sync is available through a browser wallet or locally configured session key.

The read-only portfolio service accepts operator-imported option-account snapshots:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID import examples/portfolio.json
python3 -m options_harness agent portfolio --session SESSION_ID summary ARTIFACT_ID
```

It groups valuation by currency and Greeks by underlying, preserves unknown
values, and flags stale data or expired positions. The example is hypothetical
and will normally be stale. See [snapshot conventions and limitations](docs/portfolios.md).

For authenticated balances, mixed option/perpetual holdings, and open orders:

```sh
python3 -m options_harness agent connect
```

A local browser window lets you connect an Ethereum wallet, choose its Derive
subaccount, and approve a timestamp login. No private key entry or signing
dependency is needed for this path. Use `--session SESSION_ID` to reuse a session.
Each sync retains a snapshot and differences from the previous one.

See [Derive authentication setup](docs/derive-auth.md) for browser support and
the alternative session-key CLI.

After two syncs of the same account, click **Approve activity & compare** to
fetch bounded trade, funding, transfer, deposit/withdrawal, interest, and option
settlement history. The report distinguishes confirmed quantity changes from
uncertain evidence and partial cash reconciliation.
See [activity reconciliation](docs/reconciliation.md) for usage and limits.

The browser's **Approve order evidence** action fetches book, trigger, algo and
terminal-history records for a saved snapshot pair. It preserves partial fills,
cancel reasons and timing uncertainty. See [order lifecycle evidence](docs/order-lifecycle.md).

## Account risk monitoring

Configure a policy for a saved portfolio snapshot, then evaluate it:

```sh
python3 -m options_harness agent risk --session SESSION_ID configure SNAPSHOT_ID examples/risk-policy.json
python3 -m options_harness agent risk --session SESSION_ID check SNAPSHOT_ID
python3 -m options_harness agent risk --session SESSION_ID watch SNAPSHOT_ID --cycles 12 --interval 60
```

Edit the example thresholds before adopting them. Checks cover freshness,
venue net margin, liquidation, collateral debt, instrument quantities, and
supported Greek limits. The watcher follows newer **saved** snapshots; it does
not refresh live account data. Alerts persist on status transitions.

Unknown venue Greek conventions stay unknown. Monitoring does not authorize
trading. See [policy units and alert behavior](docs/risk-monitoring.md).

To inspect a hypothetical order without submitting it:

```sh
python3 -m options_harness agent risk --session SESSION_ID impact SNAPSHOT_ID examples/hypothetical-orders.json
```

Order-aware policy limits use `max_abs_position_with_orders`. Buy-only and
sell-only fills are checked independently; opposing orders cannot hide risk by
netting to zero. See [scenario assumptions and coverage](docs/order-impact.md).

For price-and-volatility stress:

```sh
python3 -m options_harness agent risk --session SESSION_ID stress SNAPSHOT_ID examples/stress-scenarios.json
```

The example targets the hypothetical imported portfolio. Use explicit contract
and valuation assumptions for other holdings. Results keep currencies separate
and flag missing inputs; they are model changes, not venue NAV or margin.
See [stress testing](docs/stress-testing.md).

Fetch venue-backed definitions and quotes for saved Derive holdings with
`agent risk --session SESSION_ID market-inputs SNAPSHOT_ID`.
See [market-input evidence](docs/market-inputs.md) for timestamp handling and
the remaining stress-model assumptions.

Use `agent risk --session SESSION_ID market-stress MARKET_ARTIFACT_ID examples/market-stress.json`
to run evidence-backed stress after editing the model assumptions. This checks
quote/account timing and preserves both source artifact links.

Find saved reports without remembering their IDs:

```sh
python3 -m options_harness agent evidence --session SESSION_ID list --tool portfolio_stress
python3 -m options_harness agent evidence --session SESSION_ID read ARTIFACT_ID
```

See [evidence discovery and pagination](docs/evidence.md).

When context fills, large tool results are compacted to retrievable artifact
references before older turns are removed. Stored history remains unchanged.
See [evidence-aware context compaction](docs/context-compaction.md).

Optional tokenizer sizing uses the `tokens` extra and
`--max-context-tokens`, `--context-encoding`, and `--response-token-reserve`
on `agent ask` or `agent task add`. Counts include tool schemas and are estimates
of provider context usage.

Model runs record provider token usage. Use `agent ask ... --max-total-tokens 20000`
or `agent task add ... --max-total-tokens 20000` to stop further work once the
reported per-run budget is reached. Missing usage is explicit; a single response
can exceed the budget. See [model usage and budget semantics](docs/model-usage.md).

### Model connections and live evaluations

Choose OpenAI-compatible, native Anthropic, native Ollama, or local Claude
Code/Codex CLI bridges with `--provider`. Local CLI bridges can use their existing
subscription login; desktop applications themselves are not API endpoints.

```sh
python3 -m options_harness agent ask "Inspect saved evidence" --provider codex-cli --session SESSION_ID
python3 -m options_harness agent eval-live --provider codex-cli --db data/live-evals.sqlite
```

The real-model suite covers numeric grounding, evidence retrieval, missing inputs,
failed tools, permissions and recovery after context compaction. See
[provider setup](docs/providers.md) and [live evaluation results](docs/live-evaluations.md).

## Runtime behavior

- Default limits: 8 model requests, 16 requested tool calls, 48,000 context
  characters including tool schemas, two identical calls per turn.
- Old context is removed only at complete-turn boundaries; full history stays
  in storage. No automatic lossy summaries.
- Large tool outputs are saved as artifacts; the model receives a reference
  and preview, then can read bounded slices.
- Step/tool/context limits halt explicitly. They do not claim task completion.
- Complete tool-call/result rounds are persisted together.
- Interrupted tasks are not automatically retried. Audit events retain tool
  starts and results; arbitrary future side-effecting integrations must supply
  their own idempotency and reconciliation.
- The database has one active agent writer at a time.

The synchronous runtime has per-HTTP-request timeouts, but no hard overall
wall-time or dollar budget yet. A market capture can involve several requests.

## Verification

```sh
python3 -m unittest discover -s tests -v
python3 -m options_harness agent eval
```

`agent eval` checks process behavior with scripted models: tool dispatch,
permissions, malformed inputs, repetition limits, and the paper integration.
It is **not** a benchmark of a real model's reasoning or financial performance.
Draft model-backed prompts are in `examples/agent-evals.json`.

## Optional paper executor

The original `demo`, `capture`, `run`, `status`, and `journal` commands remain
available. See [paper-trading documentation](docs/paper-trading.md).

## Current boundary

This is the first functioning harness core. Live trading, portfolio-margin
integration, RFQ, automatic settlement, streaming UI,
and Nautilus integration are not implemented yet.

The component map, current status, and remaining build sequence are in
[the architecture roadmap](docs/architecture.md). Activity reconciliation now
retains history evidence and residuals. Complete cash accounting, order lifecycle
reconciliation, and account-wide execution admission remain follow-on work.
