# Derive authenticated account reads

## Connect with your browser wallet

```sh
python3 -m options_harness agent connect
```

The command starts a loopback-only service on a random port and opens a local
page. Use a browser with an injected Ethereum wallet extension (for example,
MetaMask). Click **Connect wallet**, choose a discovered subaccount, then
**Approve login & sync**. Your wallet signs the decimal timestamp as an EIP-191
login message. No private key, transaction, or session-key registration is needed.

Use `--session SESSION_ID` to save into an existing harness session, `--db PATH`
for a different database, or `--no-open` to print the link without launching a
browser. Keep the terminal running; Ctrl+C stops the service.

The link carries a per-process local access token in its fragment. The page
removes it from browser history after loading and keeps it only in memory.
Reload by reopening the full terminal link. Requests require that token, an
exact loopback Host, and the same Origin. The service does not enable CORS.

Account discovery uses public Derive data. Login challenges bind the selected
account, wallet, and operation, expire after 60 seconds, and are consumed once. The original
signed timestamp is forwarded unchanged. Derive validates the login signature
and account access. Proofs remain in memory and are not saved or logged.

Every additional sync requires a new wallet approval. Activity comparison has a
separate approval allowing up to nine history reads in the same 60-second window;
see [reconciliation](reconciliation.md). This does not enable
unattended background synchronization. WalletConnect, arbitrary contract-wallet
signatures, and a provider chooser for multiple injected wallets are not yet
implemented; this path uses `window.ethereum` and 65-byte EIP-191 signatures.

## Authentication

Derive HTTP requests authenticate with an EIP-191 `personal_sign` signature of
the current Unix milliseconds as a decimal string. Each request includes
`X-DeriveWallet`, `X-DeriveTimestamp`, and `X-DeriveSignature`.

A registered delegated session key can sign on behalf of its owner wallet.
Derive supports keys with **no protocol or off-chain scopes** for read-only use.
Register such a key through Derive's UI or official SDK. This harness does not
generate, register, or change keys.

## Alternative: local session-key setup

Install the optional signing dependency in your virtual environment:

```sh
python3 -m pip install '.[derive]'
```

Configure these environment variables through your local credential setup:

| Variable | Value |
|---|---|
| `DERIVE_WALLET` | Owner wallet address (`0x…`), not the session-key address |
| `DERIVE_SESSION_KEY` | Private key of the registered delegated session key |

Keys are not CLI arguments, task parameters, notes, or model inputs. The client
allows `private/get_subaccount`, seven activity-history endpoints and four
order-evidence endpoints, uses a fixed mainnet HTTPS endpoint, refuses
redirects, bounds responses, and sanitizes errors. It signs only login timestamps,
not EIP-712 actions. This application read boundary does not reduce the permissions
of a broader key registered at the venue.

Keep the local clock accurate. The client signs a fresh timestamp per request;
there is no separate HTTP login call or automatic retry.

## Sync and inspect

Use a session ID from `agent sessions`:

```sh
python3 -m options_harness agent portfolio --session SESSION_ID sync --account 123
python3 -m options_harness agent portfolio --session SESSION_ID list
python3 -m options_harness agent portfolio --session SESSION_ID summary ARTIFACT_ID
```

Replace `123` with your actual subaccount ID. Each successful sync saves immutable
evidence and links it to the previous sync of the same wallet/account in this
session. Failure saves no snapshot and preserves previous evidence.

Authentication is operator-only: environment variables alone do not grant the
model authenticated network access. The model can read the saved evidence through
the session's portfolio tools.

## Snapshot v2 and comparison semantics

V1 option-only imports remain supported. Authenticated reads use v2:

- Collaterals retain asset, currency, quantity, and venue mark value.
- Positions retain type (including perpetuals), signed quantity, mark, venue
  mark value, venue Greeks, unrealized P&L, and pending funding.
- Orders retain ID, instrument, side, remaining quantity, price, status and type.
  Signatures, signers, nonces, and unknown fields are not persisted.
- Valuation and net margin remain venue-reported figures. They are not available
  cash, independently verified NAV, or authorization to place an order.

Perpetual value is **not** quantity × mark; its venue value is preserved.
Greek units/scaling remain venue conventions. They are not multiplied by
position size again, rescaled, or aggregated into v1 Greek totals.

`observed_at` is local request start; `received_at` is local response receipt.
This is a request window, **not a venue feed timestamp**. Summaries flag snapshots
older than five minutes or in the future.

Coverage is the collections from `private/get_subaccount`. Trigger, algorithmic,
and RFQ orders are not separately reconciled. `complete` means the subaccount
response loaded successfully, not independent accounting reconciliation.

Comparisons show balance/position quantity changes and added, changed, or removed
orders. A removed order is not assumed filled; changes are not classified as
trades, funding, or settlement. Those require history and chain reconciliation.

## Verification and references

Browser-flow tests use an injected wallet/API double; HTTP tests exercise the
loopback token/origin checks, one-shot challenges, and account selection.
Run browser-script tests with `node tests/wallet_ui_test.cjs`.
Transport and normalization tests use synthetic responses based on the current
API schema. Signature tests recover the EIP-191 signer locally. The optional
dependency installation is verified on Python 3.9. The user has confirmed a
successful live wallet-approved account snapshot. Activity history retrieval
has synthetic-test coverage and still requires a live user approval to verify.

- [Session login](https://docs.derive.xyz/authentication/session-login.md)
- [Access scopes](https://docs.derive.xyz/authentication/access-scopes.md)
- [Session keys](https://docs.derive.xyz/authentication/session-keys.md)
- [API schema](https://docs.derive.xyz/openapi.json)
