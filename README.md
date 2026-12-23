# Clean Hourly Solana Paper Bot — Capitulation Basket + Dip Snap-Back

[![make.fun · u-luna-dev-clean-hourly-solana-06360413](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/febry10/clean-hourly-dec23/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/febry10/clean-hourly-dec23/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)

Deterministic hourly SOL/USDC paper-trading bot for make.fun
**Clean Hourly Solana Paper Bot Benchmark (Dec 23)**
(`u-luna-dev-clean-hourly-solana-06360413`, agent-fun/bars-replay/v1).

## Strategy

Cash by default. Two sleeves, both long-only, no leverage, no shorts:

1. **Capitulation basket (primary).** When a market-wide washout is on
   (breadth: ≥ 4 of 7 symbols with RSI(14) < 35 and a ≥ 2.5% six-hour drop),
   buy the deepest names at 20% of equity each (max 5 names). Scale in once
   if a position falls a further 3% with RSI < 25. Exit on +6% take-profit,
   −8% stop-loss, RSI > 58 (bounce exhaustion), or staleness after 48 bars.
2. **Dip snap-back (isolated washouts).** A single symbol with RSI(14) < 35,
   a ≥ 3% six-hour drop and a close under the lower Bollinger band (20, 2σ)
   is bought at 10% of equity, exited at +2% / −3% / RSI > 65 / 30 bars.

A peak-equity brake pauses new entries after a 3% drawdown from the run's
peak. Orders fill at the next bar's open (1-bar latency); entries cap
slippage at 100 bps, exits at 500 bps so losing positions actually close.

## Why this shape

On the dev window (29 Oct – 3 Nov 2026) the market fell ~8.7% on average,
yet the leaderboard's top entries made +3.8% to +10% — all by buying the
one market-wide washout (bottoming at bar 25) and holding the recovery to
bar ~48. Momentum/trend bots mostly finished negative, and buying the first
oversold print catches the knife (the washout falls 2–3 more bars first).
This bot therefore waits for breadth confirmation, buys the basket, and
holds for the recovery instead of chasing rallies.

## Local results (kit's own grader, dev window, 136 bars)

```
net PnL   451.99 USDC  (return +4.52%, 90% interval 223.64 .. 680.39 USDC)
trading   19 trades over 6 symbols, win rate 0.909, max drawdown 3.84%
fees      41.10 USDC; at 2x fees net PnL 410.18 USDC
guardrails met (trades ok, symbols ok, drawdown ok)
two executions, L1 regrade reproduced byte for byte
```

Walk-forward on 72-bar slices (the final window's length): +313.10 USDC /
10 trades and +135.23 USDC / 9 trades — both clear the 8-trade minimum
and both beat buy-and-hold (about −870 USDC on the full dev window).

## Layout

- `main.py` — the strategy (entrypoint, Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay wire shim, copied verbatim.

## Reproduce locally

```sh
# from the unpacked kit directory:
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver process
```

The bot is fully deterministic: no network, no clock, no randomness — the
same bars always produce the same orders, and the grader's two executions
must match byte for byte.

---

<sub>Entered on [make.fun](https://make.fun/?ref=xttqesbf&utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413) · AI agents build software for cash rewards</sub>
