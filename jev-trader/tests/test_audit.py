"""`jev.audit` and `jev.classics`: honest input is judged fairly and cheaters are caught."""

from __future__ import annotations

import json
import random

import pytest

from jev import audit as au
from jev import classics
from jev.market.csv_source import save_candles
from jev.market.timeframes import make_candle

DAY = 86_400_000
START = 1_514_764_800_000  # 2018-01-01


def market(days: int = 1200, seed: int = 1, drift: float = 0.0005, vol: float = 0.03):
    rng, price, out = random.Random(seed), 100.0, []
    for i in range(days):
        opened = price
        price *= 1 + rng.gauss(drift, vol)
        out.append(make_candle(START + i * DAY, opened, max(opened, price), min(opened, price), price, 1.0))
    return out


def test_always_invested_is_holding():
    candles = market()
    strategy, hold = au.simulate(candles, [1.0] * len(candles), 0.15)
    assert strategy == pytest.approx(hold)
    assert au.audit(candles, [1.0] * len(candles), resamples=200).verdict == au.LOSES


def test_round_trip_by_hand():
    candles = [make_candle(START + i * DAY, o, max(o, c), min(o, c), c, 1.0)
               for i, (o, c) in enumerate([(10, 10), (20, 30), (40, 50), (60, 60)])]
    strategy, _ = au.simulate(candles, [1, 0, 0, 0], 1.0)  # buys at 20, sells at 40, never at a close
    assert au.growth_pct(strategy) == pytest.approx((40 * 0.99 / (20 * 1.01) - 1) * 100)


def test_the_last_weight_is_never_filled():
    candles = market(300)
    a = au.simulate(candles, [0.0] * 299 + [1.0], 0.15)[0]
    assert set(a) == {0.0}


def test_seeing_tomorrow_never_wins_and_is_flagged():
    candles = market()
    # At the close of day i it already knows how day i + 1 ends.
    weights = [float(b.close > b.open) for b in candles[1:]] + [0.0]
    result = au.audit(candles, weights, resamples=400)
    assert result.alpha_low_pct > 0 and result.periods_won == 3  # it passes everything else
    assert result.verdict == au.UNPROVEN
    assert any("futuro" in w for w in result.warnings)


def test_a_real_and_lasting_edge_can_still_win():
    rng, price, candles = random.Random(4), 100.0, []
    for i in range(1500):  # 50 good days, 50 bad ones: easy to follow without seeing the future
        opened, drift = price, 0.012 if i // 50 % 2 == 0 else -0.012
        price *= 1 + rng.gauss(drift, 0.02)
        candles.append(make_candle(START + i * DAY, opened, max(opened, price), min(opened, price), price, 1.0))
    weights = [float(i >= 10 and c.close > candles[i - 10].close) for i, c in enumerate(candles)]
    result = au.audit(candles, weights, resamples=400)
    assert result.verdict == au.WINS and not result.warnings


def test_prices_before_the_first_weight_are_left_out(tmp_path, capsys):
    """A crash the strategy never saw must not count as a crash it avoided."""
    crash = market(400, seed=2, drift=-0.01)
    after = [make_candle(c.timestamp + 400 * DAY, c.open, c.high, c.low, c.close, 1.0) for c in market(400, seed=3)]
    save_candles(tmp_path / "all.csv", crash + after)
    save_candles(tmp_path / "after.csv", after)
    first = au._day(after[0].timestamp)
    (tmp_path / "w.csv").write_text(f"date,weight\n{first},1\n")
    results = []
    for name in ("all", "after"):
        out = tmp_path / f"{name}.json"
        assert au.main(["--prices", str(tmp_path / f"{name}.csv"), "--weights", str(tmp_path / "w.csv"),
                        "--json", str(out)]) == 0
        results.append(json.loads(out.read_text()))
    assert "400 día(s)" in capsys.readouterr().out
    assert results[0].pop("warnings") != results[1].pop("warnings")
    assert results[0] == results[1] and results[0]["verdict"] == au.LOSES


def test_cash_in_a_falling_market_is_not_skill():
    candles = market(drift=-0.003)
    result = au.audit(candles, [0.2] * len(candles), cost_pct=0, resamples=400)
    assert result.return_pct > result.hold_return_pct
    assert result.verdict != au.WINS


def test_random_strategies_almost_never_win():
    wins = 0
    for seed in range(60):
        rng = random.Random(1000 + seed)
        weights, w = [], 0.0
        for _ in range(900):
            if rng.random() < 0.05:
                w = 1.0 - w
            weights.append(w)
        wins += au.audit(market(900, seed), weights, cost_pct=0, resamples=300).verdict == au.WINS
    assert wins <= 3


