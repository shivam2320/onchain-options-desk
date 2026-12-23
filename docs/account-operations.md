# Account operations

## Refresh account evidence

Browser wallet (no private-key entry):

```sh
python3 -m options_harness agent connect --session SESSION_ID
```

Connect the wallet, select its account and click **Approve full account refresh**.
The first refresh establishes a baseline. Later refreshes save a new snapshot,
activity history, book/trigger/algo/terminal orders, open and historical RFQs and
quotes, then a linked `account_operations` report. Read reports with
`artifact_list` / `artifact_read` or the workspace Evidence view.

Set 1–100 refresh cycles and an interval of 60–86400 seconds to schedule further
refreshes while the browser is open. Each cycle requires fresh wallet approval.
Stop cancels future cycles; an already approved operation may finish. Wallet or
account changes, declined approvals and authentication/network failures stop the
schedule. It is fixed-delay, with no catch-up after downtime.

For unattended finite refresh with an already configured local session key:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID refresh \
  --account ACCOUNT_ID --cycles 10 --interval 60
```

The CLI uses `DERIVE_WALLET` / `DERIVE_SESSION_KEY`; credentials never enter
artifacts. The browser path does not register a key. Both schedulers run only
while their process/page remains open; they are not durable background jobs.

A full-refresh proof is limited to one account, 23 authenticated read attempts,
and 60 seconds: one snapshot, up to nine history requests, five order requests
and eight RFQ/quote requests. Slow/rejected reads produce coverage gaps. Public
instrument and operation-status reads follow without consuming the wallet proof.
No write endpoint is permitted.

## Compose reports from saved evidence

```sh
python3 -m options_harness agent portfolio --session SESSION_ID packages SNAPSHOT_ID
python3 -m options_harness agent portfolio --session SESSION_ID analyze \
  ACTIVITY_REPORT_ID ORDER_REPORT_ID PACKAGE_REPORT_ID
