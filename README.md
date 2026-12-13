# Pump.fun 6h Paper Replay — Selective Momentum

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/sx097555/pumpfun-replay-1213-a1/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/sx097555/pumpfun-replay-1213-a1/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic Python bot for the make.fun pump.fun 6-hour paper replay
(`agent-fun/replay/v2`): 10 SOL of paper capital, bonding-curve coins, ranked
by net PnL after fees, with a guardrail of a ≥0.01 SOL round trip on at least
20 coins and maximum drawdown of 50%.

## Strategy

Most fresh pump.fun curves are bundled launches that get dumped within
seconds, and the ~1.25%-per-side curve fee plus a fixed transaction fee
punishes frequent small trades. This bot therefore trades rarely and in size:

- **Wait for proof of demand, buy the dip inside it.** A coin is ignored
  until it is a few minutes old. It becomes a candidate only when its recent
  tape (40 slots) shows net SOL inflow of at least 1.5 SOL, at least 5 buy
  trades from at least 7 distinct buyers, price still at or above the window
  start but pulled back to 82–94% of the window high, inflow not collapsing
  in the newer half, and a real reserve of 3–40 SOL (so the
  1%-of-reserve order cap allows a meaningful first buy). Chasing a fresh
  window high mostly provides exit liquidity to earlier buyers once 2-slot
  latency and ~1.25% fees per side are counted; the pullback is the entry.
- **Small first, add into strength.** The first buy is at most 0.03 SOL.
  Further 0.05 SOL adds happen only while price holds at or above the last
  add and net flow stays positive, up to 0.25 SOL per coin and 1 SOL total
  exposure. On the dev window every shipped baseline loses money, and the
  ones that lose least use small stakes spread over many coins — so size
  stays small and the exits, not size, keep the upside.
- **Leave whole, on rules.** A position exits on a stop at 90% of cost
  (liquidation value, fees included), a take-profit at 115% of cost, a 20%
  trailing stop once up 6%, a drained reserve, or a ~6-minute time limit.
  Everything is sold by 5h45m and no new entries open in the last half hour.
- **Guardrail pacing.** If completed round trips lag the pace needed for
  20 coins by hour four, tiny 0.012 SOL probe round trips on liquid curves
  fill the gap, so selectivity never forfeits eligibility. Their expected
  cost is a fraction of a percent of capital.

The bot is a pure function of the batch stream: no clock, no randomness, no
network, no file I/O, and iteration only in stream order or explicit sorts, so
the two graded executions produce byte-identical action logs.

## Run it

The grader runs the entry as `python3 -P -s main.py` with `PYTHONHASHSEED=0`,
speaking `agent-fun/replay/v2` on stdin/stdout. `vendor/makefun_bot.py` is the
official Python SDK shim from the competition kit, copied unchanged.

Locally, from the competition kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/pumpfun-replay-1213-a1 --driver process
```

## Layout

- `main.py` — the strategy (entry signal, sizing, exits, guardrail pacing)
- `vendor/makefun_bot.py` — official protocol shim from the kit
- `.makefun/owner.json` — entrant wallet

---

Built for [make.fun](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · referral `k2djtnsq`
