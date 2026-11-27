"""XAUUSD Sweep Scanner - Streamlit control panel.
The page only shows what the background monitor finds. Closing it does not stop the scanner."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import streamlit as st

import xs_notify as notify
import xs_storage as storage
from xs_engine import (DEFAULT_SETTINGS, iso, parse_blackouts, parse_window, to_ms)
from xs_runner import Services  # noqa: F401  (keeps imports honest for the monitor)

st.set_page_config(page_title="XAUUSD Sweep Scanner",
                   page_icon=":chart_with_upwards_trend:", layout="centered")


def age_seconds(iso_text):
    ms = to_ms(iso_text)
    return None if ms is None else datetime.now(timezone.utc).timestamp() - ms / 1000


def money(v):
    return "--" if v is None else f"{float(v):.2f}"


try:
    app = storage.load_app_state()
except Exception as error:
    st.error(f"Cannot reach the database: {error}")
    st.info("Check DATABASE_URL in the app secrets.")
    st.stop()

st.title("XAUUSD SWEEP SCANNER")
st.caption("Liquidity sweep + market structure shift + fair value gap retest, "
           "aligned with the 1H bias. Alerts go to your phone.")
if not storage.using_database():
    st.warning("No DATABASE_URL set: data is kept in a local file and the background "
               "monitor cannot see it. Add DATABASE_URL in the app secrets.")

tab_dash, tab_journal, tab_settings = st.tabs(["Dashboard", "Journal", "Settings"])


def controls(app: dict) -> None:
    running = bool(app.get("scanner_running"))
    a, b = st.columns(2)
    if a.button("START SCANNER", disabled=running, type="primary", use_container_width=True):
        app.update({"scanner_running": True, "start_id": datetime.now(timezone.utc).isoformat(),
                    "started_at": datetime.now(timezone.utc).isoformat()})
        storage.save_app_state(app)
        st.rerun()
    if b.button("STOP SCANNER", disabled=not running, use_container_width=True):
        app["scanner_running"] = False
        storage.save_app_state(app)
        st.rerun()
    if st.button("TEST NOTIFICATION"):
        outcome = notify.send("Test notification", "XAUUSD Sweep Scanner test alert", direction="BUY")
        (st.success if outcome["ok"] else st.error)(
            "Notification sent - check your phone." if outcome["ok"]
            else f"Notification failed: {outcome['message']}")
    if running:
        st.caption("Running in the background job. You can close this page.")


@st.fragment(run_every=10)
def live_panel() -> None:
    app = storage.load_app_state()
    saved = storage.load_engine_state()
    monitor = storage.read("monitorStatus", {}) or {}
    snap = saved.get("snapshot") if saved.get("start_id") == app.get("start_id") else None

    if app.get("scanner_running"):
        age = age_seconds(monitor.get("last_beat"))
        if age is None or age > 240:
            st.error("MONITOR OFFLINE - the background job is not reporting. "
                     "Check the Actions tab of your GitHub repository.")
        elif monitor.get("paused"):
            st.info("PAUSED - market closed (weekend).")
        else:
            st.success(f"SCANNING - monitor online (last check {int(age)} s ago)")
        if monitor.get("last_error"):
            st.warning(f"Last monitor error: {monitor['last_error']}")
    else:
        st.info("SCANNER STOPPED")

    if not snap:
        st.write("Waiting for the first scan...")
        return

    bias = snap["bias"]
    c1, c2, c3 = st.columns(3)
    c1.metric("XAUUSD", money(snap.get("price")))
    c2.metric("1H bias", bias["bias"])
    c3.metric("Session", snap["session"] + (" *" if snap.get("killzone") else ""))
    st.caption("* = inside a killzone (setups are only taken there). "
               f"5M ATR {money(snap.get('atr'))} | range mid {money(bias.get('mid'))}")

    st.subheader("ACTIVE SETUP")
    active = [s for s in snap["setups"] if s["status"] in ("PENDING", "OPEN")]
    with st.container(border=True):
        if active:
            s = active[-1]
            label = "TRADE ACTIVE" if s["status"] == "OPEN" else "LIMIT ORDER WAITING"
            st.markdown(f"### {s['direction']} - {label}")
            x1, x2, x3 = st.columns(3)
            x1.metric("Entry", money(s["entry"]))
            x2.metric("Stop Loss", money(s["sl"]))
            x3.metric("Take Profit", money(s["tp"]))
            st.caption(f"RR {s['rr']:.2f}:1 | target {s['tp_label']} | swept {s['level']} "
                       f"at {money(s['level_price'])} | bias {s['bias']}")
        else:
            st.markdown("**NO ACTIVE SETUP**")
            st.caption("Waiting for a liquidity sweep inside the London / New York killzone "
                       "that agrees with the 1H bias.")

    st.subheader("LIQUIDITY LEVELS")
    if snap["levels"]:
        st.dataframe(pd.DataFrame(snap["levels"]).rename(columns={"name": "Level", "price": "Price"}),
                     hide_index=True, use_container_width=True)
    else:
        st.write("Levels appear once the Asian session is complete.")

    st.subheader("RECENT SETUPS")
    rows = [{"Ready (UTC)": iso(s["ready_ms"]), "Dir": s["direction"], "Level": s["level"],
             "Entry": round(s["entry"], 2), "SL": round(s["sl"], 2), "TP": round(s["tp"], 2),
             "RR": round(s["rr"], 2), "Status": s["status"],
             "R": None if s["r"] is None else round(s["r"], 2)}
            for s in reversed(snap["setups"])]
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    else:
        st.write("No setups in the last 3 days of data.")


with tab_dash:
    controls(app)
    live_panel()

with tab_journal:
    st.subheader("Trading journal")
    journal = storage.load_journal()
    closed = [t for t in journal if t.get("status") in ("TP", "SL", "BE")]
    wins = sum(1 for t in closed if t["status"] == "TP")
    gains = sum(t.get("result_r", 0) for t in closed if t.get("result_r", 0) > 0)
    losses_r = -sum(t.get("result_r", 0) for t in closed if t.get("result_r", 0) < 0)
    total_r = sum(t.get("result_r", 0) for t in closed)
    a, b, c = st.columns(3)
    a.metric("Trades", len(journal))
    b.metric("Wins", wins)
    c.metric("Win rate", f"{wins / len(closed) * 100:.1f}%" if closed else "--")
    d, e = st.columns(2)
    d.metric("Total R", f"{total_r:+.2f}R")
    e.metric("Profit factor", f"{gains / losses_r:.2f}" if losses_r > 0 else ("inf" if gains > 0 else "--"))
    if journal:
        frame = pd.DataFrame(journal)
        wanted = ["opened_at", "direction", "entry", "sl", "tp", "rr", "status", "exit",
                  "result_r", "level", "session", "bias"]
        st.dataframe(frame[[col for col in wanted if col in frame.columns]],
                     hide_index=True, use_container_width=True)
    else:
        st.write("No trades yet.")
    sure = st.checkbox("I want to delete the whole journal")
    if st.button("DELETE JOURNAL", disabled=not sure):
        storage.journal_clear()
        st.rerun()

with tab_settings:
    st.subheader("Settings")
    cur = {**DEFAULT_SETTINGS, **(app.get("settings") or {})}
    enable_buy = st.toggle("Enable BUY setups", value=bool(cur["enable_buy"]))
    enable_sell = st.toggle("Enable SELL setups", value=bool(cur["enable_sell"]))
    require_bias = st.toggle("Trade only with the 1H bias", value=bool(cur["require_bias"]))
    use_pd = st.toggle("Sell from premium / buy from discount", value=bool(cur["use_premium_discount"]))
    use_be = st.toggle("Move stop to breakeven", value=bool(cur["use_breakeven"]))
    be_r = st.number_input("Breakeven at (R)", 0.5, 3.0, float(cur["breakeven_at_r"]), 0.1)
    min_rr = st.number_input("Minimum risk / reward", 1.0, 10.0, float(cur["min_rr"]), 0.1)
    london = st.text_input("London killzone (UTC)", cur["london_kz"])
    ny = st.text_input("New York killzone (UTC)", cur["ny_kz"])
    min_risk = st.number_input("Minimum stop distance ($)", 0.1, 50.0, float(cur["min_risk"]), 0.1)
    max_risk = st.number_input("Maximum stop distance ($)", 1.0, 100.0, float(cur["max_risk"]), 0.5)
    max_trades = st.number_input("Max trades per day", 1, 20, int(cur["max_trades_day"]), 1)
    max_losses = st.number_input("Stop after losses per day", 1, 10, int(cur["max_losses_day"]), 1)
    expiry = st.number_input("Cancel unfilled limit after (5M candles)", 3, 60, int(cur["expiry_candles"]), 1)
    blackout_text = st.text_area("News blackout windows (UTC), one per line: 2026-10-14 12:30-13:30",
                                 cur.get("blackout_text", ""))
    if st.button("SAVE SETTINGS", type="primary"):
        if not (parse_window(london) and parse_window(ny)):
            st.error("Killzones must look like 07:00-10:30")
        else:
            app["settings"] = {
                "enable_buy": enable_buy, "enable_sell": enable_sell, "require_bias": require_bias,
                "use_premium_discount": use_pd, "use_breakeven": use_be, "breakeven_at_r": float(be_r),
                "min_rr": float(min_rr), "london_kz": london.strip(), "ny_kz": ny.strip(),
                "min_risk": float(min_risk), "max_risk": float(max_risk),
                "max_trades_day": int(max_trades), "max_losses_day": int(max_losses),
                "expiry_candles": int(expiry), "blackout_text": blackout_text,
                "blackouts": parse_blackouts(blackout_text),
            }
            storage.save_app_state(app)
            st.success("Settings saved. The monitor uses them on its next check.")
