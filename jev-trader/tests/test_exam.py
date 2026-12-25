"""The exam's own rules: universe without look-ahead, delistings, costs of holding, alpha."""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

import pytest

from jev.config import load_settings
from jev.evaluate import _Sleeve
from jev.exam import (DAY_MS, Series, alpha_beta, alpha_interval, chain, combine, load_coinmetrics_btc, load_klines,
                      run_period, split_series, summarize, to_ms, tradable, universe, verdict, won)
from jev.models import Candle

START = date(2024, 1, 1)


class SerialPool:
    map = staticmethod(map)


def make(symbol: str, days: int, volume: float = 1.0, seed: int = 1, start: date = START) -> Series:
    rng, price, candles = random.Random(seed), 100.0, []
    for i in range(days):
        close = price * math.exp(rng.gauss(0.001, 0.03))
        candles.append(Candle(timestamp=to_ms(start) + i * DAY_MS, open=price, high=max(price, close),
                              low=min(price, close), close=close, volume=1.0))
        price = close
    return Series(symbol, candles, [volume] * days)


@pytest.mark.parametrize("symbol, ok", [
    ("SOL/USDT", True), ("JUP/USDT", True), ("SYRUP/USDT", True), ("BTC/USDT", False), ("ETH/USDT", False),
    ("ADAUP/USDT", False), ("BNBBEAR/USDT", False), ("BULL/USDT", False), ("USDC/USDT", False), ("WBTC/USDT", False)])
def test_tradable(symbol, ok):
    assert tradable(symbol) is ok


def test_a_long_hole_ends_the_series_and_a_short_one_does_not():
    s = make("LUNA/USDT", 20)
    short = [c for i, c in enumerate(s.candles) if i not in (5, 6, 7)]
    long = [c for i, c in enumerate(s.candles) if i not in (5, 6, 7, 8)]
    assert len(split_series("X/USDT", short, [1.0] * 17)) == 1
    assert [len(x.candles) for x in split_series("X/USDT", long, [1.0] * 16)] == [5, 11]


def test_universe_ranks_by_past_volume_only():
    day = START + timedelta(days=399)
    big, small = make("BIG/USDT", 500, 9.0), make("SMALL/USDT", 500, 5.0)
    small.quote_volume[400:] = [1e9] * 100  # after the selection: must not count
    young = make("NEW/USDT", 200, 99.0, start=START + timedelta(days=100 + 0))
    gone = make("GONE/USDT", 399, 99.0)  # its last candle is the day before
    dies = make("DIES/USDT", 401, 7.0)  # delisted the day after: must stay in
    picked = universe([small, young, gone, dies, big, make("BTC/USDT", 500, 1e12)], day)
    assert [s.symbol for s in picked] == ["BIG/USDT", "DIES/USDT", "SMALL/USDT"]
    assert [s.symbol for s in universe([small, big], day, top=1)] == ["BIG/USDT"]


def test_minimum_history_counts_the_selection_day():
    day = START + timedelta(days=360)
    assert universe([make("A/USDT", 361)], day)
    assert not universe([make("A/USDT", 361)], day - timedelta(days=1))


def test_delisted_coin_is_sold_with_costs_in_both_portfolios():
    alive = _Sleeve({1: 100.0, 2: 100.0, 3: 100.0}, {1: 10.0, 2: 10.0, 3: 10.0}, {1: 0.0, 2: 0.0, 3: 0.0}, 0)
    dead = _Sleeve({1: 50.0, 2: 60.0}, {1: 4.0, 2: 2.0}, {1: 0.0, 2: 0.5}, 3)
    c = combine(["A", "D"], [alive, dead], 0.01)
    assert c.delisted == ["D"] and c.orders == 3
    assert c.equity == pytest.approx([1.0, (1 + 1.2) / 2, (1 + 1.2 * (1 - 0.01 * 0.5)) / 2])
    assert c.hold == pytest.approx([1.0, (0.99 + 0.495) / 2, (0.99 + 0.495 * 0.99) / 2])
    assert c.invested[1] == pytest.approx(0.6 / 2.2) and c.invested[2] == 0


