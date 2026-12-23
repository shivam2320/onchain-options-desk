# Evidence-aware context compaction

When a model request exceeds a configured character or token context budget, the
runtime now tries to reduce evidence payloads before removing conversation turns.
This is deterministic reference compaction, not a generated narrative summary.

## Order of operations

1. Try the original request, including tool schemas and the memory catalog.
2. Replace tool-result messages longer than 800 characters with a small reference
   when they contain a valid saved artifact ID and execution `ok` flag.
3. If necessary, remove oldest historical turns as complete units.
4. Retain up to 16 recent evidence references from omitted turns in the context
   header. If even the active conversation cannot fit, reduce this index.
5. Halt if the active prompt, tool-call structure and remaining content still
   exceed the budget.

Assistant tool calls and corresponding tool responses remain together. The
current turn's prompt and assistant messages are not silently discarded.
Large tool results in the current turn can also be replaced with references.

The model can use `artifact_read` to retrieve details and `artifact_list` to find
evidence beyond the retained index. Short read slices can be useful when context
is tight. Ordinary tool-call and repetition limits continue to apply.

## Persistence and meaning

Compaction changes only the outgoing model request. Complete stored turns and
immutable artifacts remain unchanged. Run traces include `context_compacted`
events with counts of compacted tool results, omitted turns and retained links.

Reference entries contain only artifact IDs and execution success flags.
Report prose, external instructions and model-generated summaries are not
promoted into the context header. An `ok` flag is not proof that a report is
fresh, complete or financially correct; the model must retrieve its contents.
Failures retain their false success flag.

This does not preserve every finding from omitted conversational prose.
Durable memory remains the place for explicit decisions, preferences and
evidence-backed observations. Semantic conversation summaries remain future work.

## Optional tokenizer-based sizing

Install the optional dependency in your project environment:

```sh
python3 -m pip install -e '.[tokens]'
python3 -m options_harness agent ask "Inspect saved evidence" \
  --session SESSION_ID --max-context-tokens 16000 \
  --context-encoding o200k_base --response-token-reserve 2048
```

The same flags are accepted by `agent task add` and persist in task definitions.
The worker environment must have the optional dependency installed.
Supported explicit encodings are `cl100k_base` (default) and `o200k_base`.
Choose the encoding appropriate to your model; the harness does not guess from
the model name. Providers using other tokenizers should retain character sizing
until a suitable tokenizer adapter exists.

Sizing tokenizes serialized messages and tool schemas, then adds a fixed
256-token buffer and eight tokens per message for framing. It triggers the
same compaction/pruning process when estimated input tokens plus the response
reserve exceed the selected token context limit. The existing character limit
also remains in force.

These are **estimates**, not exact provider chat-template counts. The reserve
does not set a provider output limit or guarantee that a response fits. It is
independent of `max_total_tokens`, which tracks actual reported per-run usage.
`model_requested` events record the selected encoding, estimated input tokens,
reserve and limits. Without a token context limit, no tokenizer is loaded.
Missing dependencies fail explicitly instead of silently switching to character
estimates. Initial encoding loading may download tokenizer data; pre-cache it
when preparing an offline worker.
