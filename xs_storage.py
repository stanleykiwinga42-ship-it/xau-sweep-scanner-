"""Key/value store shared by the Streamlit app and the background monitor
(Postgres via DATABASE_URL; local JSON files only for testing)."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import xs_config as config

PREFIX = "xs_"
_FILE_DIR = Path(os.environ.get("SCANNER_DATA_DIR", "data"))


def using_database() -> bool:
    return bool(config.get("DATABASE_URL"))


def _connect():
    import psycopg2
    return psycopg2.connect(config.get("DATABASE_URL"), connect_timeout=10)


def _ensure_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("""CREATE TABLE IF NOT EXISTS kv_store (
                           key TEXT PRIMARY KEY,
                           value JSONB NOT NULL,
                           updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    conn.commit()


def read(key: str, default: Any = None) -> Any:
    key = PREFIX + key
    if using_database():
        conn = _connect()
        try:
            _ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM kv_store WHERE key = %s", (key,))
                row = cur.fetchone()
            return default if row is None else row[0]
        finally:
            conn.close()
    try:
        return json.loads((_FILE_DIR / f"{key}.json").read_text())
    except (FileNotFoundError, ValueError):
        return default


def write(key: str, value: Any) -> None:
    key = PREFIX + key
    if using_database():
        conn = _connect()
        try:
            _ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO kv_store (key, value, updated_at)
                       VALUES (%s, %s::jsonb, NOW())
                       ON CONFLICT (key) DO UPDATE
                       SET value = EXCLUDED.value, updated_at = NOW()""",
                    (key, json.dumps(value)))
            conn.commit()
        finally:
            conn.close()
        return
    _FILE_DIR.mkdir(parents=True, exist_ok=True)
    (_FILE_DIR / f"{key}.json").write_text(json.dumps(value, indent=2))


DEFAULT_APP_STATE = {"scanner_running": False, "start_id": None,
                     "started_at": None, "settings": {}}


def load_app_state() -> dict:
    return {**DEFAULT_APP_STATE, **(read("appState", None) or {})}


def save_app_state(state: dict) -> None:
    write("appState", state)


def load_engine_state() -> dict:
    return read("engineState", None) or {}


def save_engine_state(state: dict) -> None:
    write("engineState", state)


def load_journal() -> list[dict]:
    data = read("journal", [])
    return data if isinstance(data, list) else []


def journal_add(trade: dict) -> str:
    journal = load_journal()
    entry = {"id": uuid.uuid4().hex[:12], "symbol": "XAUUSD", **trade}
    journal.insert(0, entry)
    write("journal", journal)
    return entry["id"]


def journal_update(trade_id: str, fields: dict) -> None:
    if not trade_id:
        return
    journal = load_journal()
    for entry in journal:
        if entry.get("id") == trade_id:
            entry.update(fields)
            break
    write("journal", journal)


def journal_clear() -> None:
    write("journal", [])
