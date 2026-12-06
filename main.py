# mf-btc-ledger: trend-following bot for make.fun "BTC Ledger" (agent-fun/btc-ledger/v1).
#
# Strategy (per asset, independent):
#   - EMA crossover: fast EMA (span 8) vs slow EMA (span 24) on the asset's close
#     price quoted in pBTC, plus a 24-step momentum filter (close vs close 24 steps ago).
#   - Buy 50% of total holdings when the fast EMA is above the slow EMA, 24-step
#     momentum is above +2.0%, and the last candle closed up; only when not already
#     holding that asset and not inside the post-sell cooldown (16 steps, 4 hours).
#     The +2% bar keeps it out of flat, choppy markets where the 0.3% fee eats
#     every round trip: on the practice window it was the single biggest lever.
#   - Sell 100% when the fast EMA falls below the slow EMA, or 24-step momentum
#     drops below -1.0%, or the asset falls 3% under its own 48-step peak close.
#   - Portfolio drawdown guard: if estimated total holdings fall 2% under their
#     running peak, sell every held position and stop buying until holdings recover
#     to within 1% of the peak.
#   - Fees are 0.3% per fill, so signals must be clear: no trade on a flat or
#     whipsawing market, and a cooldown after every sell.
#
# Ledger tracking (mirrors the rules, integer pBTC math):
#   - A decision fills at the asset's next candle open. A pending order is settled
#     when the asset's next line arrives exactly one step later; a later line means
#     the order was rejected (no candle at the next step) and nothing changes.
#   - Total holdings E = BTC balance + positions valued at latest closes. A buy's
#     spend is floor(E * pct / 100); a buy is only sent when the BTC balance (less
#     spends already reserved by pending buys) covers it.
#
# Protocol: one JSON object per line on stdin, exactly one decision JSON object per
# line on stdout, flushed before the next line is read; exit at end of input.
# Standard library only, fully deterministic (no randomness, no time, no network).

import json
import sys

STEP_MS = 15 * 60_000
START_PBTC = 1_000_000_000_000
FEE_NUM = 9970          # 0.3% fee: keep 9970/10000 of the traded value
FEE_DEN = 10_000
UNIT = 1_000_000_000_000  # 10^12: pBTC per BTC, and 10^-12 units per asset unit

FAST_SPAN = 12
SLOW_SPAN = 24
MOM_PERIOD = 24
BUY_MOM_BPS = 200       # +2.0% over 24 steps to buy
SELL_MOM_BPS = -100     # -1.0% over 24 steps to sell
PEAK_WINDOW = 48
PEAK_DROP_BPS = 300     # -3% under the asset's 48-step peak close to sell
COOLDOWN_STEPS = 16
BUY_PCT = 50
SELL_PCT = 100
DD_GUARD_BPS = 200      # sell everything if equity is 2% under its peak
DD_RECOVER_BPS = 100    # resume buying once within 1% of the peak

HOLD = {"action": "hold"}


