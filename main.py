# BTC Ledger bot: trend following on 15-minute ETH/SOL/RAY candles quoted in BTC.
#
# How it decides (see STRATEGY.md for the full write-up):
#   - Per asset it tracks the closes and compares a fast moving average of the
#     last FAST closes with a slow moving average of the last SLOW closes.
#   - It buys BUY_PCT percent of total holdings when the fast average rises
#     above the slow one by more than BUY_BAND (a real trend, not noise) and
#     it holds none of that asset; it sells the whole position when the fast
#     average falls below the slow one by more than SELL_BAND.
#   - A per-asset stop-loss sells when the close falls STOP below the price
#     the position was bought at. A drawdown guard sells everything and stops
#     buying when total holdings fall GUARD below their peak.
#   - After a sell, the asset is not re-bought for COOLDOWN steps.
#   - It keeps its own ledger (BTC balance, positions, pending orders) so it
#     knows total holdings E, exactly as the replay defines them: a buy
#     decided on a line fills at that asset's next candle open, a sell the
#     same way; an order whose asset has no candle at the next step is
#     rejected. Prices are integers (pBTC); signals use exact integer sums,
#     no floats anywhere, so the bot is deterministic.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON object per line in, exactly
# one JSON decision out per line, flushed before the next line is read:
#   {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}
# N a whole number 20..100. Read lines until end of input, then exit.

import json
import sys

STEP_MS = 15 * 60_000
SCALE = 10 ** 12

# Strategy parameters (tuned lightly on the practice window, kept robust:
# bands wide enough that 15-minute noise does not trigger trades).
FAST = 8            # fast moving-average window, in closes
SLOW = 24           # slow moving-average window, in closes
BUY_BAND = 800      # buy when fast/slow - 1 > 0.8%  (parts per 100_000)
SELL_BAND = 1200    # sell when fast/slow - 1 < -1.2%
BUY_PCT = 30        # percent of total holdings spent per buy
STOP = 3000         # stop-loss: sell when close < buy price * (1 - 3%)
GUARD = 4000        # drawdown guard: sell all when E < peak * (1 - 4%)
GUARD_COOLDOWN = 24  # steps after a guard sell before buying resumes
COOLDOWN = 8        # steps after a sell before the asset may be bought again
FALLBACK_STEP = 180  # if no trade has filled by this step, buy 20% of the
FALLBACK_PCT = 20    # relatively strongest asset (the entry needs a trade)

HOLD = {"action": "hold"}


