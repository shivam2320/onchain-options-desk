# Finding saved evidence

Evidence survives conversation pruning and process restarts. The `artifact_list`
agent tool and `agent evidence` CLI discover it without a remembered artifact ID.
All operations are restricted to the selected session.

```sh
python3 -m options_harness agent evidence --session SESSION_ID list
python3 -m options_harness agent evidence --session SESSION_ID list --tool portfolio_stress --limit 10
python3 -m options_harness agent evidence --session SESSION_ID read ARTIFACT_ID
```

Useful exact tool filters include `portfolio_sync`, `account_reconciliation`,
`risk_report`, `order_impact`, `market_inputs`, and `portfolio_stress`. Omitting
the filter lists all artifact types, including tool errors and catalog results.
The filter is literal; it does not accept SQL wildcards.

List results include artifact ID, producing tool, insertion timestamp and content
length. They deliberately exclude report contents. Use `artifact_read` or the
CLI read command to inspect the actual evidence, coverage, timestamps and source
links before relying on it.

## Paging

Lists return up to 20 entries by default, with a maximum of 50. They are ordered
by newest insertion, not by market observation time or successful completion.
When `next_before` is present, pass it as `before` to the agent tool or `--before`
to the CLI, retaining the same filter:

```sh
python3 -m options_harness agent evidence --session SESSION_ID list --tool portfolio_stress --before CURSOR_ID
```

Newly arriving artifacts do not shift subsequent older pages. Refresh the first
page to see new entries. A cursor from another session is rejected.

Reads return a JSON envelope containing a `text` slice and `next_offset`. Continue
with that offset for longer reports. CLI reads default to 4,000 characters and
are capped at 12,000 per call; the agent tool also retains its schema limits.

```sh
python3 -m options_harness agent evidence --session SESSION_ID read ARTIFACT_ID --offset 4000
```

Agent execution may store both a domain report and a tool-result wrapper. Both
are evidence, and neither should be counted as an additional trade or account
event. The catalog makes no claim about freshness, validity or success; those
properties belong to the report contents. Metadata discovery does not load
large report bodies into model context.
