#!/usr/bin/env python3
"""Clean Pump.fun 6H paper trading benchmark bot (Dec 24).

A patient variant: it waits for a launch to prove itself
with sustained net buying from many wallets and a real
reserve build, then rides with a trailing exit instead of
a fixed target. Small fixed stakes, hard stop, no
averaging down, no clock or random reads. Paper only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
STAKE = LAMPORTS // 20            # 0.05 SOL
MIN_BUY = LAMPORTS // 200
STOP = 0.6
TRAIL = 0.72                      # exit 28% below the peak value
ARM_AT = 1.6                      # trailing arms after +60%
MAX_AGE = 1800                    # batches
WINDOW = 40
NEED_FLOW = LAMPORTS * 3 // 4     # 0.75 SOL net flow in window
NEED_BUYERS = 8
NEED_RESERVE = LAMPORTS * 2       # real SOL reserve at least 2

history = {}
wallets = {}
born_price = {}
peak_value = {}
bought_at = {}
tried = set()


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def absorb(batch):
    seen = []
    for event in batch["events"]:
        mint = event["mint"]
        if event["event"] == "CreateEvent":
            history.setdefault(mint, deque(maxlen=WINDOW))
            wallets.setdefault(mint, set())
        elif event["event"] == "TradeEvent":
            amount = int(event["sol_amount"])
            if event["is_buy"]:
                wallets.setdefault(mint, set()).add(event["user"])
            else:
                amount = -amount
            history.setdefault(mint, deque(maxlen=WINDOW)).append(amount)
            seen.append(mint)
    return seen


def flow_of(mint):
    return sum(history.get(mint, ()))


def sells(state, batch):
    out = []
    for mint, holding in list(state.positions.items()):
        price = curve_price(state.curves.get(mint))
        if price is None or holding.token_amount <= 0:
            continue
        value = price * holding.token_amount
        peak_value[mint] = max(peak_value.get(mint, value), value)
        cost = holding.cost_lamports
        age = batch["seq"] - bought_at.get(mint, batch["seq"])
        leave = (
            value <= cost * STOP
            or age >= MAX_AGE
            or (peak_value[mint] >= cost * ARM_AT
                and value <= peak_value[mint] * TRAIL)
            or flow_of(mint) < -LAMPORTS // 2
        )
        if leave:
            out.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": 3000,
                "client_id": f"exit-{batch['seq']}-{len(out)}",
            })
            peak_value.pop(mint, None)
            bought_at.pop(mint, None)
    return out


def buys(state, batch, seen, room):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots = min(caps["max_open_positions"], 10)
    slots -= state.committed_position_count()
    out = []
    for mint in sorted(set(seen), key=lambda m: -flow_of(m)):
        if len(out) >= room or slots <= 0:
            break
        if mint in tried or mint in state.positions:
            continue
        curve = state.curves.get(mint)
        price = curve_price(curve)
        if curve is None or curve.complete or price is None:
            continue
        if mint not in born_price:
            born_price[mint] = price
            continue
        if flow_of(mint) < NEED_FLOW:
            continue
        if len(wallets.get(mint, ())) < NEED_BUYERS:
            continue
        if curve.real_quote_reserves < NEED_RESERVE:
            continue
        lift = price / born_price[mint] if born_price[mint] > 0 else 1.0
        if lift < 1.3 or lift > 5.0:
            continue
        amount = min(state.max_buy_lamports(mint), STAKE)
        if amount < MIN_BUY or free < amount + tx:
            continue
        tried.add(mint)
        bought_at[mint] = batch["seq"]
        out.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": 2500,
            "client_id": f"enter-{batch['seq']}-{len(out)}",
        })
        free -= amount + tx
        slots -= 1
    return out


def on_batch(state, batch):
    seen = absorb(batch)
    exits = sells(state, batch)
    room = state.hello["caps"]["max_orders_per_batch"] - len(exits)
    return exits + buys(state, batch, seen, max(0, room))


if __name__ == "__main__":
    makefun_bot.run(on_batch)

# Second revision Dec 25: reserve build added as a fourth
# gate beside flow, wallets and lift; trailing exit arms
# only after a real gain so noise cannot shake the ride.
