"""Are the sessions really running? (`jev health`)

A bot that stops silently looks exactly like a bot with nothing to do. This reads each
session's journal (read-only) and checks that the last closed candle was processed, that no
kill switch is active and that no order needs a human. It also gives the result so far against
buying and holding, so one command answers "how is it going?".
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .engine import ORDER_STATE_UNKNOWN, iso_utc
from .forward_report import external_flows, journal_sessions, remove_flows
from .journal import Journal
from .market.timeframes import floor_to_timeframe, timeframe_to_ms
from .metrics import format_number

logger = logging.getLogger(__name__)

GRACE_MS = 3_600_000  # time the bot has to process a candle after its close
RECENT_MS = 86_400_000
WAIT_STEP_S = 30.0
# Events of the last day that mean an order did not go as planned.
ORDER_PROBLEMS = ("order_rejected", "insufficient_funds", "booking_error", ORDER_STATE_UNKNOWN, "error")


@dataclass(frozen=True)
class SessionHealth:
    name: str  # file name of the journal
    mode: str  # paper | testnet | mainnet | ?
    symbol: str
    last_candle_ts: int | None
    start_equity: float
    equity: float
    hold_pct: float | None  # buying and holding over the same period
    invested_pct: float
    trades: int
    problems: list[str] = field(default_factory=list)
    missed: int = 0  # closed candles not processed yet

    @property
    def return_pct(self) -> float:
        return (self.equity / self.start_equity - 1) * 100 if self.start_equity > 0 else 0.0


def missed_candles(last_candle_ts: int | None, timeframe: str, now_ms: int) -> int:
    """Closed candles the session should have processed by now and has not."""
    tf_ms = timeframe_to_ms(timeframe)
    newest = floor_to_timeframe(now_ms - GRACE_MS, timeframe) - tf_ms  # open time of the last one due
    if last_candle_ts is None:
        return 1
    return max(0, (newest - last_candle_ts) // tf_ms)


def check_session(path: str | Path, now_ms: int | None = None) -> SessionHealth:
    now = int(time.time() * 1000) if now_ms is None else now_ms
    name = Path(path).name
    with Journal(str(path), read_only=True) as journal, journal.snapshot():
        sessions = journal_sessions(journal)
        curve = remove_flows(journal.equity_curve(), external_flows(journal))
        prices = journal.price_curve()
        trades = len(journal.trades())
        events = [e for e in journal.events() if e["ts"] >= now - RECENT_MS]
        state = (journal.load_state(f"engine:{sessions[0].key}") or {}) if len(sessions) == 1 else {}
    if len(sessions) != 1 or not curve:
        problem = "sin sesión guardada" if not sessions else "varias sesiones en un journal" if len(sessions) > 1 \
            else "todavía no procesó ninguna vela"
        return SessionHealth(name, "?", "?", None, 0.0, 0.0, None, 0.0, trades, [problem])
    session = sessions[0]
    portfolio = state.get("portfolio") or {}
    last = state.get("last_candle_ts")
    equity, price = curve[-1][1], prices[-1][1]
    problems = []
    missed = missed_candles(last, session.timeframe, now)
    if missed:
        problems.append(f"atrasado {missed} vela(s) de {session.timeframe}: última {iso_utc(last)}")
    if portfolio.get("halted_reason"):
        problems.append(f"detenido por {portfolio['halted_reason']}")
    for kind in ORDER_PROBLEMS:
        count = sum(1 for e in events if e["kind"] == kind)
        if count:
            problems.append(f"{count} evento(s) {kind} en 24 h")
    return SessionHealth(
        name=name, mode=session.label if session.mode == "live" else session.mode, symbol=session.symbol,
        last_candle_ts=last, start_equity=curve[0][1], equity=equity,
        hold_pct=(price / prices[0][1] - 1) * 100 if prices[0][1] > 0 else None,
        invested_pct=100 * float(portfolio.get("qty") or 0.0) * price / equity if equity > 0 else 0.0,
        trades=trades, problems=problems, missed=missed,
    )


def check_sessions(paths: Sequence[str | Path], wait_s: float = 0.0,
                   sleep: Callable[[float], None] = time.sleep) -> list[SessionHealth]:
    """Check every journal. A session that is behind gets up to ``wait_s`` to catch up: right
    after the computer wakes up, the bot and this check start at the same time."""
    sessions = [check_session(p) for p in paths]
    while wait_s > 0 and any(s.missed for s in sessions):
        pause = min(wait_s, WAIT_STEP_S)
        sleep(pause)
        wait_s -= pause
        sessions = [check_session(p) for p in paths]
    return sessions


def render_health(sessions: Sequence[SessionHealth]) -> str:
    def pct(value: float | None) -> str:
        return "n/d" if value is None else format_number(value, 2, signed=True) + " %"

    lines = []
    for mode in dict.fromkeys(s.mode for s in sessions):
        group = [s for s in sessions if s.mode == mode]
        for s in group:
            where = f"{format_number(s.invested_pct, 0)} % invertido" if s.invested_pct > 0 else "sin posición"
            lines.append(f"{mode:<8} {s.symbol:<10} {format_number(s.equity):>10}  {pct(s.return_pct):>9}  "
                         f"(comprar y mantener {pct(s.hold_pct)}) · {where} · {s.trades} ventas · "
                         f"última vela {iso_utc(s.last_candle_ts)}")
        start = sum(s.start_equity for s in group)
        if len(group) > 1 and start > 0:
            total = sum(s.equity for s in group)
            holds = [s for s in group if s.hold_pct is not None]
            hold = sum(s.start_equity * s.hold_pct for s in holds) / start if holds else None
            lines.append(f"{mode:<8} {'TOTAL':<10} {format_number(total):>10}  {pct((total / start - 1) * 100):>9}  "
                         f"(comprar y mantener {pct(hold)})")
        if mode == "testnet":
            lines.append("         La testnet ejecuta a precios ficticios: su resultado no es una ganancia ni una pérdida.")
    problems = [f"{s.name}: {p}" for s in sessions for p in s.problems]
    lines += [f"PROBLEMA {p}" for p in problems] or ["Todo en orden."]
    return "\n".join(lines)


def notify(message: str) -> bool:
    """macOS notification. The text goes as an argument, never inside the script."""
    if sys.platform != "darwin":
        return False
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Jev Trader"\nend run'
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", script, message], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("could not show the notification: %s", type(exc).__name__)
        return False
    return done.returncode == 0
