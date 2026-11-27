"""Twelve Data candles for XAU/USD."""

from __future__ import annotations

import requests

import xs_config as config

BASE = "https://api.twelvedata.com"
SYMBOL = "XAU/USD"


def _key() -> str:
    key = config.get("TWELVE_DATA_API_KEY")
    if not key:
        raise RuntimeError("TWELVE_DATA_API_KEY is not configured")
    return key


def fetch_candles(interval: str, outputsize: int) -> list[dict]:
    """interval '5min' or '1h'. Oldest first, UTC 'YYYY-MM-DD HH:MM:SS'."""
    response = requests.get(
        f"{BASE}/time_series",
        params={"symbol": SYMBOL, "interval": interval, "outputsize": outputsize,
                "timezone": "UTC", "apikey": _key()},
        timeout=25)
    data = response.json()
    if "values" not in data:
        raise RuntimeError(f"Unable to obtain candle data: {data.get('message', data)}")
    return [{"time": r["datetime"], "open": float(r["open"]), "high": float(r["high"]),
             "low": float(r["low"]), "close": float(r["close"])}
            for r in reversed(data["values"])]
