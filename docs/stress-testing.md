# Portfolio price, volatility and time stress

The stress tool calculates hypothetical **model-to-model value changes** for
saved holdings. It does not estimate venue margin, reconstruct entry-cost P&L,
or authorize trades.

## Run

```sh
python3 -m options_harness agent risk --session SESSION_ID stress SNAPSHOT_ID examples/stress-scenarios.json
```

The example is designed for the hypothetical v1 account in `examples/portfolio.json`.
Use actual snapshot instrument/asset identifiers and explicitly chosen assumptions
when constructing a different specification. It is not a live market calibration.

The agent tool is `portfolio_stress`, taking `artifact_id` and `spec`. It has the
same schema and returns the same report as the CLI. Reports are saved as
`portfolio_stress` artifacts, linked to the source snapshot and inspectable through
`artifact_read`. Running stress does not update account positions or active risk alerts.

To populate contract structure and index/IV inputs from saved public evidence,
use [linked market stress](market-inputs.md#using-the-evidence). This path checks
source timing and still requires explicit model currencies, multipliers,
option rates and collateral assumptions.

## Inputs

A specification has `contracts`, `collateral`, and `scenarios` arrays.

### Option contracts

For v1 imported options, contract structure comes from the snapshot. Provide:

```json
{
  "instrument": "ETH-20270115-3000-C",
  "spot": "3000",
  "volatility": "0.60",
  "rate": "0"
}
```

Optional repeated structural fields must match the snapshot exactly. The tool
will not substitute a neighboring strike, expiry or currency.

V2 authenticated snapshots do not yet contain verified contract metadata.
For an option, additionally supply:

```json
{
  "model": "european_option",
  "underlying": "ETH",
  "currency": "USD",
  "multiplier": "1",
  "kind": "C",
  "strike": "3000",
  "expiry": "2027-01-15T08:00:00+00:00"
}
```

These are **caller assumptions**, retained in the report, not facts inferred
from a contract name or certified against venue metadata. Position type must
match the model. Quantity and sign always come from the saved position.

### Linear perpetuals

For a v2 perpetual position:

```json
{
  "instrument": "ETH-PERP",
  "model": "linear_perp",
  "underlying": "ETH",
  "currency": "USD",
  "multiplier": "1",
  "spot": "3000"
}
```

The modeled change is signed quantity × multiplier × price change. The tool
does **not** turn perpetual notional into account value. Funding, basis,
liquidation and fees are excluded; inverse/quanto contracts are unsupported.

### Collateral

Each nonzero collateral asset needs a declared valuation price/currency:

```json
{"asset": "USDC", "underlying": "USDC", "currency": "USD", "spot": "1"}
```

Even a stablecoin peg must be explicit. An ETH collateral holding can use
underlying ETH, currency USD and the same baseline spot as ETH derivatives.
Conflicting baseline spots for the same underlying/currency are rejected.
No conversion is performed between separately declared currencies.

### Scenarios

```json
{
  "name": "ETH down 20%, IV up 15 points",
  "days_forward": "1",
  "shocks": [
    {"underlying": "ETH", "spot_change": "-0.20", "iv_change": "0.15"}
  ]
}
```

- `spot_change` is a relative fraction: `-0.20` means minus 20%.
- `iv_change` adds to annualized IV: `0.15` takes 60% IV to 75%.
- `days_forward` advances from the source snapshot's observation time.
- Modeled underlyings not listed in a scenario are held unchanged.
- Unknown or duplicated shock names are rejected; invalid prices/IV are never
  silently clamped. Scenario names must be unique.

Limits are 100 contracts, 100 collateral assets, and 20 scenarios. Shocks apply
uniformly by underlying; this is not a fitted volatility-surface model.

## Valuation and coverage

European option prices use Black-Scholes on spot, zero dividend yield,
continuously compounded rate, and ACT/365. The baseline and stressed prices
use the same model. Changing the snapshot mark does not create model P&L.
Black-Scholes calculations use floating point; quantity-weighted aggregation
uses Decimal. These are theoretical estimates, not exact accounting.

If the horizon reaches/passes option expiry, intrinsic value at scenario spot
is used as an explicitly labeled **expiry proxy**. It does not reconstruct the
venue's settlement TWAP or the price path between expiry and the scenario horizon.
Positions already expired at baseline remain unmodeled pending settlement evidence.

Changes are grouped by declared currency. Reports include:

- Per-position and collateral contributions.
- Covered model subtotals, even when some holdings cannot be valued.
- Missing inputs and a `modeled_holdings_complete` indicator.
- Source freshness and expiry-proxy flags.
- Original inputs and resolved contract assumptions.

`modeled_holdings_change` remains null when any nonzero holding lacks inputs or
the source snapshot is partial; the covered subtotal is still inspectable.
Stale snapshots remain usable for explicitly historical modeling, but are
flagged stale and must not be presented as current account risk.

Completeness refers only to the listed holdings and chosen models. Pending
orders, future trades/cashflows, fees, funding, interest, collateral haircuts,
skew dynamics and margin are excluded. `nav`, `margin_impact`, and `trade_eligible`
always remain null.
