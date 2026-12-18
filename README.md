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

Python 3.9+, no external dependencies. Session locking currently targets macOS/Linux.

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
tool results. Provider-specific APIs (including Responses and native Anthropic
Messages) need separate adapters.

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
| `option_price` | Theoretical European premium and Greeks |
| `expiry_payoff` | Multi-leg expiry scenarios with decimal accounting |
| `list_instruments` | Discover Derive ETH, BTC, or HYPE option contracts |
| `get_ticker` | Read exact instrument quotes, sizes, and venue pricing |
| `market_snapshot` | Sample active near-ATM ETH calls, 7–30 days out |
| `paper_example` | Run an isolated synthetic paper-trading example |

`read` mode is the default. `paper_example` requires `--mode paper`; the runtime
enforces the permission even if a model calls a hidden tool. There are no live
order, wallet-signing, shell, or arbitrary filesystem tools.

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
integration, RFQ, automatic settlement, durable background tasks, streaming UI,
and Nautilus integration are not implemented yet.
