# Strategy — BTC Ledger bot

## Idea

Trend following, not prediction. On 15-minute candles the one-candle
direction is noise (in the practice window a candle that closed up was
followed by another up candle only ~47–54% of the time), so this bot only
trades when a trend is big enough to see over the noise: it compares a
fast moving average of the last 8 closes with a slow moving average of
the last 24 closes, per asset, and acts only when the gap clears a band.

## Signals

- **Buy** 30% of total holdings when the fast average is more than 0.8%
  above the slow average and the bot holds none of that asset. 30% per
  asset means at most ~90% of holdings is ever deployed (three assets),
  so one bad fill cannot sink the run.
- **Sell** the whole position when the fast average falls more than 1.2%
  below the slow average. The exit band is wider than the entry band, so
  the bot holds through ordinary chop instead of flipping back and forth
  and paying the 0.3% fee each way.
- **Stop-loss:** if a held asset's close falls 3% below the price the
  position filled at, sell it all. This caps what any single position
  can lose.
- **Drawdown guard:** if total holdings fall more than 4% below their
  peak, sell every position as its line arrives and buy nothing for 24
  steps; after the cooldown the peak is re-baselined from the new level
  so the guard can trip again later instead of blocking trading forever.
- **Cooldown:** after any sell, the same asset is not re-bought for 8
  steps, which stops whipsaw re-entries.
- **No-trade fallback:** the entry needs at least one filled trade to
  take a prize. If no trade has filled by step 180 (of 288), the bot
  buys 20% of the relatively strongest asset (highest fast/slow ratio).
  This only matters in a window with no trend at all; in a trending
  window the normal signals fire long before step 180.

## Ledger

The bot keeps its own exact ledger — BTC balance, positions, pending
orders — because the replay never tells it its balance. A buy or sell
decided on a line fills at that asset's next candle open, so the bot
settles a pending order when the asset's next line arrives (and treats
it as rejected when the next line is more than one step later). Total
holdings E is the balance plus every position valued at its latest
close, exactly as the replay defines it, and a buy is only sent when
its spend fits the balance minus the spends of buys still waiting to
fill.

## Arithmetic

All prices are integers (pBTC per whole unit) and every signal uses
exact integer sums — no floats, no randomness — so two runs on the same
candles give identical decisions.

## Practice result

Graded locally with the kit's own grader on the practice window
(2026-12-01 → 2026-12-04, 288 steps):

- Score **1,048,207,918,948 pBTC** (final BTC × (1 − worst drawdown))
- Final BTC **1.0673**, worst drawdown **1.79%**
- **3 trades** (one buy per asset, no sells; positions closed by the
  end-of-run sale), 0 rejected decisions, fees 0.0056 BTC
- Baselines on the same window: hold 1.0000 (but no trade, so no prize),
  one-candle momentum 0.6209 (440 trades — the fee and whipsaw cost).

The practice window was flat for ~2 days and then rallied ~9% in the
last 18 hours; the bot bought into the rally once per asset and held.
Parameters were chosen to be robust rather than fitted: the bands are
wide enough that 15-minute noise does not trigger trades, and the bot
was also checked on the window mirrored into a downtrend, where it
stays in cash except for the small fallback trade (score ~0.987, still
prize-eligible) instead of chasing a falling market.
