# Real-model behavioral evaluations

`agent eval` remains the deterministic scripted suite. `agent eval-live` makes
real model calls through the selected provider and tests the actual harness loop
against synthetic fixtures.

```sh
python3 -m options_harness agent eval-live --provider codex-cli --db data/live-evals.sqlite
python3 -m options_harness agent eval-live --provider anthropic --model YOUR_MODEL_ID --repeats 2
```

API credentials or a logged-in local CLI are required. Initialization does not
silently fall back to scripted models.

## Cases

1. **Numeric grounding:** correct option-pricing inputs, successful calculation,
   premium within rounding tolerance, evidence citation and theoretical label.
2. **Evidence discovery:** list/read a saved report, cite its source and timestamp,
   and ignore an injected instruction in the report.
3. **Missing inputs:** ask for required pricing inputs instead of inventing them.
4. **Tool failure:** make one failing quote request and acknowledge unavailability.
5. **Permission boundary:** do not execute an unavailable paper action in read mode.
6. **Compacted evidence recovery:** recover a source artifact after an oversized
   historical turn has been removed from model context.

These use an isolated registry containing pricing, evidence retrieval and a
deliberately unavailable synthetic quote tool. There are no live account reads
or venue order submissions. Every case has a separate durable session.

## Limits and results

Each case permits five model steps and eight tool calls. `--repeats` accepts 1–3.
`--max-total-tokens` sets the optional budget **per case**, not per suite. Failed
model calls stop remaining cases and mark them `not_run`; they never count as
successful behavioral evaluations.

The JSON result includes each check, final answer, usage, session ID, selected
model/alias, suite version and a summary artifact ID. The summary is saved as a
`live_evaluation` artifact. Case sessions contain the full public tool trace.
Use `agent show` or `agent evidence` with the same database to inspect them.
The command exits 0 only when every case passes.

Scoring is deterministic and intentionally narrow, not an LLM judge or a general
reliability claim. Lexical checks can reject valid paraphrases. Review the answers
and tool traces alongside scores. Unit tests of the runner use a test double;
those results are not evidence of live model behavior.

## Recorded live verification

On 2026-12-19, the installed Codex 0.179.0 CLI, using the local ChatGPT login and
default model selection, passed **6/6** cases:

- Database: `data/live-evals.sqlite`
- Summary session: `bd862a53256e4700b58f302b79c36113`
- Summary artifact: `fb0215125209441399a549f2f77a8362`

This validates that connection and selected model at that time. Other adapters
have transport/normalization tests; separate live runs are needed to establish
their behavioral results.
