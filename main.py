"""Selective-momentum bot for the pump.fun 6h paper replay (agent-fun/replay/v2).

Idea, in one paragraph: most fresh pump.fun curves are bundled launches that get
dumped within seconds, and the ~1.25%-per-side curve fee plus a fixed tx fee
punishes frequent small trades. So this bot ignores a coin until it is a few
minutes old and its recent tape proves real, broad buy pressure: net SOL flowing
in over a short window, several distinct buyers, inflow not collapsing in the
newer half — and then buys the pullback inside that strength (price back to
82-94% of the window high, still at or above the window start) rather than
chasing the high itself, which mostly provides exit liquidity to earlier
buyers. The first buy is small; size is added only into continued strength
(price holding, net flow still positive), each order inside the
1%-of-real-reserve cap. Positions leave whole on a stop against cost, a
take-profit, a trailing stop from the best liquidation value, a drained
reserve, or a time limit. A pacing fallback opens tiny
probe round trips on liquid curves only if completed round trips lag the pace
needed for the 20-coin guardrail, so selectivity never forfeits eligibility.

Deterministic: no clock, no randomness, no I/O; every iteration follows the
batch stream's insertion order or an explicit sort.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal -----------------------------------------------------------
MIN_AGE_SLOTS = 500            # ~3-4 minutes: skip the bundled-launch phase
WINDOW_SLOTS = 40              # tape window the signal is measured over
MIN_NET_INFLOW = 15 * SOL // 10        # 1.50 SOL net buys in the window
MIN_BUY_TRADES = 5
MIN_DISTINCT_BUYERS = 7
MIN_PRICE_UP = 0.00            # still at/above the window start: an uptrend
MAX_PRICE_UP = 0.80            # already ran too far inside one window: skip
# Buy the dip inside strength, not the high itself: chasing a fresh window
# high after a fast run mostly provides exit liquidity to earlier buyers
# (2-slot latency plus ~1.25% fees per side), so entry requires price to
# have pulled back into this band below the window high while net inflow
# over the window is still positive.
DIP_HIGH_MIN = 0.82            # price at least this share of the window high
DIP_HIGH_MAX = 0.94            # ... and at most this share
MIN_REAL_RESERVE = 3 * SOL     # cap then allows a >= 0.03 SOL first buy
MAX_REAL_RESERVE = 40 * SOL    # late-stage curves have little curve left
MAX_ENTRIES_PER_COIN = 1
COOLDOWN_SLOTS = 400

# --- sizing -----------------------------------------------------------------
# Dev-window lesson: every shipped baseline loses money there, and the ones
# that lose least do so with small stakes spread over many coins. Position
# size is therefore kept small; the trailing stop, not size, keeps the upside.
FIRST_BUY = 3 * SOL // 100             # 0.03 SOL probe into a fresh signal
ADD_BUY = 5 * SOL // 100               # 0.05 SOL per add into strength
MAX_POSITION_COST = 25 * SOL // 100    # 0.25 SOL total per coin
MAX_TOTAL_EXPOSURE = SOL               # 1 SOL across all positions at once
MIN_ORDER = 15 * SOL // 1000           # 0.015 SOL: below this fees dominate
ADD_GAP_SLOTS = 25
BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 10_000

# --- exits ------------------------------------------------------------------
STOP_LOSS_RATIO = 0.90         # liquidation value / cost
TAKE_PROFIT_RATIO = 1.15       # bank a fast bounce; do not wait for round two
TRAIL_ARM_RATIO = 1.06         # trailing stop arms once up this much
TRAIL_GIVEBACK = 0.20          # exit on a 20% fall from the best value
MAX_HOLD_SLOTS = 900           # ~6 minutes
MIN_LIQUID_RESERVE = SOL // 2  # reserve drained under 0.5 SOL: leave

# --- guardrail pacing -------------------------------------------------------
ROUND_TRIP_TARGET = 24         # guardrail needs 20 coins; keep a margin
ROUND_TRIP_MIN_BUY = SOL // 100        # 0.01 SOL
PROBE_BUY = 12 * SOL // 1000           # 0.012 SOL probe round trip
PROBE_MIN_RESERVE = 15 * SOL // 10     # cap then allows the probe
PACE_FULL_SECONDS = 4 * 3600   # be on target pace by hour four of six
ENTRY_CUTOFF_SECONDS = 55 * 360        # no new entries in the last half hour
FLATTEN_SECONDS = 20700                # sell everything at 5h45m

CURVE_FEE_KEEP = 0.9875        # 1 - (95 + 30) bps, for value estimates


class Coin:
    """Per-mint memory: a short trade tape plus entry bookkeeping."""

    __slots__ = ("created_slot", "tape", "entries", "last_exit_slot")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.tape = deque()    # (slot, is_buy, sol_lamports, user, price)
        self.entries = 0
        self.last_exit_slot = -10**9


class Held:
    """One open (or opening) position this bot decided to take."""

    __slots__ = ("opened_slot", "spent", "best_value", "last_add_slot",
                 "last_add_price", "exiting", "probe")

    def __init__(self, opened_slot, spent, price, probe):
        self.opened_slot = opened_slot
        self.spent = spent
        self.best_value = 0.0
        self.last_add_slot = opened_slot
        self.last_add_price = price
        self.exiting = False
        self.probe = probe


coins = {}          # mint -> Coin, insertion ordered
held = {}           # mint -> Held
bought_big = set()  # mints with a filled buy >= 0.01 SOL
round_tripped = set()
first_block_time = None
last_block_time = None


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def liquidation_value(curve, token_amount, tx_fee):
    """Lamports a full sell would roughly return, curve fee and tx fee taken off."""
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0 or token_amount <= 0:
        return 0.0
    gross = vq * token_amount / (vt + token_amount)
    return max(0.0, gross * CURVE_FEE_KEEP - tx_fee)


def window_stats(coin, now_slot):
    """(net inflow, buy trades, distinct buyers, start price, high, newer net, older net)."""
    cutoff = now_slot - WINDOW_SLOTS
    while coin.tape and coin.tape[0][0] < cutoff - WINDOW_SLOTS:
        coin.tape.popleft()
    net = 0
    buys = 0
    buyers = set()
    start_price = None
    high = 0.0
    newer = 0
    older = 0
    mid = now_slot - WINDOW_SLOTS // 2
    for slot, is_buy, sol, user, price in coin.tape:
        if slot < cutoff:
            continue
        if start_price is None:
            start_price = price
        if price > high:
            high = price
        signed = sol if is_buy else -sol
        net += signed
        if slot >= mid:
            newer += signed
        else:
            older += signed
        if is_buy:
            buys += 1
            buyers.add(user)
    return net, buys, len(buyers), start_price, high, newer, older


def signal_ok(coin, curve, now_slot):
    if coin.created_slot is None or now_slot - coin.created_slot < MIN_AGE_SLOTS:
        return False
    if not (MIN_REAL_RESERVE <= curve.real_quote_reserves <= MAX_REAL_RESERVE):
        return False
    net, buys, buyers, start_price, high, newer, older = window_stats(coin, now_slot)
    if net < MIN_NET_INFLOW or buys < MIN_BUY_TRADES or buyers < MIN_DISTINCT_BUYERS:
        return False
    price = price_of(curve)
    if price <= 0 or not start_price or high <= 0:
        return False
    up = price / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if not (DIP_HIGH_MIN * high <= price <= DIP_HIGH_MAX * high):
        return False
    # Inflow must not be collapsing: the newer half keeps at least half the
    # older half's pace (or the older half was not positive at all).
    if older > 0 and newer < older // 2:
        return False
    return True


def on_batch(state, batch):
    global first_block_time, last_block_time
    now = state.slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- ingest events: tapes, creations, block time -----------------------
    traded = []        # mints that traded this batch, first-seen order
    traded_seen = set()
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_block_time is None:
                first_block_time = bt
            if last_block_time is None or bt > last_block_time:
                last_block_time = bt
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(e["slot"])
        elif kind == "TradeEvent":
            coin = coins.get(mint)
            if coin is None:
                curve0 = state.curves.get(mint)
                created = curve0.created_slot if curve0 is not None else None
                coin = coins[mint] = Coin(created)
            vt = int(e["virtual_token_reserves"])
            vq = int(e["virtual_quote_reserves"])
            price = vq / vt if vt > 0 else 0.0
            coin.tape.append((e["slot"], bool(e["is_buy"]),
                              int(e["sol_amount"]), e["user"], price))
            if mint not in traded_seen:
                traded_seen.add(mint)
                traded.append(mint)

    # --- ingest fills: round-trip bookkeeping, exit cleanup ----------------
    for f in batch["fills"]:
        if f["status"] != "filled" or f["client_id"].startswith("_"):
            continue
        if f["side"] == "buy" and int(f["quote_lamports"]) >= ROUND_TRIP_MIN_BUY:
            bought_big.add(f["mint"])
        elif f["side"] == "sell" and f["mint"] in bought_big:
            round_tripped.add(f["mint"])

    elapsed = 0
    if first_block_time is not None and last_block_time is not None:
        elapsed = max(0, last_block_time - first_block_time)

    pending_buy = set()
    pending_sell = set()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buy.add(p.order["mint"])
        else:
            pending_sell.add(p.order["mint"])

    # Drop bookkeeping for positions that are gone and have nothing in flight.
    for mint in list(held):
        if mint not in state.positions and mint not in pending_buy \
                and mint not in pending_sell:
            coin = coins.get(mint)
            if coin is not None and not held[mint].probe:
                coin.last_exit_slot = now
            del held[mint]

    free = state.free_cash_lamports()
    room = caps["max_open_positions"] - state.committed_position_count()
    exposure = sum(h.spent for h in held.values())

    def try_buy(mint, amount, probe):
        nonlocal free, room, exposure
        if len(orders) >= caps["max_orders_per_batch"] or room <= 0:
            return False
        # Probes are deliberately smaller than a real order: their job is the
        # guardrail round trip, and 0.012 SOL still clears the 0.01 minimum.
        floor = PROBE_BUY if probe else MIN_ORDER
        if amount < floor or free < amount + tx:
            return False
        if exposure + amount > MAX_TOTAL_EXPOSURE:
            return False
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        room -= 1
        exposure += amount
        curve = state.curves.get(mint)
        held[mint] = Held(now, amount, price_of(curve) if curve else 0.0, probe)
        return True

    # --- exits first: they free slots and cash ------------------------------
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None or mint in pending_sell or h.exiting:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        value = liquidation_value(curve, pos.token_amount, tx)
        if value > h.best_value:
            h.best_value = value
        cost = max(1, pos.cost_lamports)
        leave = False
        if h.probe:
            leave = True                      # probe: sell as soon as it lands
        elif elapsed >= FLATTEN_SECONDS:
            leave = True
        elif curve.real_quote_reserves < MIN_LIQUID_RESERVE:
            leave = True
        elif value <= STOP_LOSS_RATIO * cost:
            leave = True
        elif value >= TAKE_PROFIT_RATIO * cost:
            leave = True
        elif h.best_value >= TRAIL_ARM_RATIO * cost \
                and value <= (1.0 - TRAIL_GIVEBACK) * h.best_value:
            leave = True
        elif now - h.opened_slot >= MAX_HOLD_SLOTS and value < 1.30 * cost:
            leave = True
        if leave and len(orders) < caps["max_orders_per_batch"]:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            h.exiting = True

    if elapsed >= ENTRY_CUTOFF_SECONDS:
        return orders

    # --- adds into strength --------------------------------------------------
    for mint in traded:
        h = held.get(mint)
        if h is None or h.probe or h.exiting or mint in pending_buy:
            continue
        if mint not in state.positions:
            continue
        if now - h.last_add_slot < ADD_GAP_SLOTS or h.spent >= MAX_POSITION_COST:
            continue
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.complete or coin is None:
            continue
        price = price_of(curve)
        if price <= 0 or price < 0.99 * h.last_add_price:
            continue
        net = window_stats(coin, now)[0]
        if net <= 0:
            continue
        amount = min(state.max_buy_lamports(mint), ADD_BUY,
                     MAX_POSITION_COST - h.spent)
        if amount < MIN_ORDER or len(orders) >= caps["max_orders_per_batch"]:
            continue
        if free < amount + tx or exposure + amount > MAX_TOTAL_EXPOSURE:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        exposure += amount
        h.spent += amount
        h.last_add_slot = now
        h.last_add_price = price

    # --- fresh entries --------------------------------------------------------
    for mint in traded:
        if mint in held or mint in pending_buy or mint in state.positions:
            continue
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        if coin.entries >= MAX_ENTRIES_PER_COIN:
            continue
        if now - coin.last_exit_slot < COOLDOWN_SLOTS:
            continue
        if not signal_ok(coin, curve, now):
            continue
        amount = min(state.max_buy_lamports(mint), FIRST_BUY)
        if try_buy(mint, amount, probe=False):
            coin.entries += 1

    # --- guardrail pacing probes ----------------------------------------------
    done_or_open = len(round_tripped | {m for m in held if not held[m].exiting}
                       | bought_big)
    pace = ROUND_TRIP_TARGET * min(1.0, elapsed / PACE_FULL_SECONDS) \
        if elapsed > 0 else 0.0
    probe_open = any(h.probe for h in held.values())
    if not probe_open and done_or_open < pace:
        best = None
        for mint in traded:
            if mint in held or mint in pending_buy or mint in state.positions:
                continue
            if mint in round_tripped or mint in bought_big:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if curve.real_quote_reserves < PROBE_MIN_RESERVE:
                continue
            if state.max_buy_lamports(mint) < PROBE_BUY:
                continue
            key = (curve.real_quote_reserves, mint)
            if best is None or key > best[0]:
                best = (key, mint)
        if best is not None:
            try_buy(best[1], PROBE_BUY, probe=True)

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
