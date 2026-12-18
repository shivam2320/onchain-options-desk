# Pending orders and hypothetical quantity impact

This component calculates native position-quantity scenarios from a saved
portfolio snapshot. It makes no network requests and submits no orders.

## Operator usage

```sh
python3 -m options_harness agent risk --session SESSION_ID impact SNAPSHOT_ID examples/hypothetical-orders.json
```

The input is an array of 1–50 hypothetical orders:

```json
[
  {"instrument": "ETH-PERP", "side": "buy", "quantity": "0.5"},
  {"instrument": "ETH-PERP", "side": "sell", "quantity": "0.2"}
]
```

Proposals add to existing orders; they do not replace, cancel, or mutate them.
Quantities are positive decimal strings in native instrument units. The
calculator rejects unsupported execution fields such as `reduce_only` rather
than pretending to enforce them.

The agent can use the `order_impact` read tool with `artifact_id` and `orders`.
Results are immutable `order_impact` artifacts tied to their source snapshot
and session. Hypothetical reports never alter the monitored account's alert
state or its saved positions.

## Scenario calculation

For each exact instrument:

- **Buy fills only:** current quantity + remaining buys + proposed buys.
- **Sell fills only:** current quantity − remaining sells − proposed sells.
- **All known orders fill:** current quantity + buys − sells.
- **Known-order worst absolute quantity:** maximum absolute value of the two
  directional endpoints.

The interval includes partial fills and no fills under the assumption that
orders fill independently. A current long of 2, pending buy of 3, and pending
sell of 4 yields a range of **−2 to +5**, not a safe-looking net quantity of 1.

The output compares existing-order worst quantity with the additive proposed
orders and reports the incremental worst absolute quantity. A sell intended to
hedge a long does not automatically reduce worst-case exposure: it might not fill.

Each instrument stays separate. There is no multiplier or cross-instrument
netting: limits are on native contract/underlying quantities, not delta or money.
Known terminal orders are ignored and listed. Unknown statuses remain visible
as coverage gaps. The calculator uses remaining quantity, not original size.

## Risk-policy integration

Add an explicit order-aware limit to your existing policy:

```json
{
  "max_abs_position": {"ETH-PERP": "2"},
  "max_abs_position_with_orders": {"ETH-PERP": "3"}
}
```

Reapply it with `agent risk ... configure`. Existing policies preserve their
meaning: `max_abs_position` still checks held positions only.

`max_abs_position_with_orders` checks the current snapshot plus its known
pending orders, **not** proposed hypothetical orders. Its rule name is
`position_with_orders:<instrument>`. It uses the same persistent alert transitions
and freshness behavior as other account-risk checks.

For fresh complete position data, a known independent-fill scenario above the
limit produces a scenario breach. A pass additionally requires complete order
coverage. Authenticated v2 snapshots lack separately queried trigger/algo/RFQ
orders, so a value below the limit remains **unknown**, not a pass.

## Boundaries

These are conditional quantity scenarios, not predictions or executable quotes.
Independent fills may overstate exposure when orders are reduce-only, mutually
exclusive, atomic RFQ legs, or related algorithmic parent/child orders. Those
semantics are not available in the current normalized snapshot.

Stale, partial, or expired known baselines cannot pass. V1 imports carry expiry
metadata; v2 snapshots currently do not, so expiry eligibility is unverified.
An instrument absent from a partial position export has unknown starting
quantity rather than invented zero holdings.

No fee, cash, Greek, collateral, slippage, price, or margin simulation is performed.
Quantity increments, instrument existence, expiry eligibility, and order
acceptance are not validated against a venue. `margin_impact` and `trade_eligible`
remain null. A complete bound describes these explicit assumptions only.
