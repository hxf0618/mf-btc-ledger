# Strategy: mf-btc-ledger

## Idea
Trade only clear, established trends in ETH, SOL and RAY quoted in BTC, on
15-minute candles. Crypto-vs-BTC pairs chop sideways most of the time, and
every round trip costs 0.3% in fees, so the bot stays out unless the trend is
unambiguous — and when it is wrong, it exits fast and then waits before
re-entering.

## Signals (per asset, independent)
- **Trend:** fast EMA (span 12) vs slow EMA (span 24) on the close price in pBTC.
- **Momentum:** close vs close 24 steps (6 hours) ago.
- **Buy** 50% of total holdings when all three hold: fast EMA above slow EMA,
  24-step momentum above +2.0%, and the last candle closed up. Only when not
  already holding that asset, not inside the post-sell cooldown (16 steps,
  4 hours), and no buy for the same asset is already waiting to fill.
- **Sell** 100% when any of these holds: fast EMA falls below slow EMA,
  24-step momentum drops below −1.0%, or the close falls 3% under the asset's
  own 48-step peak close.
- **Drawdown guard:** total holdings (BTC balance + positions at latest closes)
  are tracked against their running peak. If holdings fall 2% under the peak,
  the bot sells every held position and stops buying until holdings recover to
  within 1% of the peak.

## Ledger tracking
The bot mirrors the replay's ledger in integer pBTC math so its sizing is
honest: a decision fills at the asset's next candle open, so pending orders
are settled only when the next line arrives exactly one step later (a later
line means the order never filled). A buy spends floor(E × pct / 100) of total
holdings E and is only sent when the BTC balance (less spends reserved by
pending buys) covers it; a sell of 100% always closes the whole position.

## Parameters
FAST_SPAN 12, SLOW_SPAN 24, MOM_PERIOD 24, BUY_MOM_BPS +200, SELL_MOM_BPS
−100, PEAK_WINDOW 48, PEAK_DROP_BPS 300, COOLDOWN_STEPS 16, BUY_PCT 50,
SELL_PCT 100, DD_GUARD_BPS 200, DD_RECOVER_BPS 100. Chosen by a small grid
search on the kit's practice window, picking a stable plateau rather than a
sharp peak: neighbouring parameter sets score 1.033–1.036.

## Practice-window result
288 steps, 2026-12-01T00:15Z–2026-12-04T00:00Z: 6 buys, 3 sells, 9 filled
trades, final 1.051350 BTC, worst drawdown 1.45%, score 1.036080 BTC.
Two runs on the same feed produce byte-identical decisions.
