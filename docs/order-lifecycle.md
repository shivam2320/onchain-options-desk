# Order lifecycle evidence

The order-evidence layer links two consecutive authenticated snapshots to
Derive's book, conditional-order, algo-order and terminal-history reads.
It records venue states and accumulated fill amounts without treating them as
settled trades or cashflows.

## Browser workflow

```sh
python3 -m options_harness agent connect --session SESSION_ID
```

Sync the same account twice in this session, then select **Approve order evidence**.
The separate wallet login is bound to the selected account and snapshot pair.
It permits at most five allowlisted reads within 60 seconds.

The returned artifact ID can be inspected with:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID order-report REPORT_ID
```

The agent can use `order_evidence_report` or discover `order_evidence` artifacts
with `artifact_list`. Model tools only read saved reports; capturing authenticated
data remains an operator action.

For locally configured session-key credentials:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID orders SNAPSHOT_ID
```

The selected snapshot must have a same-session, same-wallet/account predecessor
within 31 days. No new account snapshot is created by the order-evidence read.

## Sources

| Source | Endpoint | Bound |
|---|---|---|
| Resting book orders | `private/get_open_orders` | One response, local 1,000-row cap |
| Pending trigger orders | `private/get_trigger_orders` | One response, local 1,000-row cap |
| Active algorithmic orders | `private/get_algo_orders` | One flat-array response, local 1,000-row cap |
| Terminal orders | `private/get_order_history` | Two pages of 100, bounded snapshot interval |

Each source records request/response times, completeness and sanitized errors.
Account identities are validated on wrapper and order records. Malformed pages,
duplicates, changed pagination and row/page limits prevent complete coverage.
Partial evidence is retained and labeled, rather than replaced by an empty
successful result. Signature, signer, nonce, labels and raw rejection text are
excluded from stored normalized records.

## Interpretation

For each order removed between the saved snapshots, the report checks for a
matching terminal-history record:

- `terminal_state_reported_within_interval`: matching identity and terminal
  state, complete history read, update time strictly between the first snapshot's
  response and the second snapshot's request.
- `terminal_state_time_ambiguous`: terminal evidence exists but its update time
  cannot be placed strictly between those request windows.
- `terminal_evidence_incomplete`: the history source has a coverage gap.
- `identity_conflict` / `cross_source_state_conflict`: matching IDs have
  conflicting identity or current/terminal observations.
- `removed_reason_unverified`: no supporting terminal record was returned.

The terminal state, cancel reason and accumulated filled amount are kept
separately. An order filled for 0.5 units and then cancelled does not become a
fully filled order. An expired order can also have prior fills.

Trigger prices/types, replacement references, quote references and algo
slice metadata remain available in the full report. Related references are not
automatically followed. Rejected-order coverage is not guaranteed by the
terminal-history endpoint, which documents filled, cancelled and expired states.

## Remaining boundaries

Current lists are fetched **after** the saved snapshots, sequentially. They are
not a reconstruction of the order set at either historical observation time.
Orders can move between lists during capture. Cross-source overlaps are shown;
do not sum them as independent exposure.

RFQ lifecycle, parent/child execution dependencies, and trade-to-order
settlement matching remain incomplete. `complete_order_exposure` remains false,
and this report does not silently upgrade risk checks to a complete exposure
bound. Full cash accounting remains a separate task.

Endpoint contracts were checked against the Derive OpenAPI schema. Fixtures
cover partial fills, boundary timestamps, conditional/algo records, conflicting
observations, failed pages, proof scope and session isolation. Live verification
requires a new user-approved order-evidence read.
