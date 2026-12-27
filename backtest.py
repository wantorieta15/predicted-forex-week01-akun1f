"""Two-year daily backtest of the bot.py fade strategy (stdlib only).

Same signal as the live bot: for each of the 8 pairs,
    zN     = (log(close) - mean(log closes, last N)) / stdev(log closes, last N)
    signal = clip(-(0.5*z3 + 0.5*z10), -2, 2)
weights proportional to |signal|, 8x gross, 2.2x cap per pair with
redistribution, rebalanced daily, held for the next day's move.

Daily return of a long position, in USD terms:
    quote-USD pairs (EUR-USD, GBP-USD, AUD-USD):  P1/P0 - 1
    base-USD and cross pairs (USD-CAD, USD-CHF, USD-JPY, EUR-JPY, EUR-GBP):
        1 - P0/P1   (P&L in quote currency converted back at the new price)

Headline metric mirrors the race: annualized MPPM with gamma=10
(260 periods/year), reported as the median over all rolling 5-trading-day
windows (the race is one week), plus the full-period MPPM, total return,
daily volatility, max drawdown and average daily turnover.

Honest limits: daily closes only, so the intraday -2%/+3.5%/+5% guard is
not simulated; no spread, slippage, fees or financing; Yahoo closes are
indicative, not predicted.gg fills. Past performance is not a promise.

Usage: python3 backtest.py [--range 2y]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import time
import urllib.request
from datetime import datetime, timezone

from bot import PAIRS, fade_signal, target_weights, BROWSER_UA

GAMMA = 10.0
PERIODS_PER_YEAR = 260
WINDOW = 5


def yahoo_series(pair: str, range_: str) -> dict[str, float]:
    symbol = pair.replace("-", "") + "=X"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?range={range_}&interval=1d"
    )
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA,
                                                "Accept": "application/json"})
    payload = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    result = payload["chart"]["result"][0]
    stamps = result["timestamp"]
    closes = result["indicators"]["quote"][0]["close"]
    series: dict[str, float] = {}
    for stamp, close in zip(stamps, closes):
        if close is None or float(close) <= 0:
            continue
        day = datetime.fromtimestamp(stamp, tz=timezone.utc).date().isoformat()
        series[day] = float(close)
    return series


def pair_return(pair: str, p0: float, p1: float) -> float:
    if pair.split("-")[1] == "USD":
        return p1 / p0 - 1.0
    return 1.0 - p0 / p1


def mppm(returns: list[float], gamma: float = GAMMA) -> float:
    """Annualized manipulation-proof performance measure."""
    if not returns:
        return float("nan")
    terms = []
    for r in returns:
        if r <= -1.0:
            return float("-inf")
        terms.append((1.0 + r) ** (1.0 - gamma))
    return PERIODS_PER_YEAR * math.log(statistics.fmean(terms)) / (1.0 - gamma)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--range", default="2y", help="Yahoo range, default 2y")
    args = parser.parse_args()

    series = {pair: yahoo_series(pair, args.range) for pair in PAIRS}
    days = sorted(set.intersection(*(set(s) for s in series.values())))
    closes = {pair: [series[pair][d] for d in days] for pair in PAIRS}
    if len(days) < 30:
        raise SystemExit(f"only {len(days)} common trading days fetched")

    daily_returns: list[float] = []
    turnovers: list[float] = []
    prev_weights: dict[str, float] | None = None
    equity_curve = [1.0]
    for t in range(10, len(days) - 1):
        signals = {pair: fade_signal(closes[pair][: t + 1]) for pair in PAIRS}
        weights = target_weights(signals, gross=8.0, cap=2.2)
        ret = sum(
            weights[pair] * pair_return(pair, closes[pair][t], closes[pair][t + 1])
            for pair in PAIRS
        )
        daily_returns.append(ret)
        equity_curve.append(equity_curve[-1] * (1.0 + ret))
        if prev_weights is not None:
            turnovers.append(sum(abs(weights[p] - prev_weights[p]) for p in PAIRS))
        prev_weights = weights

    peak, max_dd = equity_curve[0], 0.0
    for value in equity_curve:
        peak = max(peak, value)
        max_dd = min(max_dd, value / peak - 1.0)

    window_mppms = [
        mppm(daily_returns[i: i + WINDOW])
        for i in range(len(daily_returns) - WINDOW + 1)
    ]
    finite_windows = [m for m in window_mppms if math.isfinite(m)]

    report = {
        "range": args.range,
        "pairs": PAIRS,
        "first_day": days[0],
        "last_day": days[-1],
        "common_trading_days": len(days),
        "backtest_days": len(daily_returns),
        "gross": 8.0,
        "pair_cap": 2.2,
        "total_return": round(equity_curve[-1] - 1.0, 6),
        "daily_volatility": round(statistics.pstdev(daily_returns), 6),
        "annualized_volatility": round(
            statistics.pstdev(daily_returns) * math.sqrt(PERIODS_PER_YEAR), 6),
        "max_drawdown": round(max_dd, 6),
        "best_day": round(max(daily_returns), 6),
        "worst_day": round(min(daily_returns), 6),
        "win_rate": round(
            sum(1 for r in daily_returns if r > 0) / len(daily_returns), 4),
        "avg_daily_turnover_gross": round(statistics.fmean(turnovers), 4),
        "mppm_gamma10_full_period_annualized": round(mppm(daily_returns), 6),
        "mppm_gamma10_median_5day_windows_annualized": round(
            statistics.median(finite_windows), 6),
        "rolling_5day_windows": len(window_mppms),
        "windows_at_or_below_minus_100pct": len(window_mppms) - len(finite_windows),
        "costs_modelled": "none (no spread/slippage/fees/financing)",
        "intraday_guard_simulated": False,
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
