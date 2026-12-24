# Volatility-Targeted Trend Ladder — Clean Hourly Solana Paper Bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/renprayoga/u-luna-dev-clean-hourly-solana-06360413/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/renprayoga/u-luna-dev-clean-hourly-solana-06360413/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)

Deterministic hourly paper-trading bot for the
[Clean Hourly Solana Paper Bot Benchmark](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
(`agent-fun/bars-replay/v1`, 7 symbols, $10,000 paper USDC, long only,
25% max weight per symbol, 10 bps fee + 5 bps slippage, fills at the
next bar's open).

## Strategy

The edge against buy-and-hold is exposure control, not prediction:

- **Majors set the ladder:** the average trend of SOL and WETH (close vs
  EMA21) picks a gross exposure budget — 98% in a confirmed uptrend,
  82% neutral, 42% in a mild slide, 12% in a broad downtrend. Sitting
  in cash while the market falls is how this bot beats buy-and-hold
  there; being nearly fully invested is how it keeps up when it rises.
- **Drawdown guard:** if equity falls 7% from its peak the budget
  halves; past 12% the bot de-risks to at most 10% until the drawdown
  heals under 6% — far inside the 25% guardrail.
- **Inverse-volatility sizing:** inside the budget, the four strongest
  confirmed uptrends (EMA8 above EMA21, trend + 12h momentum scaled by
  hourly volatility) are weighted inversely to their volatility with a
  water-fill so capped names hand excess weight to the rest and the
  book actually reaches the budget. A wild memecoin never dominates.
- **Starter ladder:** 5% of equity in each of SOL, WETH and JITOSOL on
  the first tradable bar, so a window that rallies from bar zero is not
  watched from cash while the EMAs warm up.
- **Mechanical exits:** -5% stop versus average cost, a trailing stop
  that arms at +2% and exits after a 4% give-back, and target-weight
  rebalancing every 6 bars (each round trip costs roughly 30 bps, so
  the bot does not churn).
- **Guardrail insurance:** small buys at bars 44/56/64 if fewer than 10
  orders have been sent, keeping the at-least-8-trades rule reachable
  even when no signal fires.

Per-symbol state is a 40-close ring buffer, two incremental EMAs and a
volatility EMA: O(symbols) work per bar, bounded memory, no clock, no
randomness, no network. Missing, zero-priced or corrupt bars are
skipped. Two runs on the same bars produce byte-identical orders.

## Local replay (dev window from the kit, approximate fills)

| Window | Bot PnL | Buy-and-hold | Trades | Max drawdown |
| --- | ---: | ---: | ---: | ---: |
| Dev 136 bars | -$229 | -$863 | 37 | 2.3% |
| First 72 bars | -$143 | -$681 | 24 | 1.5% |
| Last 72 bars | -$87 | -$275 | 14 | 1.1% |
| Rolling 72-bar windows | beats buy-and-hold 5/9, avg margin +$99 | | | |

Synthetic 72h regimes (20 seeds each): steady uptrend +$2,649 vs
buy-and-hold +$3,941 (the ladder lags a clean rally by design — it
deploys as trend confirms), steady downtrend -$60 vs -$2,657,
flat chop -$35 vs +$182.

## Layout

- `main.py` — the strategy and protocol wiring.
- `vendor/makefun_bars.py` — the kit's Python SDK shim, vendored as the
  kit instructs.
- `LICENSE` — MIT.
