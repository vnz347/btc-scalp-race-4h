"""BTC scalp-race bot for make.fun btc-race-4h-20261129-1500.

Trades Coinbase Wrapped BTC (CBBTC) against USDC, long only, on 1-minute
bars, speaking agent-fun/bars-replay/v1 through the kit's vendored Python
SDK (vendor/makefun_bars.py). Python 3.13, standard library only.

Strategy (written from scratch; parameters picked from backtests on the
kit's published dev window, favouring few parameters and behaviour that
holds up in both halves of that window):

* Regime filter. A 60-bar range (high minus low of the last 60 closes)
  measures the market's recent movement. The core strategy only trades
  when that range is at least 50 bps: on the dev window the quiet
  two-thirds of the day produced nothing but losing churn, while the
  volatile tail produced the trend legs this bot rides.
* Core entry. When the regime is active and the close makes a new
  20-bar high, buy 500 USDC. The breakout must be a fresh high, not a
  level the price has already visited.
* Scale-in and pyramid. One bar after entry, if the price is still
  within 25 bps of the entry, add 200 USDC. If the trade runs 20 bps
  in our favour before any sale, add 250 USDC more: add to winners,
  never to losers.
* Exits. Sell a third at +30 bps, half of the rest at +50 bps, and the
  remainder at +120 bps; a trailing stop 35 bps under the peak since
  entry and a hard stop 35 bps under the entry price cut losers; a
  150-bar maximum hold closes stale trades.
* Activity scalps. The race window needs at least 20 trades, and the
  core alone trades rarely, so when the trade pace lags (fewer trades
  than one per 12 bars seen, less a small slack) the bot also buys
  sharp 5-minute dips of 15 bps or more while the 60-bar range is at
  least 30 bps, in 150 USDC size, exiting at +20 bps, -20 bps, or
  after 15 bars. These are small, deliberately cheap trades whose job
  is to keep the bot active; on the dev window they cost about $2.50
  over 1,440 bars while adding roughly 25 trades.
* Catch-up scalps. The range gate above is the weak point in a quiet
  race window: if the range stays under 30 bps for hours, no scalp
  ever fires and the 20-trade guardrail is at risk. So when the bot
  is badly behind pace (6 trades further behind than the slack above
  already allows), it also buys a deeper 5-minute dip of 25 bps or
  more with no range requirement, same 150 USDC size and exits. The
  deeper dip pays for the missing range filter with a better entry
  price; it fires rarely, only when the pace insurance is failing.

Everything is deterministic: no randomness, no wall clock, no network,
no files outside the repository. All decisions use only the bars the
harness has sent so far. Orders fill at the next bar's open, so the
bot sizes against the latest close's pool depth and caps its own
slippage at 150 bps (fills normally deviate far less: the 1-minute
open/close gap plus 2 bps modelled slippage plus a few bps of impact).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
MIN_NOTIONAL = 100_000_000          # 100 USDC, in quote units
MAX_SLIPPAGE_BPS = 150

# Core trend rider.
VOL_MIN_BPS = 50                    # 60-bar range that counts as "active"
BREAKOUT_BARS = 20                  # new high over this many closes
CORE_SIZE = 500_000_000             # 500 USDC
SCALE_SIZE = 200_000_000            # scale-in one bar after entry
SCALE_WITHIN_BPS = -25              # scale in unless price fell this far
PYR_SIZE = 250_000_000              # pyramid size
PYR_AT_BPS = 20                     # add when the trade is this far ahead
TP1_BPS = 30                        # sell a third
TP2_BPS = 50                        # sell half of the rest
TP3_BPS = 120                       # sell the remainder
TRAIL_BPS = 35                      # trailing stop under the peak
STOP_BPS = 35                       # hard stop under the entry price
MAX_HOLD_BARS = 150

# Activity scalps (trade-pace insurance).
ACT_VOL_BPS = 30                    # 60-bar range for a scalp
ACT_DIP_BPS = 15                    # 5-minute dip that triggers a scalp
ACT_SIZE = 150_000_000              # 150 USDC
ACT_TP_BPS = 20
ACT_STOP_BPS = 20
ACT_HOLD_BARS = 15
PACE_DIV = 12                       # one trade per this many bars seen
PACE_SLACK = 2
# Catch-up scalps: fire on a deeper dip with no range requirement
# when the bot is this many trades further behind pace than the
# slack above already allows.
ACT_CATCHUP_DIP_BPS = 25
PACE_CATCHUP_SLACK = 6

CORE_COOLDOWN = 5                   # bars to wait after a core exit
ACT_COOLDOWN = 1                    # bars to wait after a scalp exit


class Bot:
    """State for one run. All state derives from the bars and fills seen."""

    def __init__(self):
        self.closes = []            # closes of CBBTC bars, in order
        self.hold = 0               # bars the current position has been held
        self.cool = 0               # bars left of the post-exit cooldown
        self.peak = 0               # highest close since entry
        self.mode = None            # "core" or "act" while holding
        self.pyramided = False
        self.scaled = False
        self.stage = 0              # 0 full, 1 sold a third, 2 sold two thirds
        self.trades = 0             # orders issued so far (pace keeping)

    def _range_bps(self):
        seg = self.closes[-60:]
        return (max(seg) / min(seg) - 1) * 10_000

    @staticmethod
    def _entry_price(holding):
        # Holding.cost is the fee-inclusive notional spent; the harness
        # reduces it proportionally on partial sells, so cost/qty is the
        # average fill price of what is still held.
        return holding.cost * 10**13 // (holding.qty * 10**6)

    def _exit_all(self):
        self.hold = 0
        self.cool = CORE_COOLDOWN if self.mode == "core" else ACT_COOLDOWN
        self.peak = 0
        self.mode = None
        self.pyramided = False
        self.scaled = False
        self.stage = 0

    def _buy(self, state, amount):
        amount = min(amount, state.weight_room(SYMBOL), state.cash)
        if amount < MIN_NOTIONAL:
            return None
        self.trades += 1
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _sell(self, state, qty):
        if qty <= 0:
            return None
        close = state.close(SYMBOL)
        # A partial sell must be worth at least 100 USDC at the latest
        # close; if it is not, sell the whole position instead.
        holding = state.positions.get(SYMBOL)
        if holding is not None and qty < holding.qty:
            if state.value(SYMBOL, qty, close) < MIN_NOTIONAL:
                qty = holding.qty
        self.trades += 1
        return {"side": "sell", "symbol": SYMBOL, "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def on_batch(self, state, batch):
        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
                break
        if bar is None:
            # No CBBTC bar this minute: nothing new to decide on.
            return []
        self.closes.append(int(bar["c"]))
        if state.warming_up:
            return []

        if self.cool > 0:
            self.cool -= 1

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0

        if qty > 0:
            self.hold += 1
            close = self.closes[-1]
            self.peak = max(self.peak, close)
            entry = self._entry_price(holding)
            ret = (close / entry - 1) * 10_000
            retr = (close / self.peak - 1) * 10_000
            if self.mode == "core":
                if ret <= -STOP_BPS or retr <= -TRAIL_BPS or self.hold >= MAX_HOLD_BARS:
                    order = self._sell(state, qty)
                    self._exit_all()
                    return [order] if order else []
                if not self.scaled and self.hold == 1 and ret >= SCALE_WITHIN_BPS:
                    self.scaled = True
                    order = self._buy(state, SCALE_SIZE)
                    return [order] if order else []
                if not self.pyramided and ret >= PYR_AT_BPS and self.stage == 0:
                    self.pyramided = True
                    order = self._buy(state, PYR_SIZE)
                    return [order] if order else []
                if self.stage == 0 and ret >= TP1_BPS:
                    self.stage = 1
                    order = self._sell(state, qty // 3)
                    return [order] if order else []
                if self.stage == 1 and ret >= TP2_BPS:
                    self.stage = 2
                    order = self._sell(state, qty // 2)
                    return [order] if order else []
                if self.stage == 2 and ret >= TP3_BPS:
                    order = self._sell(state, qty)
                    self._exit_all()
                    return [order] if order else []
            else:  # activity scalp
                if ret >= ACT_TP_BPS or ret <= -ACT_STOP_BPS or self.hold >= ACT_HOLD_BARS:
                    order = self._sell(state, qty)
                    self._exit_all()
                    return [order] if order else []
            return []

        if len(self.closes) < 60 or self.cool > 0:
            return []

        close = self.closes[-1]
        rng = self._range_bps()
        if rng >= VOL_MIN_BPS and close >= max(self.closes[-BREAKOUT_BARS - 1:-1]):
            self.hold = 0
            self.peak = close
            self.mode = "core"
            self.pyramided = False
            self.scaled = False
            self.stage = 0
            order = self._buy(state, CORE_SIZE)
            return [order] if order else []

        pace_target = len(self.closes) / PACE_DIV - PACE_SLACK
        pace_behind = self.trades < pace_target
        dip = (close / self.closes[-6] - 1) * 10_000 <= -ACT_DIP_BPS
        deep_dip = (close / self.closes[-6] - 1) * 10_000 <= -ACT_CATCHUP_DIP_BPS
        badly_behind = self.trades < pace_target - PACE_CATCHUP_SLACK
        scalp_now = pace_behind and (
            (rng >= ACT_VOL_BPS and dip) or (badly_behind and deep_dip))
        if scalp_now:
            self.hold = 0
            self.peak = close
            self.mode = "act"
            self.pyramided = False
            self.scaled = False
            self.stage = 0
            order = self._buy(state, ACT_SIZE)
            return [order] if order else []
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