class AssetState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "qty", "pending",
                 "cooldown_until", "peak_close", "last_close", "last_t",
                 "n_lines")

    def __init__(self):
        self.closes = []          # close prices (int pBTC), oldest first
        self.ema_fast = None      # float
        self.ema_slow = None      # float
        self.qty = 0              # asset units in 10^-12
        self.pending = None       # (side, t_decided, spend_or_qty)
        self.cooldown_until = -1  # step index; no buy before this step
        self.peak_close = 0       # max close over the last PEAK_WINDOW steps
        self.last_close = 0
        self.last_t = -1
        self.n_lines = 0


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.assets = {}
        self.step = 0             # number of lines answered so far
        self.equity_peak = START_PBTC
        self.in_guard = False     # drawdown guard active

    def _state(self, asset):
        st = self.assets.get(asset)
        if st is None:
            st = AssetState()
            self.assets[asset] = st
        return st

    def _reserved_spend(self):
        total = 0
        for st in self.assets.values():
            if st.pending is not None and st.pending[0] == "buy":
                total += st.pending[2]
        return total

    def _equity(self):
        total = self.btc
        for st in self.assets.values():
            if st.qty > 0 and st.last_close > 0:
                total += (st.qty * st.last_close) // UNIT
        return total

    def _settle_pending(self, st, t, open_price):
        """Settle the asset's pending order if this line is exactly one step after
        the line it was decided on; a later line means it never filled."""
        p = st.pending
        if p is None:
            return
        st.pending = None
        side, t_decided, amount = p
        if t != t_decided + STEP_MS:
            return  # rejected: no candle at the next step
        if side == "buy":
            spend = amount
            net = (spend * FEE_NUM) // FEE_DEN
            qty = (net * UNIT) // open_price if open_price > 0 else 0
            if qty > 0:
                self.btc -= spend
                st.qty += qty
        else:  # sell
            qty = amount
            if qty > 0 and st.qty > 0:
                qty = min(qty, st.qty)
                proceeds = ((qty * open_price) // UNIT) * FEE_NUM // FEE_DEN
                self.btc += proceeds
                st.qty -= qty

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_s = c.get("open")
        close_s = c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        open_price = int(open_s)
        close_price = int(close_s)
        if open_price <= 0 or close_price <= 0:
            return HOLD

        st = self._state(asset)
        self._settle_pending(st, t, open_price)

        # Record this candle.
        st.last_close = close_price
        st.last_t = t
        st.closes.append(close_price)
        if len(st.closes) > PEAK_WINDOW:
            st.closes.pop(0)
        if st.ema_fast is None:
            st.ema_fast = float(close_price)
            st.ema_slow = float(close_price)
        else:
            a_fast = 2.0 / (FAST_SPAN + 1)
            a_slow = 2.0 / (SLOW_SPAN + 1)
            st.ema_fast += a_fast * (close_price - st.ema_fast)
            st.ema_slow += a_slow * (close_price - st.ema_slow)
        st.peak_close = max(st.closes)

        self.step += 1
        st.n_lines += 1

        # Equity and drawdown guard, valued at latest closes.
        equity = self._equity()
        if equity > self.equity_peak:
            self.equity_peak = equity
        if not self.in_guard and equity * 10000 < self.equity_peak * (10000 - DD_GUARD_BPS):
            self.in_guard = True
        elif self.in_guard and equity * 10000 >= self.equity_peak * (10000 - DD_RECOVER_BPS):
            self.in_guard = False

        holding = st.qty > 0

        # Drawdown guard: exit everything, never buy.
        if self.in_guard:
            if holding:
                st.pending = ("sell", t, st.qty)
                st.cooldown_until = st.n_lines + COOLDOWN_STEPS
                return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        # Momentum over MOM_PERIOD steps (needs that much history).
        mom_bps = None
        if len(st.closes) > MOM_PERIOD:
            ref = st.closes[-MOM_PERIOD - 1]
            if ref > 0:
                mom_bps = (close_price - ref) * 10000 // ref

        # Sell signals.
        if holding:
            trend_down = st.ema_fast < st.ema_slow
            mom_down = mom_bps is not None and mom_bps <= SELL_MOM_BPS
            peak_drop = (st.peak_close > 0
                         and close_price * 10000 < st.peak_close * (10000 - PEAK_DROP_BPS))
            if trend_down or mom_down or peak_drop:
                st.pending = ("sell", t, st.qty)
                st.cooldown_until = st.n_lines + COOLDOWN_STEPS
                return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        # Buy signals.
        if st.pending is not None:
            return HOLD  # a buy is already waiting to fill; never stack orders
        if st.n_lines < st.cooldown_until:
            return HOLD
        if len(st.closes) <= MOM_PERIOD:
            return HOLD
        trend_up = st.ema_fast > st.ema_slow
        mom_up = mom_bps is not None and mom_bps >= BUY_MOM_BPS
        candle_up = close_price > open_price
        if not (trend_up and mom_up and candle_up):
            return HOLD

        # Size: 50% of total holdings if affordable, else 20%, else hold.
        equity_now = self._equity()
        available = self.btc - self._reserved_spend()
        for pct in (BUY_PCT, 20):
            spend = (equity_now * pct) // 100
            if spend > 0 and spend <= available:
                st.pending = ("buy", t, spend)
                return {"action": "buy", "pct": pct}
        return HOLD


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
