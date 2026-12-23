# Account activity reconciliation

This layer compares two consecutive authenticated snapshots of the same account
with Derive history. It retains source evidence, coverage gaps, and unexplained
quantity changes. It is not a complete accounting ledger or an execution gate.

## Browser workflow

```sh
python3 -m options_harness agent connect --session SESSION_ID
```

1. Connect the owner wallet and sync the account.
2. After a later sync, **Approve activity & compare** becomes available when the
   snapshot has a predecessor in this session.
3. Approve a separate timestamp login. The harness reads history for the snapshot
   interval and returns a report artifact ID.
4. Inspect it with:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID report REPORT_ARTIFACT_ID
```

The agent can read the report through `reconciliation_report` or `artifact_read`.
The report includes both source snapshot IDs, events, coverage, position
residuals, partial cash differences, and removed-order evidence.

For locally configured session-key authentication:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID reconcile SNAPSHOT_ARTIFACT_ID
```

The two snapshots must be at most 31 days apart. Keep comparisons close together
to reduce the chance of hitting history limits.

## Sources and bounds

| Source | Endpoint | Bound |
|---|---|---|
| Trades and position transfers reported as trades | `private/get_trade_history` | Two pages of 100 |
| Funding and perpetual settlement P&L | `private/get_funding_history` | Two pages of 100 |
| Collateral transfers | `private/get_erc20_transfer_history` | One response; 1,000-row cap |
| Deposits | `private/get_deposit_history` | One response; 1,000-row cap |
| Withdrawals | `private/get_withdrawal_history` | One response; 1,000-row cap |
| Interest | `private/get_interest_history` | One response; 1,000-row cap |
| Option settlements | `private/get_option_settlement_history` | One unpaged response; coverage unverified |

Trade queries use `from_timestamp`/`to_timestamp`; other bounded queries use
`start_timestamp`/`end_timestamp`, all in milliseconds. Option settlements do
not accept a time filter, so entries are filtered locally using expiry seconds.
This endpoint's expiry is **not** treated as the settlement execution timestamp.

One browser activity proof authorizes this local operation only: at most nine
allowlisted history reads, all within 60 seconds of its signed timestamp. It is
not saved, refreshed, or used to sign actions. A new click requires a new proof.
The snapshot-only login still permits just one account read.

## Conservative comparison

- Signed trade quantities can explain position changes. Source coverage must
  pass checks, the batch must be `Settled`, and its timestamp must be strictly
  between the first snapshot's response time and the second's request time.
- Events inside either snapshot request window remain uncertain.
- Pending/error batch states remain visible but do not enter confirmed deltas.
- Option settlement quantities are candidate evidence; their exact execution
  time and completeness are unknown.
- Deposits add amount minus fee. Withdrawals and outgoing transfers subtract
  gross amount; incoming transfers already report net credited amount. Interest
  is allocated only when the asset is known.
- Cash comparisons remain partial: trade premiums/fees, funding/PnL and option
  settlement values are displayed as evidence but not assigned to an invented
  settlement currency.
- A removed order shows related trade IDs but remains `removed_reason_unverified`.
  Cancellation, expiry, replacement and fill reasons need order lifecycle history.

The separate [order-evidence capture](order-lifecycle.md) now adds book,
trigger/algo and terminal-history observations for a snapshot pair. It does not
retroactively change activity reports or claim onchain settlement.

Reports never advertise full reconciliation. `numerically_consistent` only means
the confirmed quantity change equals the observed one under these rules.

## Persistence and gaps

The immutable report is scoped to its session and links the original snapshots.
Failed endpoints, expired login proofs, malformed rows, conflicting/overlapping
pages, response count changes, and row/page caps are recorded per source.
Partial evidence is saved explicitly; a failed source is not an empty successful
history. Events from incomplete sources are excluded from confirmed deltas.

Trade/operation IDs are deduplicated within a capture. Funding and settlement
identities are composed from venue fields. Interest lacks a stable event ID;
same-timestamp/asset collisions are treated as ambiguous. Reports are separate
observations, not a global deduplicated event ledger. Re-running can reveal
updated settlement states; do not sum events across reports.

Contracts checked against [Derive's OpenAPI schema](https://docs.derive.xyz/openapi.json).
The reconciliation implementation is tested with synthetic history fixtures;
live history retrieval still requires the user's activity approval.
