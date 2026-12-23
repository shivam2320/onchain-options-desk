# Model providers and local subscription connections

All providers return the same assistant/tool-call format to the harness.
Permissions, evidence storage, context management and run limits remain in the
harness. Select with `--provider` or `HARNESS_PROVIDER`.

| Provider | Connection | Authentication |
|---|---|---|
| `openai-compatible` | Chat Completions API | `HARNESS_API_KEY` or `OPENAI_API_KEY` |
| `anthropic` | Native Messages API | `HARNESS_API_KEY` or `ANTHROPIC_API_KEY` |
| `ollama` | Native `/api/chat`, localhost:11434 by default | Usually none; optional `OLLAMA_API_KEY` |
| `claude-code` | Local Claude Code structured-output bridge | Claude Code's existing login |
| `codex-cli` | Local Codex structured-output bridge | Codex's existing ChatGPT login |

API transports accept HTTPS endpoints and HTTP only on loopback. Redirects are
refused and responses are bounded. Credentials and provider-private reasoning
fields are not written into harness reports or tool context.

## API providers

```sh
python3 -m options_harness agent ask "Inspect saved evidence" \
  --provider anthropic --model YOUR_MODEL_ID --session SESSION_ID

python3 -m options_harness agent ask "Inspect saved evidence" \
  --provider ollama --model YOUR_LOCAL_MODEL --session SESSION_ID
```

`HARNESS_MODEL`, `HARNESS_BASE_URL` and `HARNESS_API_KEY` remain available for
API configuration. Native Anthropic defaults to `https://api.anthropic.com/v1`;
Ollama defaults to `http://localhost:11434`. Choose a model with tool support.

Anthropic tool-use blocks and grouped tool results are translated in both
directions. Cached input tokens are included in its normalized input usage.
Ollama's argument objects and tool-name results are translated into harness
call IDs. Its prompt/evaluation token counters become standard usage counters.
Both transports reject incomplete responses. Output limits default to 4,096
tokens; this is separate from the harness's response reserve.

## Existing ChatGPT or Claude subscriptions

The desktop apps themselves are not model endpoints. Use their supported coding
CLIs and their browser login flows instead; the harness does not extract desktop
cookies, copy authentication tokens, or turn a subscription into an API key.

On this machine, working project-local clients were installed at:

```sh
data/bin/codex login
data/bin/claude auth login --claudeai
```

Login status:

```sh
data/bin/codex login status
data/bin/claude auth status
```

These binaries are under ignored `data/`; they are not shipped in the repository.
On another machine install the official CLIs first. The adapters resolve the
executable from `HARNESS_CODEX_COMMAND`/`HARNESS_CLAUDE_COMMAND`, then project-local
`data/bin`, then PATH. Overrides are executable paths, not shell command strings.
Run from this repository for the project-local fallback, or set an absolute
override when running elsewhere.

```sh
python3 -m options_harness agent ask "Inspect saved evidence" \
  --provider codex-cli --session SESSION_ID

python3 -m options_harness agent ask "Inspect saved evidence" \
  --provider claude-code --session SESSION_ID
```

Omit `--model` to use the CLI default. An explicit model/alias can also be passed.
With `default`, evaluation reports identify the configured alias, not a pinned
model release. Subscription access, supported models and limits depend on your
account. Calls consume that account's allowance.

### How the bridges work

Each model request sends the harness conversation and available tool schemas
to an isolated, nonpersistent CLI run. The CLI produces a validated JSON
assistant turn containing proposed tool calls. Only the harness dispatches those
proposals, after its usual schema and permission checks.

- Claude Code: safe mode, disabled native tools, empty MCP configuration, disabled
  hooks/commands, no project settings and no session persistence. It uses normal
  login mode rather than `--bare`, which does not use subscription login.
- Codex: ephemeral read-only sandbox, ignored user configuration/rules, no
  subagents, disabled shell/browser/plugin/app features, no web search, empty MCP
  configuration. Native command/file/MCP/web action events invalidate the result.
- Both: isolated working directory, no shell interpolation, 180-second timeout,
  bounded accepted output, sanitized errors and selected usage counters only.

CLI bridges depend on vendor flag/output compatibility. The installed versions
used here are Claude Code 2.1.353 and Codex 0.179.0. They are structured-output
bridges, not direct API tool calling, so they add latency and wrapper tokens.
One harness model request can include multiple internal CLI requests. Usage
includes reported CLI aggregates; the context estimate does not fully account
for vendor-internal framing.

## Background tasks

`agent task add` accepts the same provider selection. Task definitions store
provider/model/base URL and limits, never credentials. Workers use their current
environment or local CLI login. A worker with no required login fails explicitly.

## Evaluation

```sh
python3 -m options_harness agent eval-live --provider codex-cli --db data/live-evals.sqlite
python3 -m options_harness agent eval-live --provider claude-code --db data/live-evals.sqlite
```

See [real-model evaluations](live-evaluations.md) for scoring, limits and saved traces.
