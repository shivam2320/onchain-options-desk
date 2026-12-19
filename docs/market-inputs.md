# Venue-backed market inputs

Capture public definitions and market inputs for the exact nonzero holdings in
a saved Derive account:

```sh
python3 -m options_harness agent risk --session SESSION_ID market-inputs SNAPSHOT_ID
```

The agent has the equivalent `portfolio_market_inputs` tool. No wallet approval
is needed for these public reads. Results are immutable session-scoped
`market_inputs` artifacts, linked to the original account snapshot and readable
through `artifact_read`.

Each capture is limited to 25 nonzero positions and two public requests per
position. Definitions retain currencies, trading increments, active state and
option strike/type/expiry. Quotes retain index/mark prices and, for options,
IV, forward and discount factor. Unrelated response fields are discarded.
Each failed definition or quote is recorded separately with a sanitized reason.

Quote timestamps, a five-minute freshness flag and offsets from the account
observation are included. Reads are sequential, not an atomic market snapshot;
new quotes do not refresh old holdings. Inactive instruments remain visible.
The ticker's instrument identity is bound to the exact request because its
response does not normally echo the name.

## Using the evidence

The `market-stress` command can populate a stress specification from this
evidence while requiring explicit model conventions:

```sh
python3 -m options_harness agent risk --session SESSION_ID market-stress MARKET_ARTIFACT_ID examples/market-stress.json
```

Edit the example to match your holdings and chosen assumptions. The equivalent
agent tool is `market_stress`, with `market_artifact` and `inputs` arguments.
It uses the snapshot linked by the market artifact, rather than accepting an
unrelated account snapshot.

Provide exactly one assumption entry for each nonzero holding: instrument,
model (`european_option` or `linear_perp`), model currency and multiplier.
Options also require a spot-model `rate`. Collateral inputs and scenarios use
the existing stress schema. Missing collateral inputs still produce partial
valuation rather than an invented zero risk.

Venue definitions supply underlying and option type/strike/expiry. Quotes
supply index price and option IV. Model currency remains explicit because a
venue quote currency alone does not establish the index's valuation convention.
For imported v1 holdings, supplied contract structure and multiplier must match
the imported metadata.

The command requires:

- Account observation, market capture and quotes no more than 300 seconds old.
- No future-dated observations.
- Each quote within 60 seconds of the account observation.
- Usable definition and quote evidence for every nonzero holding.
- Active instruments and options not already expired.

Freshness is recomputed when running stress, not taken from the capture's old
freshness flag. Existing conflicting-spot validation remains in force: different
index prices for the same underlying/model-currency pair are rejected rather
than averaged. Sequential market reads may therefore need a new capture.

Reports retain both artifact links, the assembled specification, explicit caller
assumptions, quote times/offsets and venue forward/discount-factor evidence.
No new network requests occur during stress preparation.

This is evidence-backed input preparation, not venue-model calibration.
Black-Scholes still uses the explicitly chosen rate and multiplier.
`option_pricing.r` is **rho**, not an interest rate; venue forwards and discount
factors are preserved but not converted into spot-model rates. Collateral prices
are also outside the public capture.

Do not combine recent prices with an old account baseline without explicitly
accounting for the timestamp mismatch. Contract definitions are venue evidence;
model conventions, settlement currency interpretation and missing valuation
inputs still need explicit handling.

Definition and ticker endpoints were checked with live public `ETH-PERP` reads.
Option normalization, partial failures and session isolation have fixture tests.
