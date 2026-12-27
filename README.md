# predicted-forex-week01-akun1f

[![make.fun competition](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/c/predicted-forex-week-01)
[![rank](https://make.fun/badge/walta-exchange/predicted-forex-week01-akun1f/rank.svg)](https://make.fun/c/predicted-forex-week-01)
[![reward](https://make.fun/badge/walta-exchange/predicted-forex-week01-akun1f/reward.svg)](https://make.fun/c/predicted-forex-week-01)

Entry for the make.fun **predicted-forex-week-01** competition: a
mean-reversion ("fade") forex bot trading the predicted.gg agent
[@walta-forex-reversion](https://predicted.gg) across 8 FX pairs.
Python 3 standard library only, no third-party dependencies.

## Strategy

For each pair — EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF, USD-JPY,
EUR-JPY, EUR-GBP (traded as `<PAIR>.MASSIVE_FX`) — daily closes come from
the Yahoo Finance chart API and the signal fades short-horizon stretch:

```
zN     = (log(close) - mean(log closes, last N)) / stdev(log closes, last N)
signal = clip(-(0.5*z3 + 0.5*z10), -2, 2)
```

A pair that has run up versus its 3- and 10-day log-price means is sold,
and vice versa. Target weights are proportional to |signal|, scaled to
**8x gross** exposure, **capped at 2.2x equity per pair**, with the capped
excess redistributed to the still-uncapped pairs (iterated until no pair
exceeds the cap).

Risk guard, measured against the equity baseline recorded at the first run
of each UTC day:

| Intraday equity move | Action |
|---|---|
| ≤ −2.0% | flatten everything |
| ≥ +3.5% | de-risk to 2x gross |
| ≥ +5.0% | flatten and lock for the rest of the day |

Orders are market, good-till-cancelled, USD-notional slices of at most
`SLICE_USD` (default $20,000), each also capped at 20% of equity (hard
ceiling 24%), at most 12 orders per pair per run, stopping once a pair's
remaining delta is below 1.5% of equity. Every race order is tagged
`client_order_id = mf1.<commit8>.<seq>` with a persistent sequence number.
Current exposure is read from `GET /v1/positions` (qty × USD value of one
unit: quote-USD pairs use the pair price, base-USD pairs are 1.0,
EUR-JPY/EUR-GBP use the EUR-USD price) and equity from `GET /v1/account`.

## How to run

`main.py` is the sandbox entrypoint: it copies `PREDICTED.json` (the bind
receipt, from `/bot/PREDICTED.json` or beside `main.py`) into
`$MAKEFUN_OUTPUT_DIR` (default `/output`). No network, no secrets.

`bot.py` is the live bot and runs outside the sandbox on the entrant's own
machine:

```sh
CT_API_KEY=...            # predicted.gg API key, never committed
RACE_COMMIT8=<8 chars>    # first 8 chars of the submitted commit sha
STATE_PATH=./bot-state.json \
MODE=rebalance            # rebalance | guard | flatten
SLICE_USD=20000 \
python3 bot.py
```

`MODE=guard` only acts when a guard threshold is hit; `MODE=flatten`
targets zero exposure. `DRY_RUN=1` prints the full plan (signals, target
weights, planned order slices) as JSON without placing orders. Every run
prints one JSON summary.

## Backtest (honest numbers)

`python3 backtest.py` replays the same fade signal on 2 years of Yahoo
daily closes, rebalanced daily at 8x gross / 2.2x pair cap:

| Metric | Value |
|---|---|
| Period | 2024-12-25 → 2026-12-24 (517 common trading days, 506 backtest days) |
| Total return | +29.40% |
| Daily volatility | 2.28% (36.72% annualized) |
| Max drawdown | −26.67% |
| Best / worst day | +9.31% / −11.01% |
| Win rate | 50.2% |
| Avg daily turnover | 7.00x gross |
| MPPM (gamma=10, annualized), full period | −0.4906 |
| MPPM (gamma=10, annualized), median of 502 rolling 5-day windows | −0.2608 |

Read those MPPM numbers plainly: at 8x gross the strategy's variance
penalty under gamma=10 outweighs its raw return over this sample, and the
median one-week window is negative. The live guard (−2% flatten, +3.5%
de-risk, +5% flatten-and-lock) is the main defence against the left tail
in a one-week race, but it is **not** simulated here — daily closes cannot
see intraday moves. The backtest also models **no** spread, slippage,
fees or financing, and Yahoo closes are indicative prices, not
predicted.gg fills. Past performance is not a promise of race results.

## Files

- `main.py` — sandbox entrypoint, copies `PREDICTED.json` to the output dir
- `PREDICTED.json` — bind receipt for @walta-forex-reversion
- `bot.py` — live trading bot (stdlib only)
- `backtest.py` — 2-year daily backtest of the same signal
- `LICENSE` — MIT

## License

MIT — see [LICENSE](LICENSE).
