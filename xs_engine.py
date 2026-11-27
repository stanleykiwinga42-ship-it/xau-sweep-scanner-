"""
XAUUSD Sweep Scanner - strategy engine (pure Python, no network, no UI).

Two logics, aligned
  1) HIGHER-TIMEFRAME BIAS (1H): market structure (HH+HL = bull, LH+LL = bear)
     confirmed by the 50 EMA, plus premium / discount of the current range.
  2) LOWER-TIMEFRAME ENTRY (5M): liquidity sweep -> market structure shift with
     displacement -> retest of the fair value gap (order block as fallback).
  A trade is taken ONLY when both agree: sells in a bear bias from premium,
  buys in a bull bias from discount.

Liquidity levels: Asian high/low, London high/low, previous day high/low.
Sessions (UTC): sweeps count only inside the London / New York killzones.
Risk: SL beyond the sweep extreme, TP at the nearest opposing liquidity with
RR >= minimum (else a fixed RR), breakeven at +1R, one trade at a time,
daily trade / loss limits, news blackout windows, no new setups late Friday.

The analysis is a deterministic replay of the candles, so a restart never
loses or duplicates a setup.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

M5_MS = 300_000
H1_MS = 3_600_000
DAY_MS = 86_400_000

DEFAULT_SETTINGS = {
    "enable_buy": True,
    "enable_sell": True,
    "min_rr": 2.0,
    "use_breakeven": True,
    "breakeven_at_r": 1.0,
    "use_premium_discount": True,
    "require_bias": True,
    "london_kz": "07:00-10:30",
    "ny_kz": "12:30-16:00",
    "min_risk": 1.0,
    "max_risk": 15.0,
    "max_trades_day": 3,
    "max_losses_day": 2,
    "expiry_candles": 12,
    "blackout_text": "",
    "blackouts": [],
}


# --------------------------------------------------------------- time helpers
def to_ms(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        if len(text) == 19 and text[10] == " ":
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            return dt.replace(tzinfo=timezone.utc).timestamp() * 1000
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() * 1000
    except ValueError:
        return None


def iso(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def day_start(ms: float) -> float:
    return ms - (ms % DAY_MS)


def minute_of_day(ms: float) -> int:
    return int((ms % DAY_MS) // 60000)


def parse_window(text: str):
    """'07:00-10:30' -> (420, 630) minutes of the day, or None."""
    try:
        a, b = text.strip().split("-")
        h1, m1 = a.split(":")
        h2, m2 = b.split(":")
        return int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
    except Exception:
        return None


def parse_blackouts(text: str) -> list:
    """Lines like '2026-10-14 12:30-13:30' (UTC) -> [[start_ms, end_ms], ...]."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            date_part, window = line.split()
            a, b = window.split("-")
            start = to_ms(f"{date_part} {a}:00")
            end = to_ms(f"{date_part} {b}:00")
            if start is not None and end is not None and end > start:
                out.append([start, end])
        except ValueError:
            continue
    return out


def in_killzone(ms: float, s: dict) -> bool:
    minute = minute_of_day(ms)
    for key in ("london_kz", "ny_kz"):
        window = parse_window(s.get(key, ""))
        if window and window[0] <= minute < window[1]:
            return True
    return False


def session_name(ms: float, s: dict) -> str:
    minute = minute_of_day(ms)
    for key, name in (("london_kz", "LONDON"), ("ny_kz", "NEW YORK")):
        window = parse_window(s.get(key, ""))
        if window and window[0] <= minute < window[1]:
            return name
    if minute < 7 * 60:
        return "ASIA"
    return "OFF-HOURS"


def in_blackout(ms: float, s: dict) -> bool:
    return any(a <= ms < b for a, b in (s.get("blackouts") or []))


def no_trade_time(ms: float) -> bool:
    """Late Friday (after 18:00 UTC) and the weekend."""
    weekday = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).weekday()
    return weekday == 5 or (weekday == 4 and minute_of_day(ms) >= 18 * 60) or \
        (weekday == 6 and minute_of_day(ms) < 22 * 60)


# ---------------------------------------------------------------- indicators
def atr_series(candles: list, n: int = 14) -> list:
    out, trs = [], []
    for i, c in enumerate(candles):
        if i == 0:
            tr = c["high"] - c["low"]
        else:
            p = candles[i - 1]["close"]
            tr = max(c["high"] - c["low"], abs(c["high"] - p), abs(c["low"] - p))
        trs.append(tr)
        window = trs[max(0, i - n + 1): i + 1]
        out.append(sum(window) / len(window))
    return out


def ema_last(values: list, n: int) -> Optional[float]:
    if len(values) < n:
        return None
    k = 2 / (n + 1)
    ema = sum(values[:n]) / n
    for v in values[n:]:
        ema = v * k + ema * (1 - k)
    return ema