python3 -m options_harness agent portfolio --session SESSION_ID operations-report REPORT_ID
```

`packages` uses local session-key authentication. `analyze` requires all reports
to identify the same snapshot pair in the same session. It fetches up to 100 exact
public instrument definitions and 50 deduplicated operation statuses.
Contributing reports and original snapshots remain immutable.

## Cash accounting

Each event has decimal postings, an evidence identity, status and issues.
Per-asset reconciliation shows observed change, confirmed postings, candidate
postings and both residuals.

- Options: signed quantity × trade price gives premium cash; fee is separate.
- Perpetuals: notional and trade `realized_pnl` are not cash postings. Funding
  history supplies signed funding and P&L settlement cashflows.
- Spot: base-asset quantity and quote-asset consideration are separate postings.
- Fees: `trade_fee` includes `extra_fee`; expected rebates are not received cash.
  Quote fee totals are not added to leg-trade fees.
- Deposits: gross credit less fee. Withdrawals: recipient amount plus fee equals
  the gross debit. Transfers: sender amount is gross, receiver amount is net.
- Interest: explicit asset required; null-asset events are unallocated.
- Option settlement: `settlement_value` is candidate cash, not
  `option_settlement_pnl`. Expiry is not an execution timestamp.
- Position transfers: cash semantics remain uncertain.

Derivative postings require a USDC-quoted instrument definition. If the snapshot
includes a risk-universe ID, its instrument definition must match. Coverage,
batch state and snapshot request boundaries determine whether an event is
confirmed for the interval. Numerical agreement does not establish complete
cash accounting or independent onchain finality.

## Order/RFQ dependencies

Trades link directly to order, quote, RFQ, block-trade and operation IDs when
provided. Fill comparisons use prior cumulative filled quantity, or zero only
for an order created inside the interval. Terminal state, quantity agreement
and settled quantity are separate fields. Older snapshots without filled
quantities retain unresolved baselines.

Open RFQ/quote queries have no creation-time filter, so older open packages are
not omitted. History is separately bounded. Quote `fill_pct` is the fraction of
the RFQ offered, not cumulative execution percentage. Edges preserve quote legs
and replacement relationships. Packages and algo parents are not summed as
independent fills.

Latest `public/get_transaction` statuses supplement evidence without rewriting
historical timing. Serialized operation data, signatures and error logs are
discarded.

## Convention sources and completion blockers

Reviewed on 2026-12-22:

- [OpenAPI](https://docs.derive.xyz/openapi.json): response fields and identities.
- [Settlement](https://docs.derive.xyz/settlement): cash assets, expiry and perps.
- [Funding history](https://docs.derive.xyz/reference/post_private-get-funding-history):
  signed funding and P&L cashflows.
- [Trade history](https://docs.derive.xyz/reference/private-get_trade_history):
  total trade-fee semantics.
- [Margin](https://docs.derive.xyz/api-reference/subaccounts/privateget_margin):
  net MtM less requirement, not free cash.
- [Open orders](https://docs.derive.xyz/api-reference/orderbook/privateget_open_orders):
  algo IOC slices never rest on the book.

The report checks component arithmetic and retains venue-native values.
These broader completion requirements remain unresolved:

1. Greek units: v3's Position schema does not specify quantity scaling,
   vega bump or theta time unit. Normalized Greek totals remain unavailable.
2. Algo child identity: Order exposes cumulative fills but no child-parent ID.
   Guessed matches by time/size are not admitted.
3. Option settlement timing: expiry is supplied, but execution time and batch
   linkage are not. Zero candidate residual is not proof.
4. Complete cash coverage: liquidation, loss socialization, vault and other
   unlisted changes remain residuals. Page caps and endpoint gaps are explicit.
5. Activity-bearing validation: cash/lifecycle reconciliation requires real
   trades, funding or settlement evidence. The full-refresh empty-account path
   has passed live validation.

Fixtures cover cash signs, fee/P&L duplication, partial fills then cancellation,
unsettled fills, identity conflicts, dependencies, request budgets, session
isolation and browser refresh cancellation.

## Validation record

On 2026-12-22, 227 Python tests, the wallet UI flow checks, and five scripted
harness evaluations passed. A public `ETH-PERP` definition read confirmed the
current `USDC` quote currency and risk-universe metadata shape.

The user approved full refresh for account `126706`. Saved operations report
`290d0e950bcf44aa9d7213b86ac76d3b` in local `data/agent.sqlite` compares snapshots
`815826c69fb54912ab40e06e8e5b60f2` and `dadee36725dc47f38f0f57ac4788e60e`
in session `e002bd024ef949029eb38d813ee92356`. USDC was 10 before and after,
with zero residual. All fetched lists were empty. Every source completed except
option-settlement history, whose lack of pagination/completeness guarantees
is explicitly retained. This validates auth, transport and empty-list parsing,
not live trade calculations or algorithm/RFQ lifecycle transitions.

The current vault-history schema is wallet-scoped and identifies the vault
subaccount, not the shareholder's debited/credited account. Liquidation-history
filtering covers the auctioned account, not all accounts that bid into auctions.
Neither is silently treated as a complete account cash ledger. Complete source
coverage needs authoritative account-level cash evidence.

The user confirmed no activity-bearing account or history export is currently
available. Live validation beyond the empty-account path is blocked.

To close the remaining venue questions, obtain:

- The v3 Position Greek unit definitions, including whether signed position
  quantity is already applied, the vega volatility increment, and theta time unit.
- An authoritative relation between algo parent IDs, slice IDs and trade IDs.
- Option settlement execution timestamps/operation IDs and history completeness
  guarantees, rather than expiry dates alone.
- Account-scoped cash history covering liquidation (including bids), socialized
  losses and vault flows, with stable event IDs, currency, amount, fee, actual
  event time and settlement status.
