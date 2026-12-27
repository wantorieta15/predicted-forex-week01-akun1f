"""Live forex bot for predicted-forex-week-01 (stdlib only, runs outside sandbox).

Strategy: short-horizon mean-reversion ("fade") across 8 FX pairs.
For each pair, from Yahoo daily closes:
    zN     = (log(close) - mean(log closes, last N)) / stdev(log closes, last N)
    signal = clip(-(0.5*z3 + 0.5*z10), -2, 2)
Target weights are proportional to |signal|, scaled to 8x gross exposure,
capped at 2.2x equity per pair with iterative redistribution of the capped
excess to the still-uncapped pairs.

Risk guard, measured against the equity baseline recorded at the first run
of each UTC day in STATE_PATH:
    intraday <= -2.0%  -> flatten everything
    intraday >= +3.5%  -> de-risk to 2x gross
    intraday >= +5.0%  -> flatten and lock for the rest of the day

Environment:
    CT_API_KEY    predicted.gg API key (required, never committed)
    RACE_COMMIT8  first 8 chars of the submitted commit sha (order tagging)
    STATE_PATH    JSON state file: order sequence, day baseline, lock flag
                  (default ./bot-state.json)
    MODE          rebalance | guard | flatten   (default rebalance)
                  guard = only act if a guard threshold is hit
    SLICE_USD     max notional per order slice (default 20000); each slice is
                  also capped at 20% of equity (hard ceiling 24% of equity)
    DRY_RUN       "1" = compute and print the plan, place no orders

Orders: POST https://api.predicted.gg/v1/orders, asset_class "fx", market,
gtc, USD notional, client_order_id "mf1.<commit8>.<seq>" with a persistent
sequence. At most 12 orders per pair per run; a pair is left alone once its
remaining delta is below 1.5% of equity.

Current exposure per pair comes from GET /v1/positions (qty x USD value of
one unit: quote-USD pairs use the pair price, base-USD pairs are 1.0, and
EUR-JPY / EUR-GBP use the EUR-USD price) and equity from GET /v1/account.
Prints one JSON summary line.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
PAIRS = [
    "EUR-USD", "GBP-USD", "AUD-USD", "USD-CAD",
    "USD-CHF", "USD-JPY", "EUR-JPY", "EUR-GBP",
]
SUFFIX = ".MASSIVE_FX"
GROSS = 8.0
PAIR_CAP = 2.2
DERISK_GROSS = 2.0
MAX_ORDERS_PER_PAIR = 12
MIN_DELTA_FRAC = 0.015
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


# ---------------------------------------------------------------- prices

def yahoo_closes(pair: str, range_: str = "3mo") -> list[float]:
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
    closes = result["indicators"]["quote"][0]["close"]
    out = [float(c) for c in closes if c is not None and float(c) > 0]
    if len(out) < 11:
        raise RuntimeError(f"{pair}: only {len(out)} usable closes from Yahoo")
    return out


def zscore(closes: list[float], n: int) -> float:
    logs = [math.log(c) for c in closes[-n:]]
    sd = statistics.pstdev(logs)
    if sd <= 0:
        return 0.0
    return (logs[-1] - statistics.fmean(logs)) / sd


def fade_signal(closes: list[float]) -> float:
    raw = -(0.5 * zscore(closes, 3) + 0.5 * zscore(closes, 10))
    return max(-2.0, min(2.0, raw))


def target_weights(signals: dict[str, float], gross: float = GROSS,
                   cap: float = PAIR_CAP) -> dict[str, float]:
    """Weights proportional to |signal|, scaled to `gross`, capped per pair.

    Excess from capped pairs is redistributed to uncapped pairs in
    proportion to |signal|, iterating until no pair exceeds the cap.
    """
    weights = {p: 0.0 for p in signals}
    active = {p: abs(s) for p, s in signals.items() if s != 0.0}
    remaining = gross
    while active and remaining > 1e-12:
        total = sum(active.values())
        capped = []
        for pair, strength in active.items():
            w = remaining * strength / total
            if w > cap:
                weights[pair] = math.copysign(cap, signals[pair])
                remaining -= cap
                capped.append(pair)
        if not capped:
            for pair, strength in active.items():
                weights[pair] = math.copysign(remaining * strength / total,
                                              signals[pair])
            break
        for pair in capped:
            del active[pair]
    return weights


# ---------------------------------------------------------------- api

def api_json(api_key: str, path: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        API_BASE.rstrip("/") + path,
        data=data,
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "predicted-forex-week01-bot",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def _first_number(obj, keys: tuple[str, ...]) -> float | None:
    if isinstance(obj, dict):
        for key in keys:
            if key in obj and obj[key] is not None:
                try:
                    return float(obj[key])
                except (TypeError, ValueError):
                    pass
        for value in obj.values():
            found = _first_number(value, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _first_number(value, keys)
            if found is not None:
                return found
    return None


def fetch_equity(api_key: str) -> float:
    account = api_json(api_key, "/v1/account")
    equity = _first_number(account, (
        "equity_usd", "equity", "net_liquidation_value", "net_liquidation",
        "account_value_usd", "account_value", "total_value_usd", "total_value",
        "balance_usd", "balance", "cash_usd", "cash",
    ))
    if equity is None or equity <= 0:
        raise RuntimeError(f"could not read positive equity from /v1/account: {str(account)[:300]}")
    return equity


def unit_usd(pair: str, prices: dict[str, float]) -> float:
    """USD value of one unit (1 unit of base currency) of `pair`."""
    base, quote = pair.split("-")
    if quote == "USD":
        return prices[pair]
    if base == "USD":
        return 1.0
    # EUR-JPY / EUR-GBP: one unit is 1 EUR, worth the EUR-USD price in USD.
    return prices["EUR-USD"]


def fetch_exposure(api_key: str, prices: dict[str, float]) -> dict[str, float]:
    """Signed USD exposure per pair from GET /v1/positions."""
    raw = api_json(api_key, "/v1/positions")
    rows = raw if isinstance(raw, list) else next(
        (raw[k] for k in ("positions", "data", "items", "results")
         if isinstance(raw.get(k), list)), [])
    exposure = {p: 0.0 for p in PAIRS}
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol", ""))
        pair = symbol.split(".")[0].upper()
        if pair not in exposure:
            continue
        qty = _first_number(row, ("qty", "quantity", "position_qty",
                                  "net_qty", "units", "amount"))
        if qty is None:
            continue
        side = str(row.get("side", "")).lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        exposure[pair] += qty * unit_usd(pair, prices)
    return exposure


# ---------------------------------------------------------------- state

def load_state(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"seq": 0, "day": None, "day_start_equity": None, "locked_day": None}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.write("\n")
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- main

def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("CT_API_KEY is required")
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    mode = (os.environ.get("MODE", "rebalance").strip().lower() or "rebalance")
    if mode not in ("rebalance", "guard", "flatten"):
        raise SystemExit(f"MODE must be rebalance|guard|flatten, got {mode!r}")
    dry_run = os.environ.get("DRY_RUN", "").strip() == "1"
    if not dry_run and len(commit8) != 8:
        raise SystemExit("RACE_COMMIT8 (8 chars of the submitted commit) is required")
    state_path = Path(os.environ.get("STATE_PATH", "").strip() or "bot-state.json")
    slice_env = float(os.environ.get("SLICE_USD", "20000") or 20000)

    closes = {pair: yahoo_closes(pair) for pair in PAIRS}
    prices = {pair: closes[pair][-1] for pair in PAIRS}
    signals = {pair: fade_signal(closes[pair]) for pair in PAIRS}

    equity = fetch_equity(api_key)
    exposure = fetch_exposure(api_key, prices)

    state = load_state(state_path)
    today = datetime.now(timezone.utc).date().isoformat()
    if state.get("day") != today or not state.get("day_start_equity"):
        state["day"] = today
        state["day_start_equity"] = equity
    baseline = float(state["day_start_equity"])
    intraday = equity / baseline - 1.0 if baseline > 0 else 0.0
    locked = state.get("locked_day") == today

    action = mode
    gross = GROSS
    if locked or mode == "flatten":
        action, gross = "flatten", 0.0
    elif intraday <= -0.02:
        action, gross = "flatten", 0.0
    elif intraday >= 0.05:
        action, gross = "flatten", 0.0
        state["locked_day"] = today
        locked = True
    elif intraday >= 0.035:
        action, gross = "derisk", DERISK_GROSS
    elif mode == "guard":
        action = "guard-hold"

    if action == "guard-hold":
        weights = {pair: exposure[pair] / equity for pair in PAIRS}
    elif gross == 0.0:
        weights = {pair: 0.0 for pair in PAIRS}
    else:
        weights = target_weights(signals, gross=gross)

    # Per-order slice: env value, at most 20% of equity, hard ceiling 24%.
    slice_usd = min(slice_env, 0.20 * equity, 0.24 * equity)
    min_delta = MIN_DELTA_FRAC * equity

    orders: list[dict] = []
    for pair in PAIRS:
        target_usd = weights[pair] * equity
        delta = target_usd - exposure[pair]
        placed = 0
        while abs(delta) >= min_delta and placed < MAX_ORDERS_PER_PAIR:
            notional = min(abs(delta), slice_usd)
            side = "buy" if delta > 0 else "sell"
            state["seq"] = int(state.get("seq", 0)) + 1
            client_order_id = f"mf1.{commit8 or 'dryrun00'}.{state['seq']}"
            order = {
                "client_order_id": client_order_id,
                "symbol": pair + SUFFIX,
                "asset_class": "fx",
                "side": side,
                "type": "market",
                "notional": f"{notional:.2f}",
                "time_in_force": "gtc",
            }
            if dry_run:
                orders.append({**order, "dry_run": True})
            else:
                accepted = api_json(api_key, "/v1/orders", payload=order)
                placed_order = accepted.get("order", accepted)
                orders.append({
                    **order,
                    "order_id": placed_order.get("id"),
                    "status": placed_order.get("status"),
                })
                if str(placed_order.get("status", "")).lower() in (
                        "rejected", "cancelled", "canceled"):
                    break
            delta -= math.copysign(notional, delta)
            placed += 1
            if not dry_run:
                # Persist the sequence after every order so a crash can
                # never reuse a client_order_id.
                save_state(state_path, state)
                time.sleep(0.2)

    save_state(state_path, state)
    summary = {
        "mode": mode,
        "action": action,
        "dry_run": dry_run,
        "equity": round(equity, 2),
        "day_start_equity": round(baseline, 2),
        "intraday_return": round(intraday, 6),
        "locked": locked,
        "gross_target": round(sum(abs(w) for w in weights.values()), 4),
        "slice_usd": round(slice_usd, 2),
        "signals": {p: round(signals[p], 4) for p in PAIRS},
        "target_weights": {p: round(weights[p], 4) for p in PAIRS},
        "exposure_usd": {p: round(exposure[p], 2) for p in PAIRS},
        "orders": orders,
        "order_count": len(orders),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - one-line operator error
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
