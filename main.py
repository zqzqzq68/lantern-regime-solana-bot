"""Hourly Solana paper-trading bot for the bars-replay/v1 protocol.

Strategy outline (long only, no leverage, seven assets, hourly bars):
  * Cross-sectional momentum over several lookbacks, each return scaled by
    the asset's own hourly volatility so a calm asset and a wild memecoin
    are compared on equal footing.
  * A market-regime dial built from breadth (how many assets trend up) and
    the median asset's medium-term return sets total exposure between a
    defensive floor and near-full investment.
  * Position weights blend the momentum score with inverse volatility and
    are capped per asset, keeping the book diversified.
  * Rebalancing uses a no-trade band and a per-symbol cooldown so the
    10 bps fee plus 5 bps slippage is not paid for noise.
  * An equity drawdown guard scales exposure down in steps well before
    the 25 percent guardrail, and a broken-trend exit cuts assets whose
    medium-term momentum collapses.
  * The first tradable bar deploys a diversified starter book in the
    calmer assets instead of sitting in cash while history accumulates;
    the momentum engine then takes over as bars arrive.

Everything is deterministic: no clock, no environment, no randomness.
The wire protocol is spoken directly (one JSON object per line).
"""

import json
import math
import sys

# --------------------------------------------------------------------------
# Tunables.  Chosen as round, economically motivated values rather than
# fitted to any particular window: the final window does not exist yet.
# --------------------------------------------------------------------------
STARTER = {"SOL": 0.16, "JITOSOL": 0.14, "WETH": 0.13, "RAY": 0.12}
MAX_WEIGHT = 0.24            # harness cap is 0.25; keep a safety margin
MIN_ORDER_USD = 60.0         # harness minimum notional is 1 USDC
BAND = 0.05                  # rebalance only past 5% of equity drift
REBALANCE_EVERY = 4          # bars between routine rebalances
COOLDOWN = 6                 # bars before re-trading the same symbol
SLIPPAGE_BPS = 300           # tolerate the next open moving up to 3%
TOP_N = 4                    # hold at most four momentum names
LOOKBACKS = ((3, 0.30), (6, 0.30), (12, 0.25), (24, 0.15))


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def median(values):
    s = sorted(values)
    n = len(s)
    if n == 0:
        return 0.0
    mid = n // 2
    return s[mid] if n % 2 else 0.5 * (s[mid - 1] + s[mid])


def ema_series(closes, span):
    """Exponential moving average of the whole close history, last value."""
    if not closes:
        return 0.0
    k = 2.0 / (span + 1.0)
    acc = closes[0]
    for price in closes[1:]:
        acc += k * (price - acc)
    return acc


def hourly_volatility(closes):
    """Stdev of hourly log returns over the recent past, floored."""
    rets = []
    for prev, cur in zip(closes[-25:], closes[-24:]):
        if prev > 0 and cur > 0:
            rets.append(math.log(cur / prev))
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return clamp(math.sqrt(var), 0.0015, 0.08)


