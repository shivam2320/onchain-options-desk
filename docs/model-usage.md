# Model usage and run budgets

The harness records provider-reported prompt, completion and total token counts
for each model response. Aggregate counts appear in run results and the saved
`run_finished` event; individual reports appear in `model_usage` events.

```sh
python3 -m options_harness agent ask "Inspect saved account evidence" --session SESSION_ID --max-total-tokens 20000 --json
python3 -m options_harness agent task add "Inspect saved account evidence" --session SESSION_ID --max-total-tokens 20000
```

The budget is optional. Existing runs without a budget continue to work with
providers and scripted models that do not return usage. Queued tasks retain the
budget in their definition. Each recurring run and each foreground invocation
gets its own budget; this is not a session-wide or monetary spending limit.

## Enforcement

After each response, the runtime adds valid provider usage to the run totals.
When the total reaches or exceeds the budget:

- A final answer is retained and the run can complete.
- Pending tools are not dispatched, and the run halts.
- No further model request is made.

An active budget also halts work if usage is missing or malformed, before tools
from that response run. It does not silently treat unavailable usage as zero.
The current model request has already happened and may already incur charges.

This is a **response-boundary budget**, not a hard API billing cap. One response
can exceed the configured total. The harness does not predict tokenization or
alter provider output-token limits. Existing character, step and tool-call
limits remain independent.

## Reading totals

`usage` contains:

- `prompt_tokens`, `completion_tokens`, `total_tokens`: sums of known counts.
- `model_requests`: number of attempted requests.
- `requests_with_usage`: responses with valid usage.
- `complete`: whether all attempted requests have reported usage.
- `max_total_tokens` and `budget_reached`.

When `complete` is false, counts are partial known totals, not actual total use.
Transport failures and incomplete provider responses may incur usage that the
harness cannot account for. No dollar cost is inferred.

The Chat Completions adapter accepts nonnegative integer aggregate counts whose
prompt and completion counts sum to the reported total. Extra provider fields
are discarded. Cached/reasoning token subcategories are not added separately:
they may already be included in aggregate counters. Provider private reasoning
text is never retained. Usage metadata is kept in traces rather than inserted
into assistant messages sent back to the model.

Scripted models do not simulate paid-token usage by default. Configuring a token
budget for a demo task therefore halts it when usage is unavailable.
