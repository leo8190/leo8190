"""Tests for `jev health`: is each session up to date, and how is it doing?"""

from __future__ import annotations

import pytest

from jev import health
from jev.config import load_settings
from jev.engine import TradingEngine
from jev.execution.paper import PaperBroker
from jev.health import check_session, check_sessions, missed_candles, notify, render_health
from jev.journal import Journal
from jev.models import Action, Candle, Decision

DAY = 86_400_000
HOUR = 3_600_000
T0 = 1_767_225_600_000  # 2026-01-01T00:00Z


class Market:
    """Daily candles; the clock is the close of the last one."""

    def __init__(self, closes: list[float]) -> None:
        self.candles = [Candle(timestamp=T0 + i * DAY, open=c, high=c, low=c, close=c, volume=1.0)
                        for i, c in enumerate(closes)]

    def fetch_candles(self, symbol, timeframe, limit):
        return self.candles[-limit:]

    def now_ms(self) -> int:
        return self.candles[-1].timestamp + DAY


class Always:
    name = "always"

    def __init__(self, weight: float) -> None:
        self.weight = weight

    def decide(self, snapshot, view) -> Decision:
        if view.in_position:
            return Decision.hold("wait", source="trend")
        return Decision(action=Action.BUY, confidence=0.5, target_weight=self.weight, source="trend")


def session(path, closes=(100.0, 100.0, 110.0), weight=0.5, state_key="paper:binance:BTC/USDT:1d") -> int:
    """Runs one step per close; returns the time right after the last one."""
    settings = load_settings(env={"JEV_FEE_PCT": "0", "JEV_SLIPPAGE_PCT": "0"}, engine="trend")
    market = Market(list(closes))
    everything = market.candles
    with Journal(str(path)) as journal:
        engine = TradingEngine(settings, market, PaperBroker("BTC/USDT", 1000.0, 0.0, 0.0), Always(weight), journal,
                               state_key=state_key)
        for n in range(1, len(everything) + 1):
            market.candles = everything[:n]
            engine.step()
    return market.now_ms()


def test_missed_candles_counts_only_what_is_overdue():
    last = T0  # the candle of January 1st, processed at its close
    assert missed_candles(last, "1d", T0 + DAY) == 0
    assert missed_candles(last, "1d", T0 + 2 * DAY + HOUR - 1) == 0  # one hour to process the next
    assert missed_candles(last, "1d", T0 + 2 * DAY + HOUR) == 1
    assert missed_candles(last, "1d", T0 + 5 * DAY + HOUR) == 4
    assert missed_candles(None, "1d", T0) == 1


def test_healthy_session_reports_its_result_against_holding(tmp_path):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    now = session(path)
    s = check_session(path, now)
    assert s.problems == [] and (s.mode, s.symbol) == ("paper", "BTC/USDT")
    assert s.return_pct == pytest.approx(5.0) and s.hold_pct == pytest.approx(10.0)
    assert s.invested_pct == pytest.approx(100 * 550 / 1050)
    text = render_health([s])
    assert "Todo en orden." in text and "+5,00 %" in text and "TOTAL" not in text


def test_a_stopped_session_is_a_problem(tmp_path):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    now = session(path)
    s = check_session(path, now + 3 * DAY)
    assert len(s.problems) == 1 and "atrasado 2 vela(s)" in s.problems[0]
    assert "PROBLEMA jev_trend_btcusdt.sqlite3" in render_health([s])


def test_kill_switch_and_failed_orders_are_problems(tmp_path):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    now = session(path, closes=(100.0, 100.0, 60.0), weight=1.0)  # -40 %: beyond both limits
    with Journal(str(path)) as journal:
        journal.record_event(now, "order_rejected", "buy: rejected")
        journal.record_event(now - 2 * DAY, "insufficient_funds", "old news")
    problems = check_session(path, now).problems
    assert any("detenido por max_drawdown" in p for p in problems)
    assert any("1 evento(s) order_rejected" in p for p in problems)
    assert not any("insufficient_funds" in p for p in problems)


def test_journal_without_a_session_is_a_problem(tmp_path):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    Journal(str(path)).close()
    s = check_session(path, T0)
    assert s.problems == ["sin sesión guardada"] and "PROBLEMA" in render_health([s])


def test_total_adds_the_pairs_of_each_mode(tmp_path):
    a, b, c = (tmp_path / f"jev_trend_{n}.sqlite3" for n in "abc")
    now = session(a)
    session(b, closes=(100.0, 100.0, 90.0), state_key="paper:binance:ETH/USDT:1d")
    session(c, state_key="live:testnet:binance:BTC/USDT:1d")
    text = render_health([check_session(p, now) for p in (a, b, c)])
    assert text.count("TOTAL") == 1 and "2.000,00" in text  # +5 % and -5 % cancel out
    assert "testnet" in text


def test_a_testnet_result_is_never_presented_as_a_profit(tmp_path):
    # Its orders fill at made-up prices: a BTC bought 17 % below the market is not a gain.
    paper, testnet = tmp_path / "jev_trend_a.sqlite3", tmp_path / "jev_trend_b.sqlite3"
    now = session(paper)
    session(testnet, state_key="live:testnet:binance:BTC/USDT:1d")
    assert "precios ficticios" in render_health([check_session(testnet, now)])
    assert "precios ficticios" not in render_health([check_session(paper, now)])


def test_notification_text_is_an_argument_and_never_part_of_the_script(monkeypatch):
    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(health.sys, "platform", "darwin")
    monkeypatch.setattr(health.subprocess, "run", lambda args, **kw: calls.append(args) or Done())
    text = 'x" & (do shell script "id") & "'
    assert notify(text) is True
    assert calls[0][-1] == text and text not in calls[0][2]
    monkeypatch.setattr(health.sys, "platform", "linux")
    assert notify(text) is False and len(calls) == 1


def test_a_session_that_is_catching_up_is_given_time(tmp_path, monkeypatch):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    now = session(path)
    monkeypatch.setattr(health.time, "time", lambda: (now + DAY + 2 * HOUR) / 1000)  # one candle behind
    pauses = []

    def catch_up(seconds):
        pauses.append(seconds)
        if len(pauses) == 2:
            with Journal(str(path)) as journal:
                (key,) = journal.state_keys("engine:")
                state = journal.load_state(key)
                journal.save_state(key, state | {"last_candle_ts": state["last_candle_ts"] + DAY})

    assert check_sessions([path])[0].missed == 1  # without --wait the answer is immediate
    assert check_sessions([path], wait_s=600, sleep=catch_up)[0].problems == [] and len(pauses) == 2


def test_waiting_ends_and_healthy_sessions_are_not_waited_for(tmp_path, monkeypatch):
    path = tmp_path / "jev_trend_btcusdt.sqlite3"
    now = session(path)
    pauses = []
    monkeypatch.setattr(health.time, "time", lambda: (now + DAY + 2 * HOUR) / 1000)
    assert check_sessions([path], wait_s=45, sleep=pauses.append)[0].missed == 1 and pauses == [30.0, 15.0]
    monkeypatch.setattr(health.time, "time", lambda: now / 1000)
    assert check_sessions([path], wait_s=45, sleep=lambda s: pytest.fail("waited"))[0].problems == []
