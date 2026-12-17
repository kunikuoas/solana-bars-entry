"""Free Solana Hourly Bars Sprint: trend-filtered momentum rotation.

72 forward hourly bars over a small Solana universe, 10,000 USDC,
per-symbol weight cap, at least 8 trades, drawdown cap 25%, and a
prize only above the buy-and-hold baseline. The edge must come from
selection plus refusing to hold a falling tape:

- Every 6 bars, rank symbols by 24-bar return divided by recent
  hourly volatility, so a steady climb outranks one violent spike.
- A symbol qualifies only with a positive 12-bar return and price
  above its 24-bar mean (trend filter). Hold the top 3 qualifiers,
  each up to the weight cap; sell everything else first and buy on
  the next bar once proceeds have landed.
- No qualifiers means cash: cash loses to a rising buy-and-hold but
  wins a falling window outright, and the filter keeps the bot
  invested whenever anything is genuinely climbing.
- Slippage allowance 300 bps covers the modelled impact of a
  cap-sized trade in these pools without accepting a broken fill.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

REBALANCE_EVERY = 6
TOP_N = 3
MAX_SLIPPAGE_BPS = 300

history = {}
pending_buys = []
next_rebalance = 24


def closes(symbol):
    return [c for c in history.get(symbol, []) if c is not None]


def window_return(cs, span):
    if len(cs) <= span or cs[-1 - span] == 0:
        return None
    return cs[-1] / cs[-1 - span] - 1.0


def volatility(cs, span=24):
    recent = cs[-span - 1:]
    if len(recent) < 8:
        return None
    rets = [math.log(b / a) for a, b in zip(recent, recent[1:]) if a > 0 and b > 0]
    if len(rets) < 7:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var) if var > 0 else None


def on_batch(state, batch):
    global pending_buys, next_rebalance
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_bar"]
    orders = []

    # Buys queued by the last rebalance, now that sale proceeds landed.
    if pending_buys:
        cash = state.cash
        for symbol in pending_buys:
            if len(orders) >= max_orders:
                break
            room = state.weight_room(symbol)
            amount = min(room, cash)
            if amount <= 0:
                continue
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash -= amount
        pending_buys = []
        return orders

    if state.seq < next_rebalance:
        return []
    next_rebalance = state.seq + REBALANCE_EVERY

    scored = []
    for symbol in state.symbols:
        cs = closes(symbol)
        ret12 = window_return(cs, 12)
        ret24 = window_return(cs, 24)
        vol = volatility(cs)
        if ret12 is None or ret24 is None or vol is None:
            continue
        mean24 = sum(cs[-24:]) / 24
        if ret12 > 0 and cs[-1] > mean24:
            scored.append((ret24 / vol, symbol))
    scored.sort(reverse=True)
    target = [symbol for _, symbol in scored[:TOP_N]]

    for symbol, holding in list(state.positions.items()):
        if symbol not in target and len(orders) < max_orders:
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    pending_buys = [s for s in target if s not in state.positions]
    if not orders and pending_buys:
        # Nothing to sell: buy right away instead of waiting a bar.
        buys, pending_buys = pending_buys, []
        cash = state.cash
        for symbol in buys:
            if len(orders) >= max_orders:
                break
            amount = min(state.weight_room(symbol), cash)
            if amount > 0:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                cash -= amount
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
