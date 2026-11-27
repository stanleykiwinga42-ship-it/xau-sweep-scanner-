"""One scanner pass: analyse, then turn changes into alerts + journal rows."""

from __future__ import annotations

from typing import Callable, Optional

from xs_engine import analyze, iso

KEEP_MS = 4 * 86_400_000


class Services:
    def __init__(self,
                 notify: Optional[Callable[..., object]] = None,
                 journal_add: Optional[Callable[[dict], object]] = None,
                 journal_update: Optional[Callable[[object, dict], object]] = None):
        self.notify = notify or (lambda *a, **k: None)
        self.journal_add = journal_add or (lambda trade: None)
        self.journal_update = journal_update or (lambda jid, fields: None)


def _line(s: dict) -> str:
    return (f"{s['direction']} @ {s['entry']:.2f} | SL {s['sl']:.2f} | "
            f"TP {s['tp']:.2f} ({s['tp_label']}) | RR {s['rr']:.2f}:1")


def run_tick(app: dict, saved: dict, m5: list, h1: list, services: Services,
             now_ms: float) -> tuple[dict, list[str]]:
    """Returns (new engine state, log lines)."""
    if saved.get("start_id") != app.get("start_id") or "start_ms" not in saved:
        saved = {"start_id": app.get("start_id"), "start_ms": now_ms, "alerted": {}}

    analysis = analyze(m5, h1, app.get("settings"), now_ms)
    start_ms = saved["start_ms"]
    alerted: dict = saved.setdefault("alerted", {})
    log: list[str] = []

    for s in analysis["setups"]:
        a = alerted.setdefault(s["id"], {"ts": s["ready_ms"]})
        d = s["direction"]
        status = s["status"]
        context = f"sweep of {s['level']} | bias {s['bias']} | {s['session']}"

        # 1) setup ready: the limit order level is known
        if (not a.get("ready") and s["ready_ms"] >= start_ms
                and status in ("PENDING", "OPEN", "TP", "SL", "BE")):
            text = f"{_line(s)} | {context}"
            services.notify(f"{d} LIMIT READY", text, direction=d)
            log.append("READY " + text)
            a["ready"] = True

        # 2) order filled: the trade is live
        if (not a.get("entry") and s["fill_ms"] and s["fill_ms"] >= start_ms
                and status in ("OPEN", "TP", "SL", "BE")):
            text = (f"{d} ENTRY @ {s['entry']:.2f} | SL {s['sl']:.2f} | "
                    f"TP {s['tp']:.2f} | RR {s['rr']:.2f}:1")
            services.notify(f"{d} ENTRY", text, direction=d)
            log.append(text)
            try:
                a["journal_id"] = services.journal_add({
                    "direction": d, "entry": s["entry"], "sl": s["sl"], "tp": s["tp"],
                    "rr": s["rr"], "status": "OPEN", "opened_at": iso(s["fill_ms"]),
                    "level": s["level"], "bias": s["bias"], "session": s["session"],
                    "tp_label": s["tp_label"],
                })
            except Exception as error:
                log.append(f"journal save failed: {error}")
            a["entry"] = True

        # 3) trade finished
        if a.get("entry") and not a.get("result") and status in ("TP", "SL", "BE"):
            r = s["r"]
            text = (f"{d} {status} @ {s['exit_price']:.2f} | RR {s['rr']:.2f}:1 | "
                    f"Result {r:+.2f}R")
            services.notify(f"{d} {status}", text, direction=d, result=status)
            log.append(text)
            try:
                services.journal_update(a.get("journal_id"), {
                    "status": status, "exit": s["exit_price"], "result_r": r,
                    "closed_at": iso(s["exit_ms"]),
                })
            except Exception as error:
                log.append(f"journal update failed: {error}")
            a["result"] = True

        # 4) the limit order never filled
        if (a.get("ready") and not a.get("entry") and not a.get("expired")
                and status in ("EXPIRED", "CANCELLED")):
            why = s.get("note") or "not filled in time"
            services.notify(f"{d} SETUP CANCELLED",
                            f"{d} limit @ {s['entry']:.2f} cancelled: {why}", direction=d)
            a["expired"] = True

    cutoff = now_ms - KEEP_MS
    for key in [k for k, v in alerted.items() if v.get("ts", 0) < cutoff]:
        del alerted[key]

    saved.update({
        "snapshot": {
            "bias": analysis["bias"], "levels": analysis["levels"], "atr": analysis["atr"],
            "price": analysis["price"], "session": analysis["session"],
            "killzone": analysis["killzone"], "last_candle": analysis["last_candle"],
            "setups": analysis["setups"][-30:],
        },
        "updated_at_ms": now_ms,
    })
    return saved, log
