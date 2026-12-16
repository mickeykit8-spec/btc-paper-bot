"""
BTC paper-trading bot: three strategies on virtual money, live Binance prices.

Runs once per call (GitHub Actions calls it every 15 minutes).
State lives in data/state.json. No API key, no real orders, no real money.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
STATE_PATH = os.path.join(ROOT, "data", "state.json")

# Public market-data endpoints, tried in order. No API key needed.
KLINE_HOSTS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api.binance.us",   # works from US servers (GitHub Actions) if the others geo-block
]
FX_URL = "https://open.er-api.com/v6/latest/USD"

MAX_EQUITY_POINTS = 2000
MAX_ERRORS = 20
FETCH_LOG = []


# ---------------------------------------------------------------- data

def http_get_json(url, params=None, timeout=15):
    r = requests.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def fetch_klines(symbol, interval, limit=None, start_ms=None):
    """Returns list of (open_time_ms, close_time_ms, close_price). Raises if all hosts fail."""
    params = {"symbol": symbol, "interval": interval, "limit": limit or 500}
    if start_ms:
        params["startTime"] = int(start_ms)
    errs = []
    for host in KLINE_HOSTS:
        try:
            raw = http_get_json(f"{host}/api/v3/klines", params)
            if raw:
                FETCH_LOG.append(f"{interval} ok from {host}")
                return [(int(k[0]), int(k[6]), float(k[4])) for k in raw]
            errs.append(f"{host}: empty")
        except Exception as e:  # try next host
            errs.append(f"{host}: {str(e)[:120]}")
    raise RuntimeError("all price hosts failed | " + " | ".join(errs))


def fetch_thb_rate(fallback):
    try:
        data = http_get_json(FX_URL)
        rate = float(data["rates"]["THB"])
        if 20 < rate < 60:
            return rate, "open.er-api.com"
    except Exception:
        pass
    return float(fallback), "fallback"


# ---------------------------------------------------------------- helpers

def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


class Book:
    """Virtual account in USDT for one strategy."""

    def __init__(self, d, cfg):
        self.d = d
        self.fee = cfg["fee_rate"]
        self.slip = cfg["slippage_rate"]

    def buy(self, usdt, price, t, reason, trades, name):
        usdt = min(usdt, self.d["cash"])
        if usdt <= 0.01:
            return 0.0
        fill = price * (1 + self.slip)
        fee = usdt * self.fee
        qty = (usdt - fee) / fill
        self.d["cash"] -= usdt
        self.d["btc"] += qty
        self.d["fees"] += fee
        trades.append({"t": iso(t), "strategy": name, "side": "BUY", "price": round(fill, 2),
                       "qty": round(qty, 8), "usdt": round(usdt, 4), "fee": round(fee, 4), "reason": reason})
        return qty

    def sell(self, qty, price, t, reason, trades, name):
        qty = min(qty, self.d["btc"])
        if qty <= 1e-10:
            return 0.0
        fill = price * (1 - self.slip)
        gross = qty * fill
        fee = gross * self.fee
        self.d["btc"] -= qty
        self.d["cash"] += gross - fee
        self.d["fees"] += fee
        trades.append({"t": iso(t), "strategy": name, "side": "SELL", "price": round(fill, 2),
                       "qty": round(qty, 8), "usdt": round(gross, 4), "fee": round(fee, 4), "reason": reason})
        return gross - fee

    def equity(self, price):
        return self.d["cash"] + self.d["btc"] * price


# ---------------------------------------------------------------- init

def new_state(cfg, price, now_ms, thb_rate, fx_source):
    start_usdt = cfg["start_thb"] / thb_rate
    pot = lambda: {"cash": start_usdt, "btc": 0.0, "fees": 0.0, "trades": 0}

    g = cfg["grid"]
    slots = []
    per_slot = start_usdt / g["slots"]
    for i in range(g["slots"]):
        buy_at = price * (1 - g["step_pct"]) ** (i + 1)
        slots.append({"buy_at": round(buy_at, 2), "sell_at": round(buy_at * (1 + g["step_pct"]), 2),
                      "usdt": per_slot, "btc": 0.0, "holding": False})

    # Benchmark: buy and hold from the first minute, same fees
    hold_qty = (start_usdt * (1 - cfg["fee_rate"])) / (price * (1 + cfg["slippage_rate"]))

    return {
        "version": 1,
        "symbol": cfg["symbol"],
        "started_at": iso(now_ms),
        "start_ms": now_ms,
        "ends_ms": now_ms + int(cfg["duration_days"] * 86400 * 1000),
        "finished": False,
        "start_price": price,
        "start_thb": cfg["start_thb"],
        "start_usdt": start_usdt,
        "thb_per_usdt": thb_rate,
        "fx_source": fx_source,
        "last_minute_ms": now_ms,
        "runs": 0,
        "strategies": {
            "trend": {**pot(), "in_position": False, "entry": None},
            "grid": {**pot(), "slots": slots},
            "dca": {**pot(), "buys_done": 0, "next_buy_ms": now_ms},
        },
        "hold": {"btc": hold_qty},
        "equity": [],
        "trades": [],
        "errors": [],
    }


# ---------------------------------------------------------------- strategies

def run_trend(st, cfg, closes_1h, price, now_ms, trades):
    s = st["strategies"]["trend"]
    c = cfg["trend"]
    book = Book(s, cfg)
    fast, slow = ema(closes_1h, c["fast_ema"]), ema(closes_1h, c["slow_ema"])
    s["fast_ema"], s["slow_ema"] = fast, slow
    if fast is None or slow is None:
        return
    if not s["in_position"] and fast > slow:
        if book.buy(s["cash"], price, now_ms, f"EMA{c['fast_ema']} above EMA{c['slow_ema']}", trades, "trend"):
            s["in_position"], s["entry"] = True, price
            s["trades"] += 1
    elif s["in_position"]:
        stop = s["entry"] * (1 - c["stop_loss_pct"])
        reason = None
        if price <= stop:
            reason = f"stop-loss {c['stop_loss_pct']*100:.0f}%"
        elif fast < slow:
            reason = f"EMA{c['fast_ema']} below EMA{c['slow_ema']}"
        if reason:
            book.sell(s["btc"], price, now_ms, reason, trades, "trend")
            s["in_position"], s["entry"] = False, None
            s["trades"] += 1


def run_grid(st, cfg, minute_path, trades):
    """minute_path: list of (close_time_ms, price) in time order since the last run."""
    s = st["strategies"]["grid"]
    allow_buys = not (cfg.get("cash_filter") and st.get("regime") == "down")
    book = Book(s, cfg)
    for t, p in minute_path:
        for slot in s["slots"]:
            if not slot["holding"] and allow_buys and p <= slot["buy_at"]:
                before = s["btc"]
                spend = min(slot["usdt"], s["cash"])
                if book.buy(spend, p, t, f"grid buy @{slot['buy_at']:,.0f}", trades, "grid"):
                    slot["btc"] = s["btc"] - before
                    slot["usdt"] = 0.0
                    slot["holding"] = True
                    s["trades"] += 1
            elif slot["holding"] and p >= slot["sell_at"]:
                got = book.sell(slot["btc"], p, t, f"grid sell @{slot['sell_at']:,.0f}", trades, "grid")
                slot["usdt"], slot["btc"], slot["holding"] = got, 0.0, False
                s["trades"] += 1


def run_dca(st, cfg, price, now_ms, trades):
    s = st["strategies"]["dca"]
    c = cfg["dca"]
    book = Book(s, cfg)
    if cfg.get("cash_filter") and st.get("regime") == "down":
        if s["buys_done"] < c["buys"] and now_ms >= s["next_buy_ms"]:
            s["waiting"] = True   # buy is due but market is falling: keep cash, retry next run
        return
    s["waiting"] = False
    while s["buys_done"] < c["buys"] and now_ms >= s["next_buy_ms"]:
        remaining = c["buys"] - s["buys_done"]
        amount = s["cash"] / remaining
        book.buy(amount, price, now_ms, f"DCA buy {s['buys_done'] + 1}/{c['buys']}", trades, "dca")
        s["buys_done"] += 1
        s["trades"] += 1
        s["next_buy_ms"] = max(s["next_buy_ms"] + int(c["every_hours"] * 3600 * 1000), now_ms + 3600 * 1000)


# ---------------------------------------------------------------- main step

def step(st, cfg, now_ms, minute_klines, hour_klines, thb_info=None):
    """Advance the simulation. Returns updated state (also mutated in place)."""
    price = minute_klines[-1][2]

    if st is None:
        rate, src = thb_info or (cfg["thb_per_usdt_fallback"], "fallback")
        st = new_state(cfg, price, now_ms, rate, src)

    if st["finished"]:
        return st

    # Only minutes we haven't processed yet, and only fully closed ones (plus the latest price)
    path = [(ct, p) for (_, ct, p) in minute_klines if ct > st["last_minute_ms"] and ct <= now_ms]
    if not path:
        path = [(now_ms, price)]
    closes_1h = [p for (_, ct, p) in hour_klines if ct <= now_ms]  # closed candles only

    tc = cfg["trend"]
    f, sl = ema(closes_1h, tc["fast_ema"]), ema(closes_1h, tc["slow_ema"])
    st["regime"] = "unknown" if f is None or sl is None else ("up" if f > sl else "down")

    trades = []
    run_grid(st, cfg, path, trades)
    run_trend(st, cfg, closes_1h, price, now_ms, trades)
    run_dca(st, cfg, price, now_ms, trades)

    st["last_minute_ms"] = max(st["last_minute_ms"], path[-1][0])
    st["runs"] += 1
    st["last_price"] = price
    st["updated_at"] = iso(now_ms)
    st["trades"].extend(trades)

    point = {"t": iso(now_ms), "price": round(price, 2), "regime": st["regime"],
             "hold": round(st["hold"]["btc"] * price, 4)}
    for name, s in st["strategies"].items():
        point[name] = round(Book(s, cfg).equity(price), 4)
    st["equity"].append(point)
    st["equity"] = st["equity"][-MAX_EQUITY_POINTS:]

    if now_ms >= st["ends_ms"]:
        st["finished"] = True
    return st


def load_json(path):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return None


def save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_PATH)


def main():
    cfg = load_json(CONFIG_PATH)
    st = load_json(STATE_PATH)
    if st and st.get("finished"):
        print("Test week finished. Delete data/state.json to start a new run.")
        return 0

    now_ms = int(time.time() * 1000)
    try:
        start = (st["last_minute_ms"] + 1) if st else now_ms - 5 * 60 * 1000
        start = max(start, now_ms - 999 * 60 * 1000)  # Binance max 1000 candles per call
        minutes = fetch_klines(cfg["symbol"], "1m", limit=1000, start_ms=start)
        hours = fetch_klines(cfg["symbol"], cfg["trend"]["candle_interval"], limit=200)
        if not minutes:
            raise RuntimeError("no minute candles returned")
        thb = fetch_thb_rate(cfg["thb_per_usdt_fallback"]) if st is None else None
    except Exception as e:
        print(f"Data fetch failed, state unchanged: {e}", file=sys.stderr)
        if st:
            st["errors"] = (st.get("errors", []) + [{"t": iso(now_ms), "error": str(e)[:600]}])[-MAX_ERRORS:]
            save_state(st)
        else:
            os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
            with open(os.path.join(ROOT, "data", "startup_error.json"), "w") as f:
                json.dump({"t": iso(now_ms), "error": str(e)}, f, indent=1)
        return 0  # don't fail the workflow; next run retries

    st = step(st, cfg, now_ms, minutes, hours, thb)
    st["data_source"] = FETCH_LOG[-1] if FETCH_LOG else ""
    err_file = os.path.join(ROOT, "data", "startup_error.json")
    if os.path.exists(err_file):
        os.remove(err_file)
    save_state(st)
    last = st["equity"][-1]
    print(f"run {st['runs']} | BTC {last['price']:,} | " +
          " | ".join(f"{k} {last[k] * st['thb_per_usdt']:,.0f} THB" for k in ("trend", "grid", "dca", "hold")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
