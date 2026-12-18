---
name: market-research
description: Use to inspect current onchain option listings, liquidity, bid/ask quotes, and venue IV. Report observable facts and data gaps.
---

# Market research

1. Establish the underlying and horizon. `list_instruments` supports ETH, BTC,
   and HYPE options. `market_snapshot` only selects ETH calls 7–30 days out.
2. Discover instruments, filter for active contracts and the requested expiry,
   then inspect exact tickers. Continue pagination when a page is insufficient.
   Describe a partial sample as a partial sample.
3. For each important observation, report timestamp, bid/ask and size, mark,
   and available IV. Missing or zero-sided liquidity is a result worth stating,
   not a value to fill from a model.
4. Use `artifact_read` when evidence has been shortened. Do not infer omitted
   contracts from a preview.
5. Conclude with a concise factual summary, evidence artifact IDs, and data gaps.

Current IV alone cannot establish whether volatility is historically cheap.
That requires a comparable historical series and a declared methodology.
Do not create a trading action from a market-research request.
