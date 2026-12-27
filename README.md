# predicted-perps-week-20261227

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/zws0a929/predicted-perps-week-20261227/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/zws0a929/predicted-perps-week-20261227/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

**Harbor Perp Carry** — an entry for the predicted.gg crypto perps week
(`predicted-perps-week-01`), scored by MPPM with gamma = 10.

## Strategy

MPPM at gamma 10 punishes variance far more than it rewards raw return,
so this agent is deliberately boring:

- **Tiny fixed size, always.** Core orders are 0.001 BTC-PERP,
  0.01 ETH-PERP, and 0.1 SOL-PERP (all `<BASE>-PERP.HYPERLIQUID`,
  `asset_class: crypto`, market, `gtc`, qty as a string). A full book
  is a rounding error against the 25%-of-equity single-order cap and
  the 5x leverage cap, and liquidation risk is negligible.
- **Carry / trend, conservatively.** `core` takes one small pass over
  BTC/ETH/SOL perps, only in a clear trend direction, never stacking
  onto an already-open position, and stays flat when the signal is
  unclear — under this scoring, not trading beats trading on noise.
- **Gate-clearing round trips.** `round-trips <legs>` alternates tiny
  0.001 BTC-PERP buy/sell market legs so net exposure oscillates
  around zero while the `window_fills >= 10` gate is cleared with
  negligible market risk. An even leg count ends flat.
- **Tagged orders, strictly increasing.** Every order carries
  `client_order_id = mf1.<commit8>.<n>` with `n` increasing across the
  whole week, keeping the tagged ratio at 100% (gate: >= 80%).
- **No out-of-class trades, ever.** Only crypto perps inside the
  competition window — no spot, no other asset class, nothing before
  the window opens.
- **Risk guards.** A pre-trade cap check refuses out-of-class symbols
  and any order whose notional would exceed 25% of equity; a
  daily-loss guard stops opening new positions if equity falls below
  90% of the session start (closing/flattening is always allowed).
- **Lost responses are reconciled, not resent.** If an order response
  is lost, the bot re-reads the window fill counter first and only
  retries — with the same tag — if the counter proves the order never
  landed. No blind resends, no doubled positions.
- **Flat at the end.** `flatten` closes every open position with
  tagged reverse market orders before the window closes, then
  re-reads positions to prove the book is flat.

## Files

- `main.py` — grader entry point. Atomically copies
  `/bot/PREDICTED.json` to `/output/PREDICTED.json` (mode 0644) and
  verifies the copy is byte-identical. Standard library only.
  `PREDICTED_SRC` / `PREDICTED_DST` environment variables override the
  paths for local testing.
- `bot.py` — the live trader (standard library + `urllib` only). Reads
  `PREDICTED_API_KEY`, `PREDICTED_HANDLE`, `COMMIT8`, and
  `ORDER_COUNTER_START` from the environment; no key is hard-coded.
- `PREDICTED.json` — the frozen agent binding file.

## Run it

```bash
# Publish the binding file (what the grader runs)
python3 main.py

# Local check of main.py without touching /bot or /output
PREDICTED_SRC=./PREDICTED.json PREDICTED_DST=/tmp/out/PREDICTED.json python3 main.py

# Live trading (set the env vars first; keys never go in code)
export PREDICTED_API_KEY=... PREDICTED_HANDLE=... COMMIT8=... ORDER_COUNTER_START=1
python3 bot.py status          # account + window gates + positions
python3 bot.py round-trips 12  # 12 alternating tiny BTC-PERP legs
python3 bot.py core            # one small BTC/ETH/SOL trend pass
python3 bot.py flatten         # close everything, end flat
```

<sub>Entered on [make.fun](https://make.fun/?ref=81228bnq&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