def test_alpha_and_beta_are_recovered_and_the_interval_covers_them():
    rng = random.Random(3)
    hold = [rng.gauss(0, 0.04) for _ in range(800)]
    exact = [0.0002 + 0.25 * x for x in hold]
    alpha, beta = alpha_beta(exact, hold)
    assert (alpha, beta) == pytest.approx((7.3, 0.25))
    assert alpha_interval(exact, hold, resamples=200) == pytest.approx((7.3, 7.3))
    noisy = [y + rng.gauss(0, 0.005) for y in exact]
    low, high = alpha_interval(noisy, hold, resamples=500)
    assert low < alpha_beta(noisy, hold)[0] < high


def test_run_period_starts_flat_on_the_selection_day_and_reads_no_later_data():
    settings = load_settings({}, None, engine="trend")
    day, end = START + timedelta(days=399), START + timedelta(days=450)
    coins = [make("A/USDT", 500, seed=1), make("B/USDT", 500, seed=2)]
    c = run_period(SerialPool, coins, day, end, settings)
    assert c.times[0] == to_ms(day) + DAY_MS and len(c.times) == 52
    assert c.equity[0] == c.hold[0] == 1.0 and c.invested[0] == 0.0
    p = [[x.close for x in s.candles[399:451]] for s in coins]
    assert c.hold[-1] == pytest.approx(sum(q[-1] / q[0] for q in p) / 2 * (1 - 0.0015))
    cut = [Series(s.symbol, s.candles[:451], s.quote_volume[:451]) for s in coins]
    assert run_period(SerialPool, cut, day, end, settings) == c
    twice = chain([c, c])
    assert twice.equity[-1] == pytest.approx(c.equity[-1] ** 2) and len(twice.times) == 103
    assert summarize(c)["from"] == "2025-02-03"


@pytest.mark.parametrize("base, double, expected", [
    ({"return_pct": 5, "hold_return_pct": 9, "alpha_pct": 3, "alpha_low_pct": 1}, 4, "no le gana"),
    ({"return_pct": -5, "hold_return_pct": -50, "alpha_pct": -1, "alpha_low_pct": -9}, -6, "no le gana"),
    ({"return_pct": 5, "hold_return_pct": -50, "alpha_pct": 3, "alpha_low_pct": -1}, 4, "no demostrado"),
    ({"return_pct": 5, "hold_return_pct": -50, "alpha_pct": 3, "alpha_low_pct": 1}, -1, "no demostrado"),
    ({"return_pct": 5, "hold_return_pct": -50, "alpha_pct": 3, "alpha_low_pct": 1}, 4, "le gana")])
def test_verdict_follows_the_protocol(base, double, expected):
    assert verdict(base, {"return_pct": double}) == expected


def test_loaders(tmp_path):
    (tmp_path / "SOLUSDT.csv").write_text(
        "timestamp,open,high,low,close,volume,quote_volume\n0,1,2,1,2,5,8\n86400000,2,2.9,2,3,-5,12\n")
    (s,) = load_klines(tmp_path)
    assert s.symbol == "SOL/USDT" and s.quote_volume == [8.0, 12.0] and s.candles[1].high == 3
    path = tmp_path / "btc.csv"
    path.write_text("time,PriceUSD\n2010-07-16,\n2010-07-17,0.05\n2010-07-18,0.08\n2010-07-19,0.07\n")
    btc = load_coinmetrics_btc(path)
    assert [(c.open, c.close) for c in btc.candles] == [(0.05, 0.08), (0.08, 0.07)]
    assert btc.candles[0].timestamp == to_ms(date(2010, 7, 18))


def test_losing_less_only_because_of_cash_is_not_a_win():
    assert not won({"return_pct": -5, "hold_return_pct": -50, "alpha_pct": -1})
    assert not won({"return_pct": 5, "hold_return_pct": 50, "alpha_pct": 3})
    assert won({"return_pct": -5, "hold_return_pct": -50, "alpha_pct": 1})
