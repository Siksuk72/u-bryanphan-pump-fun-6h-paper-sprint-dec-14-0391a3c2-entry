# u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2-entry

![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)
![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Siksuk72/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2-entry/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Siksuk72/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2-entry/reward.svg)

Entry for [Pump.fun 6H Paper Sprint (Dec 14)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
on make.fun: a deterministic paper-trading bot for the `pumpfun-replay/v2`
harness, ranked by net PnL over a 6-hour forward window.

## Strategy: 28 early launches, tight slippage, fast exits

Most launches die and fees punish activity, so the bot trades rarely and
only near the start of a coin's life. It watches every `CreateEvent` and
buys only when a coin aged 3–400 slots already holds 1–3 SOL of real
reserves, is up just 2–35% from its launch price, and shows at least 5
trades from 4+ distinct buyers with buys dominating sells and the
creator not dumping. Among qualifying coins it takes the best scored
(inflow, recent momentum, buyer breadth, sell pressure) at most once per
120 slots, capped at 28 filled entries, sizing up to 0.03 SOL and never
above 98% of the 1%-of-real-reserve order cap. Slippage limits are tight
(700 bps buy / 900 bps sell) so a coin that already ran away during the
2-slot latency is refused instead of chased. Exits are quick: +50% take
profit, an 8% trailing stop once up 25%, −10% stop loss, a 600-slot time
stop, a stale-coin exit, and an immediate exit if the creator dumps.
Because the guardrail needs round trips on at least 20 coins, the entry
filter relaxes in two tiers late in the window if strong setups ran
short, trading minimum size to clear the quota. No clock, no network, no
randomness: the two graded executions match byte for byte.

## Local dev-window result

Graded with the competition kit (`grade-local --worktree --driver
process`, dev dataset `src-calib`, 128,058 events):

- Net PnL **−0.0414 SOL** on 10 SOL capital (90% interval
  −0.0895 … +0.0207 SOL)
- 56 fills over **28 coins, 28 round trips** (guardrail: ≥20 coins at
  ≥0.01 SOL — met), win rate 17.9%, max drawdown 0.46%
- Fees 0.0172 SOL curve + 0.0059 SOL transaction; 3 buys refused by the
  tight slippage limit, 0 failed
- Top 3 coins made 92% of the gains; without them net PnL is −0.08 SOL
- Stress copies of the dev window (12 of 20 finished before a local
  timeout): median about −0.02 SOL, best +0.06 SOL — the edge, such as
  it is, is a right tail, not a steady grind

Variants tried on the same dev window and rejected: chasing stronger
momentum (−0.19 SOL), holding for graduation (−0.19 SOL), 60–69 coin
volume (−0.07 … −0.11 SOL), wide slippage (−0.047 SOL). Fewer, earlier,
cheaper trades lost least.

## Run

The grader runs `python3 -P -s main.py` (Python 3.13, standard library
only). The bot reads the hello/batch/done NDJSON protocol on stdin and
answers each batch with one reply line of orders on stdout. Locally:

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --worktree --driver process
```
