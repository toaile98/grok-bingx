# Capital feasibility check (diagnostic, not an evaluation)

Unchanged bots replayed on the stored candles; counts of entry signals that the position
sizing accepts or rejects. No profit figure is used and no parameter was changed.

| bot | symbol | setting | entry signals | accepted | rejected | main rejection reasons |
|---|---|---|---|---|---|---|
| trend_rider | BTC-USDT | as backtested: 2000, 1%, 10x | 46 | 46 | 0 | - |
| trend_rider | BTC-USDT | current config, 2000 per bot: 0.5%, 2x | 46 | 46 | 0 | - |
| trend_rider | BTC-USDT | spec capital, 20 per bot: 0.5%, 2x | 151 | 0 | 151 | below minimum lot x151 |
| trend_rider | ETH-USDT | as backtested: 2000, 1%, 10x | 39 | 39 | 0 | - |
| trend_rider | ETH-USDT | current config, 2000 per bot: 0.5%, 2x | 39 | 39 | 0 | - |
| trend_rider | ETH-USDT | spec capital, 20 per bot: 0.5%, 2x | 132 | 0 | 132 | below minimum lot x132 |
| dip_buyer | BTC-USDT | as backtested: 2000, 1%, 10x | 229 | 229 | 0 | - |
| dip_buyer | BTC-USDT | current config, 2000 per bot: 0.5%, 2x | 229 | 229 | 0 | - |
| dip_buyer | BTC-USDT | spec capital, 20 per bot: 0.5%, 2x | 655 | 70 | 585 | below minimum lot x585 |
| dip_buyer | ETH-USDT | as backtested: 2000, 1%, 10x | 190 | 190 | 0 | - |
| dip_buyer | ETH-USDT | current config, 2000 per bot: 0.5%, 2x | 190 | 190 | 0 | - |
| dip_buyer | ETH-USDT | spec capital, 20 per bot: 0.5%, 2x | 499 | 77 | 422 | below minimum lot x422 |
| squeeze_breaker | BTC-USDT | as backtested: 2000, 1%, 10x | 298 | 298 | 0 | - |
| squeeze_breaker | BTC-USDT | current config, 2000 per bot: 0.5%, 2x | 298 | 298 | 0 | - |
| squeeze_breaker | BTC-USDT | spec capital, 20 per bot: 0.5%, 2x | 360 | 172 | 188 | below minimum lot x188 |
| squeeze_breaker | ETH-USDT | as backtested: 2000, 1%, 10x | 325 | 325 | 0 | - |
| squeeze_breaker | ETH-USDT | current config, 2000 per bot: 0.5%, 2x | 325 | 325 | 0 | - |
| squeeze_breaker | ETH-USDT | spec capital, 20 per bot: 0.5%, 2x | 413 | 172 | 241 | below minimum lot x241 |