def pivots(candles: list, kind: str, n: int, lo: int = 0, hi: Optional[int] = None) -> list:
    """Fractal swing points confirmed by n candles on each side.
    Returns [(index, price)] for indices in [lo, hi]."""
    last = len(candles) - 1 if hi is None else hi
    out = []
    key = "high" if kind == "high" else "low"
    for j in range(max(lo, n), last - n + 1):
        v = candles[j][key]
        left = [candles[x][key] for x in range(j - n, j)]
        right = [candles[x][key] for x in range(j + 1, j + n + 1)]
        if kind == "high" and v > max(left) and v > max(right):
            out.append((j, v))
        if kind == "low" and v < min(left) and v < min(right):
            out.append((j, v))
    return out


# -------------------------------------------------------- higher timeframe bias
def htf_bias(h1_closed: list) -> dict:
    """Structure + EMA bias and the current dealing range."""
    neutral = {"bias": "NEUTRAL", "range_high": None, "range_low": None, "mid": None}
    if len(h1_closed) < 60:
        return neutral
    data = h1_closed[-150:]
    highs = pivots(data, "high", 2)
    lows = pivots(data, "low", 2)
    if len(highs) < 2 or len(lows) < 2:
        return neutral
    closes = [c["close"] for c in data]
    ema = ema_last(closes, 50)
    last = closes[-1]
    rh, rl = highs[-1][1], lows[-1][1]
    info = {"range_high": rh, "range_low": rl, "mid": (rh + rl) / 2}
    if highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1] and (ema is None or last > ema):
        return {"bias": "BULL", **info}
    if highs[-1][1] < highs[-2][1] and lows[-1][1] < lows[-2][1] and (ema is None or last < ema):
        return {"bias": "BEAR", **info}
    return {**neutral, **info}


# -------------------------------------------------------------- liquidity levels
def day_levels(m5: list, h1: list, day: float) -> dict:
    """Asian / London ranges of `day` (from 5m) and the previous day's range (from 1H)."""
    def rng(lo, hi):
        rows = [c for c in m5 if lo <= c["_t"] < hi]
        if not rows:
            return None
        return max(c["high"] for c in rows), min(c["low"] for c in rows)

    levels = {
        "asia": rng(day, day + 7 * H1_MS),
        "london": rng(day + 7 * H1_MS, day + 12 * H1_MS),
        "pd": None,
    }
    prev_day = day - DAY_MS
    for _ in range(4):                                  # skip weekends
        rows = [c for c in h1 if prev_day <= c["_t"] < prev_day + DAY_MS]
        if len(rows) >= 10:
            levels["pd"] = (max(c["high"] for c in rows), min(c["low"] for c in rows),
                            prev_day + DAY_MS)
            break
        prev_day -= DAY_MS
    return levels


def levels_at(t_ms: float, levels: dict, day: float, side: str) -> list:
    """Liquidity levels valid at time t. side 'high' = buy-side (above), 'low' = sell-side."""
    out = []
    idx = 0 if side == "high" else 1
    if levels["asia"] and t_ms >= day + 7 * H1_MS:
        out.append(("ASIA " + side.upper(), levels["asia"][idx], day + 7 * H1_MS))
    if levels["london"] and t_ms >= day + 12 * H1_MS:
        out.append(("LONDON " + side.upper(), levels["london"][idx], day + 12 * H1_MS))
    if levels["pd"]:
        out.append(("PREV DAY " + side.upper(), levels["pd"][idx], levels["pd"][2]))
    return out


# ------------------------------------------------------------------- analysis
def prepare(candles: list, interval_ms: float, now_ms: float) -> list:
    rows = []
    for c in candles:
        t = to_ms(c["time"])
        if t is None or t + interval_ms > now_ms:       # drop the forming candle
            continue
        rows.append({"_t": t, "open": c["open"], "high": c["high"],
                     "low": c["low"], "close": c["close"]})
    rows.sort(key=lambda r: r["_t"])
    return rows


def _simulate(setup: dict, m5: list, fill_idx: int, s: dict) -> None:
    """Fill the trade at fill_idx and follow it candle by candle."""
    sell = setup["direction"] == "SELL"
    entry, sl, tp = setup["entry"], setup["sl"], setup["tp"]
    risk = abs(sl - entry)
    sl_now, be = sl, False
    setup["fill_ms"] = m5[fill_idx]["_t"] + M5_MS
    setup["status"] = "OPEN"
    for i in range(fill_idx, len(m5)):
        c = m5[i]
        hit_sl = c["high"] >= sl_now if sell else c["low"] <= sl_now
        hit_tp = c["low"] <= tp if sell else c["high"] >= tp
        done = None
        if hit_sl:                                      # conservative: stop first
            done = "BE" if be else "SL"
        elif hit_tp and i > fill_idx:                   # no target credit on the fill candle
            done = "TP"
        if done:
            setup["status"] = done
            setup["exit_ms"] = c["_t"] + M5_MS
            setup["exit_price"] = {"TP": tp, "SL": sl_now, "BE": entry}[done]
            setup["r"] = {"TP": setup["rr"], "SL": -1.0, "BE": 0.0}[done]
            return
        if s.get("use_breakeven") and not be and i > fill_idx:
            reached = c["low"] <= entry - risk * s["breakeven_at_r"] if sell \
                else c["high"] >= entry + risk * s["breakeven_at_r"]
            if reached:
                be, sl_now = True, entry


