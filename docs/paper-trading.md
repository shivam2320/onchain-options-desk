# Paper-trading example integration

This optional integration illustrates market observations, strategy evaluation,
risk limits, simulated execution, and accounting. The core agent harness can
operate independently of strategies.

## Try it

Python 3.9+; the first version has no external dependencies.

```sh
python3 -m options_harness demo
python3 -m unittest discover -s tests -v
```

The demo uses two **synthetic** observations: buy an ETH call, then exit at a
profit threshold. It is a mechanics demonstration, not historical performance.
It creates a fresh in-memory account on every run.

## Real market data, simulated execution

```sh
python3 -m options_harness capture --output data/eth-snapshot.json
python3 -m options_harness run data/eth-snapshot.json --config examples/long-call.json
python3 -m options_harness status
python3 -m options_harness journal
```

Run promptly after capturing: observations older than 30 seconds are rejected.
Capture reads mainnet Derive V3 public APIs, selecting up to 12 active ETH calls
7–30 days out, closest to the current underlying price. Captures are sequential,
not atomic; each quote retains its own timestamp. Empty/one-sided books remain
empty/one-sided. No credentials are needed and no real orders are submitted.
Each capture requires a new output filename.

For historical observations, supply `--replay --db data/replay.sqlite`.
Input can be one snapshot or an ordered JSON array of snapshots. Replay uses
observation time. One database cannot mix synthetic and Derive observations, or
replay and current-time paper operation. Each observation is transactional;
re-running the same observation has no effect. Batches commit observation by
observation, so a failed batch can have an already-committed prefix.

## Example strategy

`examples/long-call.json` defines the rules:

- Buy one near-ATM ETH call with 7–30 days remaining when IV ≤ 65%.
- Spend up to $200 in premium (fees are additional).
- Exit at a 30% gain, 25% loss, or two days before expiry.
- Hold at most one instrument at a time.

Entry/exit evaluation uses ask/bid, respectively. Thresholds use entry cost
including opening fees, but exclude estimated closing fees. They are evaluated
only when you run the harness; they are not resting stop orders.
These rules illustrate integration, not an established trading edge.

## Bring your own strategy

Implement `Strategy.decide(snapshot, portfolio) -> list[Intent]` in Python.
Instantiate `Engine(store, your_strategy)` and call `run(snapshot)`.
Strategies return intents; the engine owns fills, accounting, and risk checks.
See `options_harness/strategy.py`.

An intent names an instrument, side, quantity, limit price, and reason.
The current executor supports long options and closing those longs. Short
options and multi-leg atomic execution require further execution/margin support.

## Execution and accounting

- Decimal cash, premium, fees, quantities, and cost basis.
- Marketable-limit, immediate-cross simulation at the observed top of book.
- Fill quantity capped by observed size and amount increments.
- Unfilled quantities are cancelled immediately; no queue/resting-order model.
- Shared liquidity consumption across intents within one observation.
- Default maximum aggregate open entry cost: $500, including entry fees.
- Fees are estimates: minimum of spot-notional taker fee and premium fee cap,
  plus one base fee per simulated fill. Discounts/account-specific fee rules
  are not modeled.
- Account starts with $10,000 simulated USDC. Cash is not portfolio NAV.
- Partial exits allocate cost proportionally; opening and closing fees affect P&L.
- SQLite retains observations, config, intents, rejections, fills, and warnings.

Expiry does **not** invent a settlement price or silently remove a position.
Expired holdings stay visible with an `expiry-requires-settlement` journal event.
Automatic venue settlement, mark-to-market NAV, live execution, RFQ, and
portfolio margin are follow-on work.

## Layout

```text
options_harness/
  models.py     Decimal types and snapshot validation
  strategy.py   Replaceable strategy protocol and example
  engine.py     Risk checks and paper execution
  store.py      Durable account and event journal
  derive.py     Public, read-only market-data adapter
  cli.py        Demo, capture, run, status, journal
tests/          Accounting and execution regression tests
```

The first vertical slice uses a small local paper executor. Nautilus is not yet
integrated; its pinned version and Derive execution behavior need a separate
integration test before it replaces the paper execution boundary.
