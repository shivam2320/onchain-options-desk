# Local workspace and operations

## Start

```sh
python3 -m options_harness agent workspace --provider codex-cli --worker
```

Use the printed link to open the workspace. `--db` selects the database,
`--port` selects a loopback port (default: automatically assigned), and
`--no-open` suppresses automatic browser opening. Omit `--provider` for demo
tasks only. Without `--worker`, use the existing `agent worker` command against
the same database. Provider login and entitlement are configured separately.

Create/select a session, queue a prompt, and use Refresh to update its records.
Tasks supports inspection, cancellation and explicit retry. Runs and Evidence
offer bounded content slices; Trace, Memory and Risk alerts expose saved state.
Portfolio reports are available through Evidence. The status overview refreshes
every five seconds while the page is visible.

The server binds only to `127.0.0.1`. Its startup link contains an ephemeral
access token in the fragment. The UI keeps it in memory and removes it from the
address bar; reopening/reloading requires the original link. API calls require
the bearer token, the expected Host, and a same-origin Origin for POST. No CORS
access is enabled. Anyone possessing the link can operate this local workspace.

## Operator API (v1)

All responses are JSON. Send `Authorization: Bearer TOKEN`; POST additionally
requires `Content-Type: application/json` and `Origin: http://127.0.0.1:PORT`.

| Endpoint | Purpose |
|---|---|
| GET `/api/status` | Overview, worker status and configured provider |
| GET/POST `/api/sessions` | List sessions / create with `{"title":"Research"}` |
| GET `/api/tasks?session=ID` | Task metadata |
| GET `/api/task?session=ID&id=TASK` | Task, recent runs and events |
| POST `/api/tasks` | Queue `session`, `prompt`, `demo` (boolean), `mode` (`read` or `paper`); optional `max_runs`, `interval_seconds` |
| POST `/api/tasks/cancel`, `/api/tasks/retry` | `session` and `task_id` |
| GET `/api/turns?session=ID` | Run metadata |
| GET `/api/turn?session=ID&id=TURN` | Messages in 12,000-character slices; optional `offset` |
| GET `/api/artifacts?session=ID` | Evidence catalog; optional exact `tool` filter |
| GET `/api/artifact?session=ID&id=ARTIFACT` | Evidence slice; optional `offset` |
| GET `/api/events?session=ID` | Selected trace fields |
| GET `/api/memory?session=ID` | Active memory; optional `query` |
| GET `/api/alerts?session=ID` | Recorded risk transitions |

Metadata lists default to 20 records, with `limit` up to 50. Pass `next_before`
back as `before`; for artifacts pass it as `cursor`. Memory is a bounded search.
Content slices return `next_offset`. POST bodies are capped at 32,000 bytes and
responses at 2 MB. The provider is fixed at server startup. Queued runs use the
existing default runtime limits, permissions and durable worker.

## Diagnostics, backups and recovery

```sh
python3 -m options_harness agent doctor --db data/agent.sqlite --provider codex-cli
python3 -m options_harness agent backup --db data/agent.sqlite data/backup.sqlite
python3 -m options_harness agent recover --db data/agent.sqlite
```

Doctor checks SQLite integrity/references, writer availability, optional tokenizer,
provider configuration and abandoned work. It does not make a model request.
Usage counts cover the latest 100 finished runs and explicitly count incomplete
reports; they are not billing totals. A busy writer is normal during a run.

Backups use SQLite's consistent backup API, verify the destination and refuse
to overwrite an existing path. Files are created with owner-only permissions.
Restore by stopping users of the database and opening the backup with `--db`.
Backups contain private conversations and account evidence.

Recovery acquires the writer lock, marks abandoned tasks/turns interrupted and
retains completed evidence. It never redispatches actions. Explicit retry creates
a linked new task. Ctrl-C stops the workspace worker cooperatively at a model/tool
boundary; a synchronous request may finish before shutdown.

## Core acceptance scope

The local single-user core includes model/tool execution, permissions, budgets,
persistence, evidence retrieval, revisioned memory, durable finite tasks,
compaction/token sizing, provider adapters, evaluations, the workspace/API and
operational recovery/backup tools.

Acceptance includes process-crash recovery with preserved evidence, cross-process
writer exclusion, HTTP tool round trips for OpenAI-compatible/Anthropic/Ollama
adapters, workspace authorization/session boundaries and queued task lifecycle
tests. Codex has passed the six-scenario live evaluation suite. Claude Code live
validation requires an eligible subscription; its adapter has fixture coverage.

Acceptance on 2026-12-22: 207 Python tests, five scripted evaluations, wallet UI
checks and workspace JavaScript syntax checks passed. A browser-created task using
Codex completed through the workspace worker with two saved artifacts; the
acceptance database is `data/workspace-acceptance.sqlite` (local, ignored).

This scope is a local operator harness. Multi-user hosting, external alert delivery,
provider-exact sizing and semantic summaries are extensions. Complete venue cash
accounting, execution admission, signing coordination and live trading belong to
the remaining protocol/execution roadmap.
