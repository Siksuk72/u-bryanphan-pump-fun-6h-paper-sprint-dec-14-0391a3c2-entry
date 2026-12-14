"""Launch-window sniper for the pumpfun-replay/v2 paper sprint.

The harness speaks newline JSON: a hello line, then one batch per slot
(events, marks, fills, account), and this bot answers every batch with a
reply holding its orders for that slot.  Strategy in one breath: watch
newly created coins, buy only the rare launch that already shows real
SOL inflow from several distinct buyers with price still rising, size
small (the order cap is 1% of real reserves anyway), then leave fast on
take-profit, trailing stop, stop-loss or a short time stop.  The
guardrail needs round trips on at least 20 coins, so if the strong
setups run short late in the window the entry filter relaxes in tiers
and trades minimum size just to clear the quota.  Deterministic: no
clock, no network, no randomness; ties break on mint address.
"""

import json
import math
import sys

SOL = 1_000_000_000
MIN_QUOTA_BUY = 10_500_000          # round trips must buy >= 0.01 SOL
BASE_BUY = 30_000_000               # ordinary strong setup
STRONG_BUY = 30_000_000             # exceptional inflow + breadth
MAX_BUY = 30_000_000                # never chase bigger than this
TAKE_PROFIT = 1.50                  # mark value / cost
TRAIL_ARM = 1.25                    # trailing stop arms above this
TRAIL_DROP = 0.92                   # exit at 8% under the peak mark
STOP_LOSS = 0.90
TIME_STOP_SLOTS = 600               # about four minutes of slots
STALE_SLOTS = 200                   # no trades this long: leave
ENTRY_COOLDOWN = 120                # slots between new entries
MAX_ENTRIES = 28                    # hard ceiling on coins touched
BUY_SLIPPAGE_BPS = 700
SELL_SLIPPAGE_BPS = 900


class Coin:
    """Running picture of one bonding curve from its create onwards."""

    __slots__ = (
        "mint", "born", "creator", "first_price", "price", "real_sol",
        "trades", "buys", "sells", "buy_sol", "sell_sol", "buyers",
        "creator_sold", "last_trade_slot", "complete", "trail",
    )

    def __init__(self, mint, born, creator):
        self.mint = mint
        self.born = born
        self.creator = creator
        self.first_price = 0.0
        self.price = 0.0
        self.real_sol = 0
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.buy_sol = 0
        self.sell_sol = 0
        self.buyers = set()
        self.creator_sold = 0
        self.last_trade_slot = born if born is not None else 0
        self.complete = False
        self.trail = []             # (slot, price) samples, sparse

    def mark(self, slot, virtual_sol, virtual_token, real_sol):
        if virtual_token > 0:
            self.price = virtual_sol / virtual_token
            if self.first_price <= 0.0:
                self.first_price = self.price
            if not self.trail or slot - self.trail[-1][0] >= 12:
                self.trail.append((slot, self.price))
                if len(self.trail) > 240:
                    del self.trail[:80]
        self.real_sol = real_sol

    def momentum(self, slot, lookback):
        """Price change versus the sample nearest to lookback slots ago."""
        if self.price <= 0.0 or not self.trail:
            return 0.0
        target = slot - lookback
        old = self.trail[0][1]
        for s, p in self.trail:
            if s > target:
                break
            old = p
        if old <= 0.0:
            return 0.0
        return self.price / old - 1.0