def horizon_return(closes, bars):
    """Log return over the last `bars` bars, or None without history."""
    if len(closes) <= bars:
        return None
    start = closes[-1 - bars]
    if start <= 0:
        return None
    return math.log(closes[-1] / start)


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.unit = 10 ** self.quote_scale
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {name: [] for name in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.peak_equity = self.equity
        self.seq = -1
        self.first_tradable = None
        self.orders_sent = 0
        self.last_trade_seq = {}
        self.next_id = 1

    # -- account helpers ----------------------------------------------------
    def price(self, symbol):
        bar = self.latest.get(symbol)
        return None if bar is None else int(bar["c"])

    def position_value(self, symbol):
        """Current value of the holding in quote units (integer math)."""
        held = self.positions.get(symbol)
        price = self.price(symbol)
        if not held or price is None:
            return 0
        info = self.symbols[symbol]
        scale = self.quote_scale - int(info["qty_scale"]) - int(info["price_scale"])
        raw = held[0] * price
        return raw * 10 ** scale if scale >= 0 else raw // 10 ** (-scale)

    def apply_batch(self, batch):
        self.seq = int(batch["seq"])
        for bar in batch["bars"]:
            name = bar["symbol"]
            if name in self.symbols:
                self.latest[name] = bar
                self.closes[name].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        if self.equity > self.peak_equity:
            self.peak_equity = self.equity
        if self.first_tradable is None and self.seq >= self.warmup:
            self.first_tradable = self.seq

    # -- signal construction --------------------------------------------------
    def asset_signal(self, symbol):
        """Volatility-scaled momentum score plus diagnostics for one asset."""
        closes = self.closes[symbol]
        vol = hourly_volatility(closes)
        score = 0.0
        weight_used = 0.0
        for bars, weight in LOOKBACKS:
            ret = horizon_return(closes, bars)
            if ret is None:
                continue
            score += weight * ret / (vol * math.sqrt(bars))
            weight_used += weight
        if weight_used > 0:
            score /= weight_used
        # Trend confirmation: fast EMA above slow EMA, scaled by volatility.
        if len(closes) >= 8:
            fast = ema_series(closes, 6)
            slow = ema_series(closes, 18)
            if slow > 0:
                score += 0.35 * math.log(fast / slow) / (vol * 3.0)
        # Do not chase a one-bar spike: an extreme last hour usually
        # mean-reverts before the next open fills us.
        last = horizon_return(closes, 1)
        if last is not None and last > 2.5 * vol:
            score -= 0.5 * (last / vol - 2.5)
        med = horizon_return(closes, 12)
        if med is None:
            med = horizon_return(closes, 6)
        return {"score": score, "vol": vol, "med": med if med is not None else 0.0}

    def target_weights(self):
        """Desired portfolio weights (fractions of equity) for this bar."""
        signals = {name: self.asset_signal(name) for name in self.symbols
                   if len(self.closes[name]) >= 4}
        if not signals:
            return dict(STARTER)
        med_ret = median([s["med"] for s in signals.values()])
        breadth = sum(1 for s in signals.values() if s["score"] > 0) / len(signals)
        # Regime dial: broad, rising markets earn near-full exposure;
        # broad declines cut exposure toward the defensive floor, which
        # is how the book can beat buy-and-hold in a falling window
        # while still participating in a rising one.
        exposure = 0.45 + 0.45 * breadth + clamp(med_ret * 4.0, -0.25, 0.20)
        exposure = clamp(exposure, 0.22, 0.95)
        # Drawdown guard, stepped well ahead of the 25% guardrail.
        drawdown = 1.0 - self.equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown > 0.15:
            exposure *= 0.25
        elif drawdown > 0.10:
            exposure *= 0.45
        elif drawdown > 0.06:
            exposure *= 0.65
        ranked = sorted(signals.items(), key=lambda kv: kv[1]["score"],
                        reverse=True)
        chosen = [(name, s) for name, s in ranked[:TOP_N] if s["score"] > -0.15]
        if not chosen:
            chosen = ranked[:2]
            exposure = min(exposure, 0.30)
        raw = {}
        for name, sig in chosen:
            conviction = math.exp(clamp(sig["score"], -1.5, 1.5))
            calm = clamp(0.01 / sig["vol"], 0.45, 1.6)
            raw[name] = conviction * calm
        total = sum(raw.values())
        weights = {name: exposure * w / total for name, w in raw.items()}
        # Enforce the per-asset cap, handing the overflow to the others.
        for _ in range(4):
            over = {n: w - MAX_WEIGHT for n, w in weights.items()
                    if w > MAX_WEIGHT}
            if not over:
                break
            room = {n: MAX_WEIGHT - w for n, w in weights.items()
                    if w < MAX_WEIGHT}
            excess = sum(over.values())
            for name in over:
                weights[name] = MAX_WEIGHT
            room_total = sum(room.values())
            if room_total <= 0:
                break
            for name, space in room.items():
                weights[name] += min(space, excess * space / room_total)
        return weights

    # -- order generation -----------------------------------------------------
    def make_order(self, side, symbol, amount):
        order = {"side": side, "client_id": "o%d" % self.next_id,
                 "symbol": symbol, "max_slippage_bps": SLIPPAGE_BPS}
        self.next_id += 1
        if side == "buy":
            order["notional_quote_units"] = str(amount)
        else:
            order["qty"] = str(amount)
        self.orders_sent += 1
        self.last_trade_seq[symbol] = self.seq
        return order

    def decide(self):
        if self.seq < self.warmup or self.equity <= 0:
            return []
        age = self.seq - (self.first_tradable or 0)
        starter_bar = age == 0 and not self.positions
        # Routine rebalances run every other bar; a broken trend in a
        # held name is allowed to force an off-cycle exit.
        routine = starter_bar or age % REBALANCE_EVERY == 0
        targets = self.target_weights()
        min_order = int(MIN_ORDER_USD * self.unit)
        band = BAND
        # Guardrail insurance: at least eight trades must happen.  The
        # starter book plus routine rebalances normally clears that
        # easily; if a quiet window has not, tighten the band late on.
        if self.orders_sent < 10 and age >= 36:
            band = 0.012
            routine = True
        orders = []
        cash_left = int(self.cash * 0.985)
        names = sorted(set(targets) | set(self.positions))
        # Sells first in the list (their proceeds cannot fund same-bar
        # buys, which the cash accounting below respects).
        for symbol in names:
            held_qty = self.positions.get(symbol, (0, 0))[0]
            if held_qty <= 0:
                continue
            value = self.position_value(symbol)
            target_value = targets.get(symbol, 0.0) * self.equity
            excess = value - target_value
            broken = (targets.get(symbol, 0.0) == 0.0
                      and self.asset_signal(symbol)["score"] < -0.8)
            if not routine and not broken:
                continue
            if excess < max(min_order, band * self.equity) and not broken:
                continue
            rested = self.seq - self.last_trade_seq.get(symbol, -99) >= COOLDOWN
            if not rested and not broken:
                continue
            if value <= 0:
                continue
            if broken or target_value < min_order:
                sell_qty = held_qty
            else:
                sell_qty = int(held_qty * excess / value)
            if sell_qty > 0:
                orders.append(self.make_order("sell", symbol, sell_qty))
        for symbol in names:
            target_value = targets.get(symbol, 0.0) * self.equity
            value = self.position_value(symbol)
            deficit = target_value - value
            if deficit < max(min_order, band * self.equity):
                continue
            if not routine:
                continue
            cooled = self.seq - self.last_trade_seq.get(symbol, -99) >= COOLDOWN
            if not cooled and not starter_bar:
                continue
            spend = int(min(deficit, cash_left,
                            MAX_WEIGHT * self.equity - value))
            if spend < min_order:
                continue
            cash_left -= spend
            orders.append(self.make_order("buy", symbol, spend))
        return orders[:16]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            bot.apply_batch(msg)
            reply = {"type": "reply", "seq": int(msg["seq"]),
                     "orders": bot.decide()}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
