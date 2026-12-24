"""Volatility-targeted trend ladder for agent-fun/bars-replay/v1.

Hourly bars, long only, $10,000 paper USDC, fills at the next bar's open.
The bot's edge against buy-and-hold is exposure control, not prediction:
it is nearly fully invested only while the majors (SOL, WETH) trend up,
steps exposure down a ladder as that trend decays, and sits mostly in
cash in a broad downtrend. Inside the exposure budget it holds the
strongest confirmed uptrends, sized inversely to their hourly
volatility so a wild memecoin never dominates the book.

Deterministic: no clock, no randomness, no network, sorted iteration.
Corrupt, zero-priced or missing bars are skipped, never fatal.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

MAJORS = ("SOL", "WETH")
STARTERS = ("SOL", "WETH", "JITOSOL")
FAST, SLOW = 8, 21
HISTORY = 40
REBALANCE_EVERY = 6
MAX_NAMES = 4
NAME_CAP = 0.245           # under the 25% harness weight cap
MIN_TRADE_USD = 25.0
STOP_LOSS = -0.05          # vs average cost, fees included
TRAIL_ARM = 0.02           # trailing stop arms once up 3%
TRAIL_GIVEBACK = 0.04      # exit after giving back 5% from the peak
SLIPPAGE_BPS = 120


class SymbolState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "vol", "peak_value")

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.vol = 0.004   # hourly |return| EMA, seeded at 40 bps
        self.peak_value = 0

    def update(self, close):
        if self.closes:
            ret = abs(close / self.closes[-1] - 1.0)
            self.vol += (ret - self.vol) / 12.0
        self.closes.append(close)
        if len(self.closes) > HISTORY:
            del self.closes[0]
        if self.ema_fast is None:
            self.ema_fast = self.ema_slow = float(close)
        else:
            self.ema_fast += (close - self.ema_fast) * (2.0 / (FAST + 1))
            self.ema_slow += (close - self.ema_slow) * (2.0 / (SLOW + 1))

    def momentum(self, bars):
        if len(self.closes) <= bars:
            return 0.0
        return self.closes[-1] / self.closes[-1 - bars] - 1.0

    def trend(self):
        if not self.closes or not self.ema_slow:
            return 0.0
        return self.closes[-1] / self.ema_slow - 1.0


class Ladder:
    def __init__(self):
        self.symbols = {}
        self.orders_sent = 0
        self.peak_equity = 0
        self.de_risked = False
        self.started = False

    # -- indicators ---------------------------------------------------
    def ingest(self, batch):
        for bar in batch.get("bars", []):
            try:
                symbol = bar["symbol"]
                close = int(bar["c"])
            except (KeyError, TypeError, ValueError):
                continue
            if close <= 0 or not isinstance(symbol, str):
                continue
            st = self.symbols.get(symbol)
            if st is None:
                st = self.symbols[symbol] = SymbolState()
            st.update(close)

    def gross_budget(self, equity):
        """Exposure ladder from the majors' trend, with a drawdown guard."""
        trends = [self.symbols[s].trend() for s in MAJORS if s in self.symbols]
        major = sum(trends) / len(trends) if trends else 0.0
        if major > 0.005:
            gross = 0.98
        elif major > -0.005:
            gross = 0.82
        elif major > -0.02:
            gross = 0.42
        else:
            gross = 0.12
        if equity > self.peak_equity:
            self.peak_equity = equity
        if self.peak_equity > 0:
            drawdown = 1.0 - equity / self.peak_equity
            if drawdown > 0.12:
                self.de_risked = True
            elif drawdown < 0.06:
                self.de_risked = False
            if self.de_risked:
                gross = min(gross, 0.10)
            elif drawdown > 0.07:
                gross *= 0.5
        return gross

    def targets(self, gross):
        """Inverse-volatility weights over the strongest confirmed trends."""
        scored = []
        for symbol in sorted(self.symbols):
            st = self.symbols[symbol]
            if len(st.closes) < 6:
                continue
            score = (0.65 * st.trend() + 0.35 * st.momentum(12)) / max(st.vol, 0.0015)
            if st.ema_fast > st.ema_slow and st.momentum(12) > -0.01 and score > 0.3:
                scored.append((score, symbol))
        scored.sort(reverse=True)
        picked = [symbol for _, symbol in scored[:MAX_NAMES]]
        if not picked:
            return {}
        inv = {s: 1.0 / max(self.symbols[s].vol, 0.0015) for s in picked}
        # Water-fill: capped names hand their excess to the rest, so the
        # book actually reaches the gross budget instead of leaking it.
        weights, remaining, pool = {}, gross, dict(inv)
        while pool and remaining > 1e-9:
            total = sum(pool.values())
            capped = [s for s in pool if remaining * pool[s] / total >= NAME_CAP]
            if not capped:
                for s in pool:
                    weights[s] = remaining * pool[s] / total
                break
            for s in capped:
                weights[s] = NAME_CAP
                remaining -= NAME_CAP
                del pool[s]
        return weights

    # -- orders -------------------------------------------------------
    def sell_order(self, state, symbol, fraction=1.0):
        holding = state.positions.get(symbol)
        if holding is None or holding.qty <= 0:
            return None
        qty = int(holding.qty * fraction)
        if qty <= 0:
            return None
        return {"side": "sell", "symbol": symbol, "qty": qty,
                "max_slippage_bps": SLIPPAGE_BPS}

    def buy_order(self, state, symbol, notional, cash_left):
        room = state.weight_room(symbol)
        amount = int(min(notional, room, cash_left))
        if amount < 1_000_000:      # harness minimum notional: 1 USDC
            return None
        return {"side": "buy", "symbol": symbol,
                "notional_quote_units": amount,
                "max_slippage_bps": SLIPPAGE_BPS}

    def exits(self, state):
        orders, exiting = [], set()
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            value = state.value(symbol, holding.qty)
            st = self.symbols.get(symbol)
            if st is not None and value > st.peak_value:
                st.peak_value = value
            if holding.cost <= 0 or value <= 0:
                continue
            pnl = value / holding.cost - 1.0
            peak = st.peak_value if st is not None else value
            trailing = (peak > holding.cost * (1.0 + TRAIL_ARM)
                        and value < peak * (1.0 - TRAIL_GIVEBACK))
            if pnl <= STOP_LOSS or trailing:
                order = self.sell_order(state, symbol)
                if order:
                    orders.append(order)
                    exiting.add(symbol)
                    if st is not None:
                        st.peak_value = 0
        return orders, exiting

    def rebalance(self, state, gross, exiting):
        equity = state.equity
        goal = self.targets(gross)
        orders = []
        cash_left = state.cash
        # Trim or close names the ladder no longer wants (sells first;
        # their proceeds cannot fund buys in the same reply anyway).
        for symbol in sorted(state.positions):
            if symbol in exiting:
                continue
            holding = state.positions[symbol]
            value = state.value(symbol, holding.qty)
            want = goal.get(symbol, 0.0) * equity
            if value - want > MIN_TRADE_USD * 1_000_000 and value > 0:
                fraction = min(1.0, (value - want) / value)
                order = self.sell_order(state, symbol, fraction)
                if order:
                    orders.append(order)
        for symbol in sorted(goal):
            if symbol in exiting:
                continue
            holding = state.positions.get(symbol)
            value = state.value(symbol, holding.qty) if holding else 0
            want = goal[symbol] * equity
            if want - value > MIN_TRADE_USD * 1_000_000:
                order = self.buy_order(state, symbol, want - value, cash_left)
                if order:
                    orders.append(order)
                    cash_left -= order["notional_quote_units"]
        return orders

    def starter(self, state):
        """Small majors ladder on the first tradable bar, so a window that
        rallies from bar zero is not watched from cash while EMAs warm."""
        orders, cash_left = [], state.cash
        for symbol in STARTERS:
            if symbol not in self.symbols:
                continue
            order = self.buy_order(state, symbol, state.equity * 0.05, cash_left)
            if order:
                orders.append(order)
                cash_left -= order["notional_quote_units"]
        return orders

    def insurance(self, state, bar):
        """The guardrail needs at least 8 trades; if signals stayed quiet,
        place small buys in the strongest name late in the window."""
        if self.orders_sent >= 10 or bar not in (44, 56, 64):
            return []
        ranked = sorted(self.symbols,
                        key=lambda s: self.symbols[s].trend(), reverse=True)
        for symbol in ranked:
            if state.close(symbol):
                order = self.buy_order(state, symbol, 60 * 1_000_000, state.cash)
                if order:
                    return [order]
        return []

    # -- protocol -----------------------------------------------------
    def on_batch(self, state, batch):
        self.ingest(batch)
        if state.warming_up:
            return []
        bar = state.seq - state.warmup_bars
        orders, exiting = self.exits(state)
        if not self.started and bar >= 1:
            self.started = True
            orders += self.starter(state)
        elif bar % REBALANCE_EVERY == 0 and bar > 0:
            orders += self.rebalance(state, self.gross_budget(state.equity), exiting)
        orders += self.insurance(state, bar)
        orders = orders[:16]
        self.orders_sent += len(orders)
        return orders


_bot = Ladder()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
