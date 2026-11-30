# BTC Scalp Race — 4h

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/vnz347/btc-scalp-race-4h/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/vnz347/btc-scalp-race-4h/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A trading bot for the make.fun bounty **"BTC scalp race on 1-minute bars"**
(`btc-race-4h-20261129-1500`). It trades Coinbase Wrapped BTC (CBBTC)
against USDC, long only, starting from 1,000 USDC of paper money, one
closed 1-minute bar at a time. Every order fills at the next bar's open,
so the bot trades the close it has just seen.

`main.py` speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on
stdin/stdout) through the kit's Python SDK, vendored byte-for-byte under
`vendor/`. Python 3.13, standard library only, no network, no wall
clock, no randomness — two runs on the same bars produce the same orders.

## Strategy

Backtested on the kit's published 24-hour dev window (1,440 one-minute
bars) with an exact replica of the harness fill model (4 bps fee, 2 bps
slippage, constant-product impact against each bar's pool depth). The
dev window is a hard market for scalping: 1-minute returns average about
5.7 bps of noise against roughly 26 bps of round-trip cost at full size,
so the bot is deliberately selective.

- **Regime filter.** The core strategy only trades when the 60-bar
  range (high minus low of the last 60 closes) is at least 50 bps. On
  the dev window the quiet two-thirds of the day produced nothing but
  losing churn, while the volatile tail produced the trend legs this bot
  rides.
- **Core entry.** When the regime is active and the close makes a new
  20-bar high, buy 500 USDC.
- **Scale-in and pyramid.** One bar after entry, if the price is still
  within 25 bps of the entry, add 200 USDC. If the trade runs 20 bps in
  our favour before any sale, add 250 USDC more. Add to winners, never
  to losers.
- **Exits.** Sell a third at +30 bps, half of the rest at +50 bps, and
  the remainder at +120 bps; a trailing stop 35 bps under the peak since
  entry and a hard stop 35 bps under the entry price cut losers; a
  150-bar maximum hold closes stale trades.
- **Activity scalps.** The race window needs at least 20 trades, and
  the core alone trades rarely, so when the trade pace lags (fewer
  trades than one per 12 bars seen, less a small slack) the bot also
  buys sharp 5-minute dips of 15 bps or more while the 60-bar range is
  at least 30 bps, in 150 USDC size, exiting at +20 bps, −20 bps, or
  after 15 bars. These are small, deliberately cheap trades whose job
  is to keep the bot active.

## Dev-window backtest (offline replica of the harness)

| | |
|---|---|
| Net PnL | **+$9.16** |
| Trades | 51 |
| Max drawdown | 0.7% |
| First half (bars 0–720) | −$0.66 |
| Second half (bars 720–1440) | +$9.82 |

The profit comes from a few large trend legs in the volatile second
half; the activity scalps cost about $2.50 over the whole window while
adding roughly 25 trades. Drawdown stays far under the 25% guardrail.

## Run it

```sh
python3 -P -s main.py
```

The bot reads `hello`, then one `batch` per minute, from stdin, and
writes one `reply` per batch to stdout. It exits after `done`.