class Bot:
    def __init__(self):
        # Ledger, mirroring the replay's exact integer accounting.
        self.balance = 10 ** 12          # pBTC
        self.pos = {}                    # asset -> qty in 1e-12 units
        self.pending = {}                # asset -> (side, t, spend_or_qty)
        self.latest = {}                 # asset -> (open, close) ints of last line
        self.closes = {}                 # asset -> list of close ints
        self.buy_price = {}              # asset -> open price the position filled at
        self.cool_until = {}             # asset -> step index before which no buy
        self.peak = 10 ** 12             # peak total holdings (pBTC)
        self.step = -1                   # step index of the last line seen
        self.last_t = None
        self.fills = 0                   # filled orders (the entry needs >= 1)
        self.guard_until = -1            # step before which no buying (guard)

    # -- ledger helpers -------------------------------------------------
    def total_holdings(self):
        total = self.balance
        for asset, qty in self.pos.items():
            if qty:
                total += qty * self.latest[asset][1] // SCALE
        return total

    def settle_pending(self, asset, t, open_):
        """Settle this asset's pending order: it filled at this candle's
        open when this is the very next step, else it was rejected."""
        pend = self.pending.pop(asset, None)
        if pend is None:
            return
        side, pt, amount = pend
        if t != pt + STEP_MS:
            return  # no candle at the next step: rejected, nothing changed
        if side == "buy":
            qty = (amount * 9970 // 10000) * SCALE // open_ if open_ else 0
            if qty:
                self.balance -= amount
                self.pos[asset] = self.pos.get(asset, 0) + qty
                self.buy_price[asset] = open_
                self.fills += 1
        else:  # sell
            qty = min(amount, self.pos.get(asset, 0))
            if qty:
                self.balance += (qty * open_ // SCALE) * 9970 // 10000
                self.pos[asset] -= qty
                if not self.pos[asset]:
                    self.buy_price.pop(asset, None)
                self.fills += 1

    # -- decision -------------------------------------------------------
    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if self.last_t is None or t != self.last_t:
            self.step += 1
            self.last_t = t
        self.settle_pending(asset, t, o)
        self.latest[asset] = (o, k)
        hist = self.closes.setdefault(asset, [])
        hist.append(k)

        total = self.total_holdings()
        # Guard cooldown expired: re-baseline the peak from here.
        if self.guard_until >= 0 and self.step >= self.guard_until:
            self.guard_until = -1
            self.peak = total
        if total > self.peak:
            self.peak = total
        drawdown = (self.peak - total) * 100000 // self.peak if self.peak else 0
        held = self.pos.get(asset, 0) > 0
        pending = self.pending.get(asset)

        # Drawdown guard (latched): once tripped, sell every held position
        # as its line arrives and buy nothing until the cooldown ends.
        if drawdown > GUARD and self.guard_until < 0 and held and pending is None:
            self.guard_until = self.step + GUARD_COOLDOWN
            self.pending[asset] = ("sell", t, self.pos[asset])
            self.cool_until[asset] = self.step + COOLDOWN
            return {"action": "sell", "pct": 100}
        if self.guard_until >= 0 and held and pending is None:
            self.pending[asset] = ("sell", t, self.pos[asset])
            self.cool_until[asset] = self.step + COOLDOWN
            return {"action": "sell", "pct": 100}

        # Stop-loss on this asset's position.
        if held and pending is None and asset in self.buy_price:
            if k * 100000 < self.buy_price[asset] * (100000 - STOP):
                self.pending[asset] = ("sell", t, self.pos[asset])
                self.cool_until[asset] = self.step + COOLDOWN
                return {"action": "sell", "pct": 100}

        # Moving-average trend signal (needs a full slow window).
        ratio = self.ma_ratio(asset)
        if ratio is not None:
            if not held and pending is None and ratio > BUY_BAND \
                    and self.step >= self.cool_until.get(asset, -1) \
                    and self.guard_until < 0:
                spend = total * BUY_PCT // 100
                reserved = sum(a for s, _, a in self.pending.values() if s == "buy")
                if spend > 0 and spend <= self.balance - reserved:
                    self.pending[asset] = ("buy", t, spend)
                    return {"action": "buy", "pct": BUY_PCT}
            if held and pending is None and ratio < -SELL_BAND:
                self.pending[asset] = ("sell", t, self.pos[asset])
                self.cool_until[asset] = self.step + COOLDOWN
                return {"action": "sell", "pct": 100}

        # No-trade fallback: the entry needs at least one filled trade to
        # take a prize, so if none has filled by FALLBACK_STEP, buy 20% of
        # the relatively strongest asset (or, 24 steps later, whatever comes).
        if self.fills == 0 and pending is None and self.guard_until < 0 \
                and self.step >= FALLBACK_STEP:
            strongest = self.strongest_asset()
            if strongest is None and self.step >= FALLBACK_STEP + 24:
                strongest = asset
            if strongest == asset:
                spend = total * FALLBACK_PCT // 100
                reserved = sum(a for s, _, a in self.pending.values() if s == "buy")
                if spend > 0 and spend <= self.balance - reserved:
                    self.pending[asset] = ("buy", t, spend)
                    return {"action": "buy", "pct": FALLBACK_PCT}
        return HOLD

    def ma_ratio(self, asset):
        """fast/slow moving-average ratio minus 1, in parts per 100_000,
        or None when the asset has less than a slow window of closes."""
        hist = self.closes.get(asset, [])
        if len(hist) < SLOW:
            return None
        fast = sum(hist[-FAST:])
        slow = sum(hist[-SLOW:])
        if not slow:
            return None
        return (fast * SLOW * 100000 // (slow * FAST)) - 100000

    def strongest_asset(self):
        """The asset with the highest fast/slow ratio (ties broken in the
        fixed order ETH, SOL, RAY), or None when no asset has a ratio."""
        best = None
        best_ratio = None
        for asset in ("ETH", "SOL", "RAY"):
            r = self.ma_ratio(asset)
            if r is not None and (best_ratio is None or r > best_ratio):
                best, best_ratio = asset, r
        return best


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
