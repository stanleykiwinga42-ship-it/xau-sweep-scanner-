"""
Background monitor for the XAUUSD Sweep Scanner - runs with the app closed.
Started by GitHub Actions (monitor.yml). Run locally with:  python monitor.py
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import xs_market as market
import xs_notify as notify
import xs_storage as storage
from xs_engine import to_ms
from xs_runner import Services, run_tick

POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "60"))
MONITOR_MINUTES = float(os.environ.get("MONITOR_MINUTES", "345"))
PAUSE_WEEKEND = os.environ.get("WEEKEND_PAUSE", "on").lower() != "off"
H1_REFRESH_SECONDS = 600

_h1_cache = {"at": 0.0, "data": []}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def market_paused(now: datetime | None = None) -> bool:
    """Gold is closed from Friday ~22:00 UTC to Sunday ~22:00 UTC."""
    if not PAUSE_WEEKEND:
        return False
    now = now or datetime.now(timezone.utc)
    day, hour = now.weekday(), now.hour
    return day == 5 or (day == 4 and hour >= 22) or (day == 6 and hour < 22)


def alert(title, message, direction=None, result=None):
    outcome = notify.send(title, message, direction=direction, result=result)
    if not outcome["ok"]:
        print("ALERT FAILED:", outcome["message"], flush=True)
    return outcome


SERVICES = Services(notify=alert, journal_add=storage.journal_add,
                    journal_update=storage.journal_update)


def beat(**fields) -> None:
    storage.write("monitorStatus", {"last_beat": now_iso(), **fields})


def hourly() -> list:
    if time.time() - _h1_cache["at"] > H1_REFRESH_SECONDS or not _h1_cache["data"]:
        _h1_cache["data"] = market.fetch_candles("1h", 300)
        _h1_cache["at"] = time.time()
    return _h1_cache["data"]


def step() -> float:
    app = storage.load_app_state()
    if not app.get("scanner_running"):
        beat(running=False, note="scanner stopped")
        return 30
    if market_paused():
        beat(running=True, paused=True, note="market closed (weekend)")
        return 300

    m5 = market.fetch_candles("5min", 900)
    h1 = hourly()
    saved = storage.load_engine_state()
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    state, lines = run_tick(app, saved, m5, h1, SERVICES, now_ms)
    storage.save_engine_state(state)
    beat(running=True, paused=False, last_tick=now_iso(), last_error=None)
    for line in lines:
        print(now_iso(), line, flush=True)
    return POLL_SECONDS


def main() -> None:
    deadline = time.time() + MONITOR_MINUTES * 60
    print(f"monitor started for {MONITOR_MINUTES:g} min (poll {POLL_SECONDS:g}s)", flush=True)
    while time.time() < deadline:
        try:
            wait = step()
        except Exception as error:
            print("tick failed:", error, flush=True)
            try:
                beat(running=True, last_error=str(error))
            except Exception:
                pass
            wait = max(POLL_SECONDS, 30)
        time.sleep(wait)
    print("monitor window finished - the next scheduled run continues", flush=True)


if __name__ == "__main__":
    main()
