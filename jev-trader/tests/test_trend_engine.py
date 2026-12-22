"""Tests for the daily trend engine: breakout models, sizing, no-trade band and the shadow."""

from __future__ import annotations

import math
import random
import statistics

import pytest

from jev.brain.trend_engine import (LOOKBACKS, TrendDecisionEngine, TrendParams, annualized_volatility_pct,
                                    breakout_is_long)
from jev.models import Action, Decision, IndicatorSet, MarketSnapshot, PortfolioView


def snapshot(closes: list[float]) -> MarketSnapshot:
    return MarketSnapshot(symbol="BTC/USDT", timeframe="1d", timestamp=1_767_225_600_000, price=closes[-1],
                          indicators=IndicatorSet(), recent_closes=closes[-20:], closes=closes)


def view(weight: float = 0.0, equity: float = 1000.0) -> PortfolioView:
    value = weight * equity
    return PortfolioView(quote_currency="USDT", base_currency="BTC", cash=equity - value, base_qty=value / 100,
                         equity=equity, position_value=value, avg_entry_price=100.0 if value else None)


def walk(n: int, seed: int, drift: float = 0.0, noise: float = 0.03) -> list[float]:
    rng, out = random.Random(seed), [100.0]
    for _ in range(n - 1):
        out.append(out[-1] * math.exp(rng.gauss(drift, noise)))
    return out


def reference_is_long(closes: list[float], lookback: int) -> bool:
    """The published rule written as plainly as possible (windows recomputed every day)."""
    is_long, stop = False, 0.0
    for i in range(lookback - 1, len(closes)):
        window = closes[i - lookback + 1:i + 1]
        middle = (max(window) + min(window)) / 2
        if is_long:
            stop = max(stop, middle)
            if closes[i] <= stop:
                is_long = False
        elif closes[i] == max(window) and max(window) > min(window):
            is_long, stop = True, middle
    return is_long


# ---------------------------------------------------------------------------- models


@pytest.mark.parametrize("seed", range(6))
def test_breakout_matches_a_plain_implementation_of_the_rule(seed):
    closes = [round(c, 1) for c in walk(420, seed, drift=0.001)]  # rounding creates ties
    for lookback in (5, 20, 90, 360):
        for end in range(1, len(closes) + 1, 7):
            assert breakout_is_long(closes[:end], lookback) == reference_is_long(closes[:end], lookback)


def test_breakout_needs_a_full_window_and_a_real_range():
    rising = [100.0 + i for i in range(30)]
    assert not breakout_is_long(rising[:19], 20)
    assert breakout_is_long(rising[:20], 20)
    assert not breakout_is_long([100.0] * 50, 20)  # a flat market is not a breakout
    assert not breakout_is_long([], 5)


def test_breakout_exits_at_the_trailing_middle_and_the_stop_never_goes_down():
    up = [100.0 + i for i in range(20)]  # up to 119: the next channel starts at 116
    assert breakout_is_long(up + [117.6], 5)
    assert not breakout_is_long(up + [117.5], 5)  # (119 + 116) / 2: touching the stop exits
    sideways = [5.0, 6.0, 7.0, 8.0, 10.0, 9.9, 9.0, 9.6, 9.6, 9.55]  # stop 9.5 since the 9th close
    assert breakout_is_long(sideways, 5)
    assert not breakout_is_long(sideways + [9.47], 5)  # the middle fell to 9.3, the stop did not


def test_volatility_is_the_annualized_sample_stdev_of_daily_log_returns():
    closes = walk(200, 3)
    tail = closes[-91:]
    expected = statistics.stdev(math.log(b / a) for a, b in zip(tail, tail[1:])) * math.sqrt(365) * 100
    assert annualized_volatility_pct(closes, 90, 60) == pytest.approx(expected)
    assert annualized_volatility_pct(closes[:60], 90, 60) is None  # 59 returns
    assert annualized_volatility_pct(closes[:61], 90, 60) is not None


# ---------------------------------------------------------------------------- decisions


