# Protocol interfaces and portfolio snapshots

`options_harness/protocols.py` defines interface version 1 and a registry of
connected adapters. `DeriveProtocol` implements instrument discovery, normalized
tickers, and public wallet-to-subaccount discovery. Existing market tools use
this adapter; `market_snapshot` remains the specialized ETH-call sampler.

`protocol_capabilities` reports implemented support, including explicit
unsupported capabilities. `portfolio(account)` requires an injected authenticated
client; the default model-facing adapter remains public-only. The operator
`portfolio sync` command configures that client. See [authenticated sync](derive-auth.md).
the public `/public/get_subaccounts` endpoint returns account IDs, while detailed
holdings use authenticated `/private/get_subaccount`.

The API contract was checked against https://docs.derive.xyz/openapi.json.

## Import an account snapshot

Use an existing session ID from `agent sessions` (or create one with `agent demo`):

```sh
python3 -m options_harness agent portfolio --session SESSION_ID import examples/portfolio.json
python3 -m options_harness agent portfolio --session SESSION_ID list
python3 -m options_harness agent portfolio --session SESSION_ID summary ARTIFACT_ID
```

The file in `examples/portfolio.json` is hypothetical and timestamped. It will
normally be flagged stale when inspected; its prices are never silently refreshed.
Replace the file with your normalized account data for actual analysis.

Imports are immutable session-scoped artifacts labeled `operator-import`. A
protocol name in an imported file does not certify venue provenance. Only the
operator CLI imports snapshots; model tools list and summarize them.
Use `artifact_read` to inspect the full underlying evidence.

## Snapshot v1 contract

- Required header: `schema_version: 1`, `protocol`, `account`, timezone-aware
  `observed_at`, and boolean `complete`.
- `complete` declares that all account balances, option positions, and open orders
  are represented. Set false for a partial export.
- `balances`: unique `currency` and signed decimal `total`. Cash/collateral totals
  must **exclude option mark value**; importing venue NAV as cash double counts it.
- `positions`: unique `instrument`, `underlying`, settlement `currency`, `kind`
  (`C` or `P`), `strike`, timezone-aware `expiry`, signed `quantity`, and positive
  `multiplier`. Positive quantities are long, negative quantities short.
- Optional position pricing: nonnegative `mark`, `delta`, `gamma`, `vega`, `theta`.
  Any pricing field requires timezone-aware `priced_at` no later than the account
  snapshot. Omit unknown values rather than supplying zero.
- Greeks are per underlying unit: delta per spot unit move, gamma per squared
  spot unit move, vega per one IV percentage point, theta per calendar day.
  Normalize venue conventions before importing.
- `open_orders`: unique `id`, `instrument`, `side` (`buy`/`sell`), positive
  `remaining` quantity, and positive `limit_price`.

All three arrays are required, even when empty. Numeric inputs use finite decimal
values. V1 is **option-only**: authenticated mixed accounts use v2; do not
discard those positions and label the remaining export complete.

## Summary semantics

Valuation and exposures use signed quantity × multiplier. Cash and option mark
value remain grouped by currency; Greeks remain grouped by underlying and currency.
The service never adds ETH delta to BTC delta or converts USDC into USD.

Pricing and account snapshots must be no older than five minutes and cannot be
future-dated. Missing/stale marks leave the corresponding equity estimate null,
with unvalued instruments listed. Missing/stale Greeks leave the affected totals
null; known subtotals remain visible. Partial account snapshots never produce
complete totals. Expired positions are flagged for settlement reconciliation
rather than removed or priced at invented intrinsic value.

This is a read-only valuation service. Equity is a mark estimate, not an executable
liquidation quote. Open orders are shown separately; their exposure and margin
reservations are not included. Available margin stays unknown. Cost basis, P&L,
collateral haircuts and settlement reconciliation are future work.
