# Account risk monitoring

Risk checks evaluate saved account evidence against an operator-owned policy.
They produce persistent reports and alert transitions. They do not sign, submit,
approve, or block venue orders; `trade_eligible` remains unknown.

## Configure and check

Choose a portfolio snapshot artifact ID from `agent portfolio ... list`.
Copy and edit `examples/risk-policy.json` for your desired limits; the sample
limits are illustrative and are not applied automatically.

```sh
python3 -m options_harness agent risk --session SESSION_ID configure SNAPSHOT_ID examples/risk-policy.json
python3 -m options_harness agent risk --session SESSION_ID check SNAPSHOT_ID
python3 -m options_harness agent risk --session SESSION_ID alerts SNAPSHOT_ID
```

A policy is bound to the snapshot's session, source, protocol, account, and wallet.
An imported account and a live account cannot accidentally share a policy.
Updates create new policy revisions; previous reports and alert history remain
in SQLite. The active-alert view uses the current policy revision.

Only operator CLI/library configuration writes policies. Agent tools `risk_check`
and `risk_alerts` can evaluate or read them, not modify thresholds.

## Monitor freshness and new snapshots

```sh
python3 -m options_harness agent risk --session SESSION_ID watch SNAPSHOT_ID --cycles 12 --interval 60
```

This runs up to 12 checks at 60-second intervals while the process is running.
It follows the latest saved snapshot of the same account/source. New snapshots
from wallet syncs are picked up automatically. **It does not log in, fetch prices,
or refresh account data**. If no new snapshot arrives, freshness eventually
breaches its limit. Ctrl+C stops the watcher.

The existing recurring agent task mechanism can also invoke `risk_check` when
given a source artifact ID. No separate model is needed for the CLI watcher.
Alerts are local database records and terminal output, not email/push delivery.

## Policy fields and units

| Field | Meaning |
|---|---|
| `max_age_seconds` | Maximum snapshot age, default 300; future observations also breach |
| `min_initial_margin` | Minimum venue-native **net** initial margin, default `"0"` |
| `min_maintenance_margin` | Minimum venue-native **net** maintenance margin, default `"0"` |
| `max_open_orders` | Optional maximum count; not a measure of order exposure |
| `max_abs_position` | Instrument → maximum absolute quantity in native instrument units |
| `max_abs_position_with_orders` | Instrument → maximum absolute quantity under independent fills of known pending orders |
| `max_abs_greeks` | Limits keyed by underlying, currency, and Greek |

Greek limits contain `underlying`, `currency`, `greek` (`delta`, `gamma`, `vega`,
or `theta`), and decimal-string `limit`. They constrain absolute **net** values,
not gross risk. Separate underlyings/currencies are never added together.

Liquidation state and negative collateral are also monitored. Active liquidation
is a breach; negative collateral is a warning because a negative balance alone
does not establish liquidation. Threshold equality passes; margin below its
floor or exposure above its cap breaches.

## Known versus unknown

- Fresh v2 authenticated snapshots support venue-native net margin, liquidation,
  collateral quantities, and per-instrument position checks. Margin is **not**
  calculated as equity minus the venue's net-margin figure.
- V2 Greeks retain venue units/scaling, which are not independently normalized.
  Normalized Greek checks stay `unknown`, even if numerical values are present.
- V1 operator-imported options use the declared multiplier and per-unit Greek
  conventions. Missing/stale Greeks produce unknown checks; they never become zero.
- Collateral assets remain separate quantities with venue values labeled as such.
  There is no FX conversion, haircut, or cross-asset collateral total.
- Authenticated open-order count is a lower bound: above the configured maximum
  can breach, but a lower count cannot pass without trigger/algo/RFQ coverage.
- Stale or partial evidence makes dependent checks unknown. The freshness check
  itself breaches. Expired imported positions carry a settlement warning.

Overall status prioritizes `breach`, then `unknown`, then `warning`, otherwise
`within_configured_limits`. That final label is not a guarantee of safety.
Held-position caps omit possible pending-order fills. The separate order-aware
caps check directional fill scenarios, with incomplete order coverage remaining
unknown rather than passing. [Price/volatility stress](stress-testing.md) is
available as a separate hypothetical report with explicit model assumptions.
It does not mutate alert state or provide proposed-order margin simulation.

See [pending-order scenarios](order-impact.md) for the `order_impact` agent tool
and `risk impact` CLI command. Hypothetical proposals never modify live alert state.

## Alert semantics

Reports and state changes commit in one SQLite transaction. Alerts are emitted
on status changes, not every polling cycle. A breach changing to unknown is
recorded as unknown—not as resolved. Only a later pass represents the check
returning within its configured limit.

Historical snapshot checks are retained as reports but cannot replace the latest
monitored state. A newly imported older snapshot does not supersede fresher data.
Alert inspection shows the last evaluation time and does not silently reevaluate
freshness. Use `check`/`watch` to update it.

This layer is covered by deterministic tests for net-margin interpretation,
signed exposures, missing data, staleness, policy isolation, revisioning,
deduplicated alerts, restart behavior, and transactional rollback.