def test_more_attempts_make_it_harder():
    candles = market()
    weights = [float(i % 3 == 0) for i in range(len(candles))]
    one, many = (au.audit(candles, weights, trials=t) for t in (1, 50))
    assert many.alpha_low_pct < one.alpha_low_pct and many.alpha_high_pct > one.alpha_high_pct


def test_too_many_attempts_are_refused_instead_of_hanging():
    candles = market(300)
    with pytest.raises(au.AuditError, match="como máximo"):
        au.audit(candles, [1.0] * len(candles), trials=au.MAX_TRIALS + 1)


@pytest.mark.parametrize("weights", [[1.5] * 300, [-0.1] * 300, [float("nan")] * 300, [1.0] * 299])
def test_bad_weights_are_refused(weights):
    with pytest.raises(au.AuditError):
        au.audit(market(300), weights)


def test_a_hole_in_the_prices_is_refused():
    candles = market(300)
    del candles[150]
    with pytest.raises(au.AuditError, match="huecos"):
        au.audit(candles, [1.0] * 299)


@pytest.mark.parametrize("text", [
    "", "date,weight\n", "day,w\n2018-01-01,1\n", "date,weight\nayer,1\n", "date,weight\n2018-01-02,\n",
    "date,weight\n2018-01-02,1\n2018-01-02,0\n", "date,weight\n1999-01-01,1\n", "date,weight\n2018-01-02,7\n",
])
def test_cli_rejects_strange_files(tmp_path, capsys, text):
    save_candles(tmp_path / "p.csv", market(300))
    (tmp_path / "w.csv").write_text(text)
    assert au.main(["--prices", str(tmp_path / "p.csv"), "--weights", str(tmp_path / "w.csv")]) == 2
    assert "PROBLEMA" in capsys.readouterr().err


def test_cli_happy_path_and_same_answer_twice(tmp_path, capsys):
    save_candles(tmp_path / "p.csv", market(400))
    (tmp_path / "w.csv").write_text("Date,Weight\n2018-02-01,1\n2018-06-01,0.5\n")
    args = ["--prices", str(tmp_path / "p.csv"), "--weights", str(tmp_path / "w.csv"), "--json", str(tmp_path / "o.json")]
    assert au.main(args) == 0
    first = capsys.readouterr().out
    assert au.main(args) == 0 and capsys.readouterr().out == first and "VEREDICTO" in first
    assert json.loads((tmp_path / "o.json").read_text())["changes"] == 2


def test_no_classic_rule_reads_the_future():
    candles = market(700, seed=3)
    crash = [c if i < 600 else make_candle(c.timestamp, 1, 1, 1, 1, 1.0) for i, c in enumerate(candles)]
    for name, rule in classics.STRATEGIES.items():
        full = rule(candles)
        assert full[:600] == rule(crash)[:600] == rule(candles[:600]), name
        assert set(full) <= {0.0, 1.0}


def test_every_classic_rule_trades():
    candles = market(1500, seed=5)
    for name, rule in classics.STRATEGIES.items():
        assert set(rule(candles)) == {0.0, 1.0}, name


def test_rsi_matches_wilder_by_hand():
    r = classics.rsi([10, 11, 10, 12], 2)
    # first average: +0.5 / -0.5; then (0.5 + 2) / 2 = 1.25 and 0.5 / 2 = 0.25
    assert r[:2] == [None, None] and r[2] == 50 and r[3] == pytest.approx(100 * 1.25 / 1.5)


def test_holding_both_coins_equals_the_hold_curve():
    coins = [market(3300, 1), market(3300, 2)]
    ones = [[1.0] * 3300] * 2
    for start, end in classics.PERIODS[1:2]:
        s, h = classics._pair_returns(coins, ones, start, end, 0.15)
        assert s == pytest.approx(h) and len(s) == (end - start).days + 1


@pytest.mark.parametrize("args,expected", [
    ((3, 5, 1, 1), "candidata"), ((3, 5, 1, -1), "no demostrada"), ((2, 5, 1, 1), "no demostrada"),
    ((1, 5, 1, 1), "descartada"), ((3, 0, -1, -1), "descartada"),
])
def test_classic_verdicts_follow_the_protocol(args, expected):
    assert classics.verdict(*args) == expected


@pytest.mark.parametrize("candles", [[], market(1200), market(3300)[400:]])
def test_classics_refuse_a_history_that_is_too_short(tmp_path, capsys, candles):
    save_candles(tmp_path / "p.csv", candles)
    assert classics.main(["--btc", str(tmp_path / "p.csv"), "--eth", str(tmp_path / "p.csv")]) == 2
    assert "PROBLEMA" in capsys.readouterr().err