def analyze(m5_raw: list, h1_raw: list, settings: Optional[dict], now_ms: float) -> dict:
    s = {**DEFAULT_SETTINGS, **(settings or {})}
    m5 = prepare(m5_raw, M5_MS, now_ms)
    h1 = prepare(h1_raw, H1_MS, now_ms)
    n = len(m5)
    result = {"setups": [], "bias": htf_bias(h1), "levels": [], "atr": None,
              "price": m5[-1]["close"] if m5 else None,
              "session": session_name(now_ms, s), "killzone": in_killzone(now_ms, s),
              "last_candle": iso(m5[-1]["_t"]) if m5 else None}
    if n < 40:
        return result

    atr = atr_series(m5)
    result["atr"] = atr[-1]
    t_idx = [c["_t"] for c in m5]

    # current levels for the dashboard
    today = day_start(now_ms)
    dl_now = day_levels(m5, h1, today)
    for side in ("high", "low"):
        for name, price, _ in levels_at(now_ms, dl_now, today, side):
            result["levels"].append({"name": name, "price": price})

    day_cache: dict = {}
    raw: list = []
    seen_conf: set = set()

    for sidx in range(20, n):
        t = t_idx[sidx]
        if not in_killzone(t, s) or no_trade_time(t) or in_blackout(t, s):
            continue
        day = day_start(t)
        if day not in day_cache:
            day_cache[day] = day_levels(m5, h1, day)

        for sell in (True, False):
            if (sell and not s["enable_sell"]) or (not sell and not s["enable_buy"]):
                continue
            side = "high" if sell else "low"
            cands = []
            for name, price, formed in levels_at(t, day_cache[day], day, side):
                pierced = m5[sidx]["high"] > price if sell else m5[sidx]["low"] < price
                if not pierced:
                    continue
                taken = False                           # first sweep only
                for j in range(sidx - 1, -1, -1):
                    if t_idx[j] < formed:
                        break
                    if (m5[j]["high"] > price) if sell else (m5[j]["low"] < price):
                        taken = True
                        break
                if taken:
                    continue
                r = None                                # rejection within 3 candles
                for q in range(sidx, min(n, sidx + 4)):
                    if (m5[q]["close"] < price) if sell else (m5[q]["close"] > price):
                        r = q
                        break
                if r is None:
                    continue
                cands.append((price, name, r))
            if not cands:
                continue
            price, name, r = max(cands) if sell else min(cands)
            conf_key = ("S" if sell else "B", sidx)
            if conf_key in seen_conf:
                continue

            # ---- market structure shift (break of the last swing before the sweep)
            swing = pivots(m5, "low" if sell else "high", 2, max(0, sidx - 40), sidx - 1)
            if not swing:
                continue
            msl = swing[-1][1]
            mss = None
            for k in range(r, min(n, r + 13)):
                c = m5[k]
                broke = c["close"] < msl if sell else c["close"] > msl
                impulse = (c["high"] - c["low"] >= atr[k]) or (abs(c["close"] - c["open"]) >= 0.6 * atr[k])
                if broke and impulse:
                    mss = k
                    break
            if mss is None:
                continue
            k = mss
            extreme = max(m5[x]["high"] for x in range(sidx, k + 1)) if sell \
                else min(m5[x]["low"] for x in range(sidx, k + 1))

            # ---- fair value gap in the displacement leg (order block as fallback)
            entry = None
            ready = None
            for i in range(k + 1, max(sidx, k - 3), -1):
                if i + 1 > n - 1:
                    continue
                if sell:
                    top, bottom = m5[i - 1]["low"], m5[i + 1]["high"]
                else:
                    top, bottom = m5[i + 1]["low"], m5[i - 1]["high"]
                if top - bottom >= 0.1 * atr[i]:
                    entry, ready = (top + bottom) / 2, i + 1
                    break
            if entry is None:
                if n - 1 < k + 2:
                    continue                            # FVG candle not closed yet: next tick
                for j in range(k - 1, sidx - 1, -1):
                    c = m5[j]
                    if (c["close"] > c["open"]) if sell else (c["close"] < c["open"]):
                        entry, ready = (c["open"] + c["close"]) / 2, k + 1
                        break
            if entry is None:
                continue
            seen_conf.add(conf_key)

            buf = max(0.3, 0.15 * atr[k])
            sl = extreme + buf if sell else extreme - buf
            risk = abs(sl - entry)
            ready_ms = t_idx[ready] + M5_MS
            direction = "SELL" if sell else "BUY"

            # ---- alignment: higher-timeframe bias + premium / discount
            bias = htf_bias([c for c in h1 if c["_t"] + H1_MS <= ready_ms])
            if s["require_bias"] and bias["bias"] != ("BEAR" if sell else "BULL"):
                continue
            if s["use_premium_discount"] and bias["mid"] is not None:
                if (sell and entry < bias["mid"]) or (not sell and entry > bias["mid"]):
                    continue
            if not (s["min_risk"] <= risk <= s["max_risk"]) or risk < 0.5 * atr[k]:
                continue

            # ---- target: nearest opposing liquidity with RR >= minimum
            opp = "low" if sell else "high"
            targets = [(p, nm) for nm, p, _ in levels_at(ready_ms, day_cache[day], day, opp)]
            for _, p in (pivots(m5, opp, 3, max(0, ready - 200), ready - 3) or []):
                targets.append((p, "5M SWING"))
            hh = [c for c in h1 if c["_t"] + H1_MS <= ready_ms][-100:]
            for _, p in pivots(hh, opp, 2):
                targets.append((p, "1H SWING"))
            tp = tp_label = None
            if sell:
                ok = sorted([x for x in targets if x[0] < entry], key=lambda x: -x[0])
                for p, nm in ok:
                    if (entry - (p + 0.2)) / risk >= s["min_rr"]:
                        tp, tp_label = p + 0.2, nm
                        break
                if tp is None:
                    tp, tp_label = entry - s["min_rr"] * risk, f"{s['min_rr']:g}R"
            else:
                ok = sorted([x for x in targets if x[0] > entry], key=lambda x: x[0])
                for p, nm in ok:
                    if ((p - 0.2) - entry) / risk >= s["min_rr"]:
                        tp, tp_label = p - 0.2, nm
                        break
                if tp is None:
                    tp, tp_label = entry + s["min_rr"] * risk, f"{s['min_rr']:g}R"
            rr = abs(tp - entry) / risk

            setup = {
                "id": f"{direction}-{int(t)}-{name.replace(' ', '_')}",
                "direction": direction, "level": name, "level_price": price,
                "sweep_ms": t, "ready_ms": ready_ms, "ready_idx": ready,
                "entry": entry, "sl": sl, "tp": tp, "rr": rr, "tp_label": tp_label,
                "bias": bias["bias"], "session": session_name(t, s),
                "status": "PENDING", "fill_ms": None, "exit_ms": None,
                "exit_price": None, "r": None,
            }

            # ---- find the fill (limit order at the FVG midpoint)
            fill_idx = None
            for q in range(ready + 1, n):
                if q - ready > s["expiry_candles"]:
                    break
                c = m5[q]
                if (c["high"] >= entry) if sell else (c["low"] <= entry):
                    fill_idx = q
                    break
            setup["_fill_idx"] = fill_idx
            if fill_idx is None:
                setup["status"] = "EXPIRED" if (n - 1 - ready) >= s["expiry_candles"] else "PENDING"
            raw.append(setup)

    # ---- one trade at a time + daily limits, in fill order
    raw.sort(key=lambda x: (x["_fill_idx"] is None, x["_fill_idx"] or 0, x["ready_ms"]))
    open_until = 0.0
    accepted = []
    for setup in raw:
        fi = setup.pop("_fill_idx")
        if fi is None:
            continue
        fill_time = m5[fi]["_t"]
        day = day_start(fill_time)
        todays = [a for a in accepted if day_start(a["fill_ms"] - M5_MS) == day]
        losses = [a for a in todays if a["status"] == "SL" and a["exit_ms"] and a["exit_ms"] <= fill_time]
        reason = None
        if fill_time < open_until:
            reason = "busy"
        elif len(todays) >= s["max_trades_day"]:
            reason = "daily trade limit"
        elif len(losses) >= s["max_losses_day"]:
            reason = "daily loss limit"
        elif no_trade_time(fill_time) or in_blackout(fill_time, s):
            reason = "no-trade time"
        if reason:
            setup["status"], setup["note"] = "CANCELLED", reason
            continue
        _simulate(setup, m5, fi, s)
        accepted.append(setup)
        open_until = setup["exit_ms"] if setup.get("exit_ms") else float("inf")

    setups = [x for x in raw]
    for x in setups:
        x.pop("_fill_idx", None)
        x.pop("ready_idx", None)
    setups.sort(key=lambda x: x["ready_ms"])
    result["setups"] = setups
    return result