def test_strong_trend_targets_the_volatility_scaled_weight():
    closes = walk(500, 1, drift=0.02, noise=0.02)
    volatility = annualized_volatility_pct(closes, 90, 60)
    votes = sum(reference_is_long(closes, n) for n in LOOKBACKS)
    decision = TrendDecisionEngine().decide(snapshot(closes), view())
    assert decision.action is Action.BUY and votes >= 7
    assert decision.target_weight == pytest.approx(votes / 9 * 25 / volatility)
    assert decision.confidence == pytest.approx(votes / 9)
    assert decision.stop_loss_pct is None and decision.source == "trend"


def test_calm_market_never_uses_leverage():
    closes = [100.0 * 1.001 ** i for i in range(400)]  # no volatility at all
    decision = TrendDecisionEngine().decide(snapshot(closes), view())
    assert decision.action is Action.BUY and decision.target_weight == 1.0


def test_position_is_left_alone_inside_the_band_and_moved_outside_it():
    closes = walk(500, 1, drift=0.02, noise=0.02)
    engine = TrendDecisionEngine()
    target = engine.decide(snapshot(closes), view()).target_weight
    assert engine.decide(snapshot(closes), view(target * 0.85)).action is Action.HOLD
    assert engine.decide(snapshot(closes), view(target * 1.15)).action is Action.HOLD
    more = engine.decide(snapshot(closes), view(target * 0.75))
    less = engine.decide(snapshot(closes), view(target * 1.25))
    assert more.action is Action.BUY and more.target_weight == pytest.approx(target)
    assert less.action is Action.SELL and less.size_pct == pytest.approx(0.2)


def test_no_breakout_left_sells_everything_or_stays_flat():
    closes = walk(400, 2, drift=-0.02, noise=0.01)
    engine = TrendDecisionEngine()
    assert engine.decide(snapshot(closes), view()).action is Action.HOLD
    decision = engine.decide(snapshot(closes), view(0.02))  # however small the position is
    assert decision.action is Action.SELL and decision.target_weight == 0 and decision.size_pct == 1.0


def test_unknown_volatility_and_bad_data_hold():
    engine = TrendDecisionEngine()
    assert engine.decide(snapshot([100.0 + i for i in range(40)]), view()).action is Action.HOLD
    broken = engine.decide(snapshot([100.0] * 99 + [0.0]), view())
    assert broken.action is Action.HOLD and broken.source == "fallback"


def test_decision_depends_only_on_the_closes_so_a_restart_changes_nothing():
    closes = walk(999, 5, drift=0.001)
    used = TrendDecisionEngine(TrendParams())
    for end in range(900, 999):
        used.decide(snapshot(closes[:end]), view())
    assert used.decide(snapshot(closes), view()) == TrendDecisionEngine().decide(snapshot(closes), view())


# ---------------------------------------------------------------------------- shadow


class Shadow:
    name = "jev"

    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.views = error, []

    def decide(self, snap, portfolio) -> Decision:
        self.views.append(portfolio)
        if self.error:
            raise self.error
        return Decision(action=Action.SELL, confidence=1.0, size_pct=1.0, reasoning="p_buy=0.10", source="jev",
                        model="jev-1", latency_ms=300, input_tokens=900, output_tokens=5, cost_usd=0.00004)


def test_shadow_forecast_is_recorded_but_cannot_change_the_trade():
    closes = walk(500, 1, drift=0.02, noise=0.02)
    shadow = Shadow()
    plain = TrendDecisionEngine().decide(snapshot(closes), view(0.01))
    watched = TrendDecisionEngine(shadow=shadow).decide(snapshot(closes), view(0.01))
    trade = {"action", "confidence", "size_pct", "target_weight", "stop_loss_pct", "take_profit_pct", "source"}
    assert plain.model_dump(include=trade) == watched.model_dump(include=trade)
    assert watched.reasoning.startswith(plain.reasoning) and "p_buy=0.10" in watched.reasoning
    assert watched.cost_usd == 0.00004 and watched.model == "jev-1" and watched.input_tokens == 900
    assert not shadow.views[0].in_position  # always the same question: would you buy now?


def test_a_broken_shadow_never_stops_a_trade():
    closes = walk(500, 1, drift=0.02, noise=0.02)
    decision = TrendDecisionEngine(shadow=Shadow(RuntimeError("boom"))).decide(snapshot(closes), view())
    assert decision.action is Action.BUY and decision.source == "trend"