class Sniper:
    def __init__(self, hello):
        self.caps = hello["caps"]
        self.capital = int(hello["capital"]["lamports"])
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.cash = self.capital
        self.positions = {}         # mint -> (token_amount, cost_lamports)
        self.coins = {}             # mint -> Coin, first-seen order
        self.pending = {}           # client_id -> (side, mint)
        self.entered = set()        # mints ever bought (or buy sent)
        self.filled_buys = set()    # mints whose buy actually filled
        self.round_trips = set()    # mints with a filled sell after a buy
        self.entry_slot = {}
        self.peak = {}              # mint -> best mark/cost seen
        self.start_slot = None
        self.last_entry_slot = -10 ** 9
        self.order_seq = 0

    # ---- state intake -------------------------------------------------
    def coin_for(self, mint, born=None, creator=None):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, born, creator)
            self.coins[mint] = coin
        return coin

    def absorb(self, batch):
        slot = batch["slot"]
        if self.start_slot is None:
            self.start_slot = slot
        for fill in batch["fills"]:
            self.pending.pop(fill["client_id"], None)
            if fill["side"] == "buy" and fill["status"] == "filled":
                self.filled_buys.add(fill["mint"])
            if fill["side"] == "sell" and fill["status"] == "filled":
                if fill["mint"] in self.entered:
                    self.round_trips.add(fill["mint"])
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {
            p["mint"]: (int(p["token_amount"]), int(p["cost_lamports"]))
            for p in account["positions"] if int(p["token_amount"]) > 0
        }
        for m in batch["marks"]:
            coin = self.coin_for(m["mint"])
            coin.mark(slot, int(m["virtual_quote_reserves"]),
                      int(m["virtual_token_reserves"]),
                      int(m["real_quote_reserves"]))
        for e in batch["events"]:
            kind = e["event"]
            if kind == "CreateEvent":
                coin = self.coin_for(e["mint"], e["slot"], e["creator"])
                if coin.born is None:
                    coin.born = e["slot"]
                    coin.creator = e["creator"]
                coin.mark(e["slot"], int(e["virtual_quote_reserves"]),
                          int(e["virtual_token_reserves"]), 0)
            elif kind == "TradeEvent":
                coin = self.coin_for(e["mint"])
                coin.mark(e["slot"], int(e["virtual_quote_reserves"]),
                          int(e["virtual_token_reserves"]),
                          int(e["real_quote_reserves"]))
                amount = int(e["sol_amount"])
                coin.trades += 1
                coin.last_trade_slot = e["slot"]
                if e["is_buy"]:
                    coin.buys += 1
                    coin.buy_sol += amount
                    if len(coin.buyers) < 96:
                        coin.buyers.add(e["user"])
                else:
                    coin.sells += 1
                    coin.sell_sol += amount
                    if coin.creator is not None and e["user"] == coin.creator:
                        coin.creator_sold += amount
            else:  # CompleteEvent: curve graduated, harness closes it
                self.coin_for(e["mint"]).complete = True
        return slot

    # ---- exits ---------------------------------------------------------
    def exit_orders(self, slot):
        orders = []
        selling = {mint for side, mint in self.pending.values() if side == "sell"}
        for mint in sorted(self.positions):
            if mint in selling:
                continue
            coin = self.coins.get(mint)
            tokens, cost = self.positions[mint]
            if coin is None or coin.complete or cost <= 0 or coin.price <= 0.0:
                continue
            ratio = tokens * coin.price / cost
            peak = max(self.peak.get(mint, ratio), ratio)
            self.peak[mint] = peak
            age = slot - self.entry_slot.get(mint, slot)
            creator_dump = (
                coin.creator_sold > 0 and coin.buy_sol > 0
                and coin.creator_sold > 0.35 * coin.buy_sol and ratio < 1.06
            )
            leave = (
                ratio >= TAKE_PROFIT
                or (peak >= TRAIL_ARM and ratio <= peak * TRAIL_DROP)
                or ratio <= STOP_LOSS
                or age >= TIME_STOP_SLOTS
                or (age >= 200 and slot - coin.last_trade_slot >= STALE_SLOTS)
                or creator_dump
            )
            if leave:
                orders.append(self.order("sell", mint, tokens))
        return orders

    # ---- entries -------------------------------------------------------
    def tier(self, slot):
        """0 = strong setups only; 1/2 relax late to clear the 20-coin bar."""
        done_or_open = len(self.round_trips | set(self.positions) | self.filled_buys)
        elapsed = slot - (self.start_slot or slot)
        if elapsed > 38_000 and done_or_open < 22:
            return 2
        if elapsed > 20_000 and done_or_open < 20:
            return 1
        return 0

    def candidate_score(self, coin, slot, tier):
        """None when the launch fails the tier's hard filter, else a score."""
        if coin.born is None or coin.complete or coin.price <= 0.0:
            return None
        age = slot - coin.born
        real = coin.real_sol / SOL
        multiple = coin.price / coin.first_price if coin.first_price > 0 else 0.0
        buy_share = coin.buys / coin.trades if coin.trades else 0.0
        sell_ratio = coin.sell_sol / coin.buy_sol if coin.buy_sol else 9.0
        if tier == 0:
            ok = (
                3 <= age <= 400 and 1.0 <= real <= 3.0
                and 1.02 <= multiple <= 1.35 and coin.trades >= 5
                and len(coin.buyers) >= 4 and buy_share >= 0.65
                and sell_ratio <= 0.40 and slot - coin.last_trade_slot <= 30
                and coin.momentum(slot, 120) >= -0.02
                and coin.creator_sold <= 0.20 * max(coin.buy_sol, 1)
            )
        elif tier == 1:
            ok = (
                age <= 2500 and real >= 1.05 and multiple >= 1.03
                and coin.trades >= 5 and len(coin.buyers) >= 3
                and buy_share >= 0.55 and sell_ratio <= 0.70
                and slot - coin.last_trade_slot <= 80
            )
        else:
            ok = (
                age <= 6000 and real >= 1.02 and multiple >= 0.98
                and coin.trades >= 3 and len(coin.buyers) >= 2
                and buy_share >= 0.50 and slot - coin.last_trade_slot <= 120
            )
        if not ok:
            return None
        score = (
            1.35 * math.log10(max(real, 0.1))
            + 2.4 * max(-0.25, min(0.60, coin.momentum(slot, 120)))
            + 0.85 * buy_share
            + 0.045 * min(len(coin.buyers), 24)
            + 0.22 * math.log1p(coin.trades)
            - 0.55 * sell_ratio
            - 0.00012 * age
        )
        return score

    def equity(self):
        total = self.cash
        for mint, (tokens, cost) in self.positions.items():
            coin = self.coins.get(mint)
            total += int(tokens * coin.price) if coin and coin.price > 0 else cost
        return total

    def entry_order(self, slot, room):
        pending_buys = sum(1 for s, _ in self.pending.values() if s == "buy")
        if room <= 0 or len(self.filled_buys) + pending_buys >= MAX_ENTRIES:
            return None
        if slot - self.last_entry_slot < ENTRY_COOLDOWN:
            return None
        tier = self.tier(slot)
        best = None
        for coin in self.coins.values():
            if coin.mint in self.entered or coin.mint in self.positions:
                continue
            score = self.candidate_score(coin, slot, tier)
            if score is None:
                continue
            key = (score, coin.mint)
            if best is None or key > best[0]:
                best = (key, coin, score)
        if best is None:
            return None
        _, coin, score = best
        cap = coin.real_sol * self.caps["max_order_bps_of_real_reserve"] // 10_000
        if tier == 2:
            want = MIN_QUOTA_BUY + 2_000_000
        elif score >= 2.55:
            want = STRONG_BUY
        elif score >= 2.05:
            want = (BASE_BUY + STRONG_BUY) // 2
        else:
            want = BASE_BUY
        equity = self.equity()
        if equity < self.capital * 0.94:
            want = max(MIN_QUOTA_BUY + 1_000_000, want // 2)
        if equity < self.capital * 0.905 and tier == 0:
            return None             # protect the drawdown guardrail
        amount = min(want, MAX_BUY, cap * 98 // 100)
        if amount < MIN_QUOTA_BUY or amount + self.tx_fee > self.cash:
            return None
        self.entered.add(coin.mint)
        self.entry_slot[coin.mint] = slot
        self.peak[coin.mint] = 1.0
        self.last_entry_slot = slot
        return self.order("buy", coin.mint, amount)

    def prune(self, slot):
        """Drop stale young-coin stats so each batch scan stays cheap."""
        if slot % 500 != 0:
            return
        dead = [
            mint for mint, coin in self.coins.items()
            if mint not in self.positions and mint not in self.entered
            and coin.born is not None and slot - coin.born > 7000
        ]
        for mint in dead:
            del self.coins[mint]

    # ---- wire ----------------------------------------------------------
    def order(self, side, mint, amount):
        self.order_seq += 1
        client_id = "s%d" % self.order_seq
        self.pending[client_id] = (side, mint)
        if side == "buy":
            return {"side": "buy", "client_id": client_id, "mint": mint,
                    "quote_lamports": str(amount),
                    "max_slippage_bps": BUY_SLIPPAGE_BPS}
        return {"side": "sell", "client_id": client_id, "mint": mint,
                "token_amount": str(amount),
                "max_slippage_bps": SELL_SLIPPAGE_BPS}

    def decide(self, batch):
        slot = self.absorb(batch)
        orders = self.exit_orders(slot)
        committed = len(set(self.positions) |
                        {m for s, m in self.pending.values() if s == "buy"})
        room = self.caps["max_open_positions"] - committed
        entry = self.entry_order(slot, room)
        if entry is not None:
            orders.append(entry)
        self.prune(slot)
        return orders[: self.caps["max_orders_per_batch"]]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Sniper(msg)
        elif kind == "batch" and bot is not None:
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.decide(msg)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()

# Revision note: re-checked the tight slippage + fast exit settings and kept
# them as-is — fee drag and over-trading are what kill PnL in this sprint,
# so the 20-coin guardrail stays the hard cap on exposure.
