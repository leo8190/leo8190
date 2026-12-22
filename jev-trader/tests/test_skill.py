"""Tests for `jev skill`: Jev's live forecasts against what the market did next."""

from __future__ import annotations

import random

import pytest

from jev.journal import Journal
from jev.models import Candle, Decision
from jev.skill import (NOT_ENOUGH, SKILLED, UNSKILLED, Forecast, Scored, auc, evaluate_skill, read_forecasts,
                       render_skill, score)
from test_jev_engine import flat, jev_payload, make_engine, ok, snapshot

T0 = 1_767_225_600_000
H = 3_600_000


def forecast(k: int = 0, p_buy: float = 0.5, stop: float = 2.0, tp: float = 4.0) -> Forecast:
    return Forecast(T0 + k * H, 100.0, p_buy, 0.4, 0.4, stop, tp, 0.3)


def candle(k: int, low: float = 99.5, high: float = 100.5, close: float = 100.0) -> Candle:
    return Candle(timestamp=T0 + k * H, open=100.0, high=high, low=low, close=close, volume=1.0)


def test_reads_the_forecasts_that_the_real_engine_writes(tmp_path):
    engine, _ = make_engine(ok(jev_payload(p=0.82, tp_first=0.6, stop_first=0.3)))
    snap = snapshot(atr_pct=0.8)
    with Journal(str(tmp_path / "j.sqlite3")) as journal:
        journal.record_decision(snap, engine.decide(snap, flat()), None)
        later = snap.model_copy(update={"timestamp": snap.timestamp + H})
        journal.record_decision(later, Decision.hold("no forecast here", "rules"), None)
        found = read_forecasts(journal, "BTC/USDT")
        assert read_forecasts(journal, "ETH/USDT") == []
    assert len(found) == 1
    f = found[0]
    assert (f.ts, f.price) == (snap.timestamp, snap.price)
    assert (f.p_buy, f.p_tp, f.p_stop) == pytest.approx((0.82, 0.6, 0.3))
    assert (f.stop_pct, f.take_profit_pct, f.cost_pct) == pytest.approx((1.6, 3.2, 0.3))


@pytest.mark.parametrize("change, tp_first, stop_first, net", [
    ({3: {"high": 104.0}, 5: {"low": 90.0}}, True, False, 4.0 - 0.3),  # only the first touch counts
    ({3: {"low": 98.0}, 5: {"high": 110.0}}, False, True, -2.0 - 0.3),
    ({4: {"low": 97.0, "high": 105.0}}, False, True, -2.0 - 0.3),  # both in one candle: stop first
    ({12: {"close": 101.0, "high": 101.0}}, False, False, 1.0 - 0.3),  # neither: closes at the horizon
])
def test_outcome_is_the_first_level_touched(change, tp_first, stop_first, net):
    candles = [candle(k, **change.get(k, {})) for k in range(14)]
    (row,) = score([forecast()], candles, H)
    assert (row.tp_first, row.stop_first) == (tp_first, stop_first)
    assert row.net_pct == pytest.approx(net)


def test_forecasts_without_their_whole_window_are_left_out():
    candles = [candle(k) for k in range(14)]
    assert len(score([forecast(0), forecast(1), forecast(2)], candles, H)) == 2  # the third needs candle 14
    assert score([forecast(0)], [c for c in candles if c.timestamp != T0 + 6 * H], H) == []


def test_auc():
    assert auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
    assert auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == 0.0
    assert auc([0.5, 0.5, 0.5, 0.5], [False, True, False, True]) == 0.5  # ties count half
    assert auc([0.1, 0.4, 0.35, 0.8], [False, False, True, True]) == pytest.approx(0.75)
    assert auc([0.1, 0.2], [True, True]) is None


def rows(n: int, knows: float, seed: int = 4) -> list[Scored]:
    """Forecasts whose probability follows the outcome a ``knows`` share of the time."""
    rng, out = random.Random(seed), []
    for k in range(n):
        good = rng.random() < 0.5
        seen = good if rng.random() < knows else rng.random() < 0.5
        out.append(Scored(forecast(k, p_buy=0.6 + rng.random() / 10 if seen else 0.3), good, not good, 2.0 if good else -2.0))
    return out


def test_verdict_separates_skill_from_luck():
    good, lucky = evaluate_skill(rows(960, 0.6), H), evaluate_skill(rows(960, 0.0), H)
    assert good.verdict == SKILLED and good.auc_low > 0.5 and good.windows == 80
    assert lucky.verdict == UNSKILLED and lucky.auc_low < 0.5 < lucky.auc_high
    assert good.mean_net_liked_pct > good.mean_net_pct
    assert "NO ACIERTA" in render_skill(lucky) and "0,50 = azar" in render_skill(lucky)


def test_a_second_coin_on_the_same_days_adds_no_certainty():
    one = rows(960, 0.3)
    alone, twice = evaluate_skill(one, H), evaluate_skill([r for r in one for _ in range(2)], H)
    assert (twice.windows, twice.auc) == (alone.windows, pytest.approx(alone.auc))
    assert (twice.auc_low, twice.auc_high) == pytest.approx((alone.auc_low, alone.auc_high))


def test_overlapping_forecasts_do_not_count_as_a_sample():
    report = evaluate_skill(rows(300, 1.0), H)  # a perfect forecaster, but only 25 separate windows
    assert report.windows == 25 and report.verdict == NOT_ENOUGH
    empty = evaluate_skill([], H)
    assert empty.verdict == NOT_ENOUGH and "n/d" in render_skill(empty)
