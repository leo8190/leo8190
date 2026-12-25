"""Ten textbook strategies on the same exam: does any simple one beat buy and hold?

    python -m jev.classics --btc btc_1d.csv --eth eth_1d.csv --json results.json

The rules, periods, costs and verdicts were written down before any result (comparacion/
PROTOCOLO.md in the project files). Parameters are the textbook ones; none is tuned. Every
rule returns the wanted weight (0 or 1) after each close, from that close and earlier ones only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
from itertools import accumulate
from pathlib import Path

from .audit import DAY_MS, alpha_beta, alpha_interval, growth_pct, simulate
from .market.csv_source import load_candles
from .models import Candle, JevError

COST_PCT = 0.15
RESAMPLES = 10_000
PERIODS = ((date(2018, 9, 1), date(2020, 12, 31)), (date(2021, 1, 1), date(2023, 12, 31)), (date(2024, 1, 1), None))


def sma(values: Sequence[float], n: int) -> list[float | None]:
    sums = [0.0, *accumulate(values)]
    return [None if i + 1 < n else (sums[i + 1] - sums[i + 1 - n]) / n for i in range(len(values))]


def ema(values: Sequence[float], n: int) -> list[float]:
    out, k = [], 2 / (n + 1)
    for v in values:
        out.append(v if not out else out[-1] + k * (v - out[-1]))
    return out


def rsi(closes: Sequence[float], n: int) -> list[float | None]:
    """Wilder's RSI, seeded with the plain average of the first ``n`` changes."""
    out: list[float | None] = [None] * len(closes)
    changes = [b - a for a, b in zip(closes, closes[1:])]
    if len(changes) < n:
        return out
    up, down = sum(max(c, 0) for c in changes[:n]) / n, sum(max(-c, 0) for c in changes[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            change = changes[i - 1]
            up, down = (up * (n - 1) + max(change, 0)) / n, (down * (n - 1) + max(-change, 0)) / n
        out[i] = 50.0 if up == down == 0 else 100 * up / (up + down)
    return out


def _switch(size: int, enter: Callable[[int], bool], leave: Callable[[int], bool]) -> list[float]:
    """In after ``enter``, out after ``leave``; in between, stay as you are."""
    out, inside = [], False
    for i in range(size):
        inside = not leave(i) if inside else enter(i)
        out.append(float(inside))
    return out


def _above(a: Sequence[float | None], b: Sequence[float | None]) -> list[float]:
    return [float(x is not None and y is not None and x > y) for x, y in zip(a, b)]


def average_200(c: Sequence[Candle]) -> list[float]:
    closes = [x.close for x in c]
    return _above(closes, sma(closes, 200))


def golden_cross(c: Sequence[Candle]) -> list[float]:
    closes = [x.close for x in c]
    return _above(sma(closes, 50), sma(closes, 200))


def macd(c: Sequence[Candle]) -> list[float]:
    closes = [x.close for x in c]
    line = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    return [w if i >= 34 else 0.0 for i, w in enumerate(_above(line, ema(line, 9)))]


def turtles(entry: int, leave: int) -> Callable[[Sequence[Candle]], list[float]]:
    def rule(c: Sequence[Candle]) -> list[float]:
        return _switch(len(c), lambda i: i >= entry and c[i].close > max(x.high for x in c[i - entry:i]),
                       lambda i: c[i].close < min(x.low for x in c[i - leave:i]))
    return rule


def rsi_14(c: Sequence[Candle]) -> list[float]:
    r = rsi([x.close for x in c], 14)
    return _switch(len(c), lambda i: r[i] is not None and r[i] < 30, lambda i: r[i] > 70)


def bollinger(c: Sequence[Candle]) -> list[float]:
    closes = [x.close for x in c]
    middle = sma(closes, 20)

    def below_band(i: int) -> bool:
        if middle[i] is None:
            return False
        deviation = (sum((x - middle[i]) ** 2 for x in closes[i - 19:i + 1]) / 20) ** 0.5
        return closes[i] < middle[i] - 2 * deviation
    return _switch(len(c), below_band, lambda i: closes[i] >= middle[i])


def momentum_12_months(c: Sequence[Candle]) -> list[float]:
    out, weight = [], 0.0
    for i, x in enumerate(c):
        if i >= 365 and datetime.fromtimestamp(x.timestamp / 1000, tz=timezone.utc).day == 1:
            weight = float(x.close > c[i - 365].close)
        out.append(weight)
    return out


def momentum_4_weeks(c: Sequence[Candle]) -> list[float]:
    return [float(i >= 28 and x.close > c[i - 28].close) for i, x in enumerate(c)]


def connors_rsi_2(c: Sequence[Candle]) -> list[float]:
    closes = [x.close for x in c]
    r, slow, fast = rsi(closes, 2), sma(closes, 200), sma(closes, 5)
    return _switch(len(c), lambda i: slow[i] is not None and closes[i] > slow[i] and r[i] < 10,
                   lambda i: closes[i] > fast[i])


STRATEGIES: dict[str, Callable[[Sequence[Candle]], list[float]]] = {
    "Media 200": average_200, "Cruce 50/200": golden_cross, "MACD 12/26/9": macd,
    "Tortugas 20/10": turtles(20, 10), "Tortugas 55/20": turtles(55, 20), "RSI 14": rsi_14,
    "Bollinger 20/2": bollinger, "Momento 12 meses": momentum_12_months,
    "Momento 4 semanas": momentum_4_weeks, "RSI 2 de Connors": connors_rsi_2,
}


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _pair_returns(coins: Sequence[Sequence[Candle]], weights: Sequence[Sequence[float]], start: date, end: date,
                  cost: float) -> tuple[list[float], list[float]]:
    """Half of the money in each coin, never rebalanced between them. ``start`` is the first traded day."""
    curves: list[list[list[float]]] = [[], []]
    for candles, w in zip(coins, weights):
        a = next(i for i, x in enumerate(candles) if x.timestamp == _ms(start)) - 1  # decides the day before
        b = next(i for i, x in enumerate(candles) if x.timestamp == _ms(end)) + 1
        for curve, returns in zip(curves, simulate(candles[a:b], w[a:b], cost)):
            curve.append([1.0, *accumulate(returns, lambda v, r: v * (1 + r), initial=1.0)][1:])
    out = []
    for curve in curves:
        total = [sum(v) / len(v) for v in zip(*curve)]
        out.append([y / x - 1 for x, y in zip(total, total[1:])])
    return out[0], out[1]


def verdict(periods_won: int, alpha: float, low: float, low_double: float) -> str:
    if periods_won <= 1 or alpha <= 0:
        return "descartada"
    if periods_won == len(PERIODS) and low > 0 and low_double > 0:
        return "candidata"
    return "no demostrada"


def judge(name: str, coins: Sequence[Sequence[Candle]], resamples: int = RESAMPLES) -> dict:
    weights = [STRATEGIES[name](c) for c in coins]
    last = datetime.fromtimestamp(min(c[-1].timestamp for c in coins) / 1000, tz=timezone.utc).date()
    confidence = 1 - 0.05 / len(STRATEGIES)
    result: dict = {"name": name, "periods": []}
    for label, cost in (("", COST_PCT), ("double_", 2 * COST_PCT)):
        chained: tuple[list[float], list[float]] = ([], [])
        for start, end in PERIODS:
            s, h = _pair_returns(coins, weights, start, end or last, cost)
            chained[0].extend(s)
            chained[1].extend(h)
            if not label:
                item = {"from": str(start), "to": str(end or last), "return_pct": growth_pct(s),
                        "hold_return_pct": growth_pct(h), "alpha_pct": alpha_beta(s, h)[0]}
                item["won"] = item["return_pct"] > item["hold_return_pct"] and item["alpha_pct"] > 0
                result["periods"].append(item)
        low, high = alpha_interval(*chained, confidence, resamples)
        result |= {f"{label}return_pct": growth_pct(chained[0]), f"{label}hold_return_pct": growth_pct(chained[1]),
                   f"{label}alpha_pct": alpha_beta(*chained)[0], f"{label}alpha_low_pct": low,
                   f"{label}alpha_high_pct": high}
    result["periods_won"] = sum(p["won"] for p in result["periods"])
    result["verdict"] = verdict(result["periods_won"], result["alpha_pct"], result["alpha_low_pct"],
                                result["double_alpha_low_pct"])
    return result


def run(btc: Path, eth: Path, workers: int = 4) -> list[dict]:
    coins = [load_candles(btc), load_candles(eth)]
    for candles in coins:
        if not candles or candles[-1].timestamp <= _ms(PERIODS[-1][0]):
            raise JevError("la historia tiene que llegar hasta el último período")
        if candles[0].timestamp > _ms(PERIODS[0][0]) - 366 * DAY_MS:
            raise JevError("la historia tiene que empezar al menos 366 días antes del primer período")
        if any(b.timestamp - a.timestamp != DAY_MS for a, b in zip(candles, candles[1:])):
            raise JevError("faltan días en las velas")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(judge, STRATEGIES, [coins] * len(STRATEGIES)))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jev.classics", description=__doc__.splitlines()[0])
    parser.add_argument("--btc", required=True, type=Path)
    parser.add_argument("--eth", required=True, type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    try:
        results = run(args.btc, args.eth)
    except JevError as exc:
        print(f"PROBLEMA {exc}", file=sys.stderr)
        return 2
    for r in results:
        won = " ".join(f"{p['return_pct']:+.0f}/{p['hold_return_pct']:+.0f}{'*' if p['won'] else ''}" for p in r["periods"])
        print(f"{r['name']:<18} {r['verdict']:<14} alfa {r['alpha_pct']:+6.1f} [{r['alpha_low_pct']:+.1f}, "
              f"{r['alpha_high_pct']:+.1f}] · {won} · total {r['return_pct']:+.0f}/{r['hold_return_pct']:+.0f}")
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
