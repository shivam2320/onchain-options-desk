---
name: options-analysis
description: Use for option pricing, Greeks, comparing structures, or hedge payoff scenarios. Separate executable market evidence from theoretical calculations.
---

# Options analysis

1. Identify the underlying, option type, horizon or expiry, quantity, settlement
   currency, and objective. Ask for missing inputs. Treat hypothetical inputs as
   hypothetical throughout the answer.
2. For current markets, discover exact instruments with `list_instruments` and
   read `get_ticker`, or use `market_snapshot` for its limited ETH-call universe.
   Check activation, expiry, observation time, and the executable side's size.
   A mark is a valuation, not a price at which an order can necessarily fill.
3. Use `option_price` for theoretical premium and Greeks. Give it annualized IV
   as a fraction and explicitly chosen days/rate. It is a zero-dividend
   Black-Scholes model, not Derive's margin or forward-pricing engine.
4. Use `expiry_payoff` for structures with a common underlying, expiry, and
   settlement currency. Positive quantity means long, negative means short.
   Include provided fees. A few scenarios do not establish maximum loss.
5. Explain the result briefly: inputs and provenance, calculated outcomes,
   important assumptions, and unresolved questions. Cite the supporting tool
   artifact IDs so a result can be traced back to its inputs.

Keep expiry P&L separate from pre-expiry valuation and margin. A spread can have
a bounded expiry payoff while incurring interim margin or execution exposure.
These tools cannot establish that a strategy has an edge, or that a portfolio
has enough collateral. Do not describe research or paper results as live trades.
