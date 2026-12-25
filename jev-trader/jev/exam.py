"""One-off exam of the trend strategy on coins and years nobody used to design it.

    python -m jev.exam --klines DIR --coinmetrics-btc btc.csv --json out.json

The rules were fixed before any result was seen: ``examen/PROTOCOLO.md``. Every coin is traded
by the same code as the bot (``run_backtest`` through ``evaluate._trend_sleeve``). This module
adds what `jev evaluate` lacks: a universe chosen without looking ahead (delisted coins
included), buy and hold that pays its own costs, and the comparison at equal risk (alpha).

``DIR`` holds one ``<PAIR>.csv`` per pair: the columns of `jev download` plus ``quote_volume``.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from itertools import accumulate
from pathlib import Path
from statistics import median
from typing import Sequence

from .config import Settings, load_settings
from .evaluate import _max_drawdown_pct, _returns, _Sleeve, _trend_sleeve
from .market.timeframes import make_candle
from .metrics import sharpe_ratio
from .models import Candle

DAY_MS = 86_400_000
TOP = 20
MIN_CLOSES = 361  # the longest breakout model needs 360 closes
MAX_GAP_DAYS = 3  # a longer hole ends the series: delisting, or a ticker reused by another coin
VOLUME_DAYS = 30
BLOCK, RESAMPLES, SEED = 20, 4000, 7
END = date(2026, 12, 23)

# Bitcoin and Ethereum (already used), then stablecoins, fiat, wrapped or staked coins, and gold.
EXCLUDED = frozenset(
    "BTC ETH "
    "AEUR AUD BFUSD BKRW BUSD DAI EUR EURI FDUSD FRAX GBP KGST PAX RLUSD RWUSD SUSD TUSD U USD1 USDC USDE USDP USDS "
    "USDSB USDSOLD UST USTC XUSD BETH WBETH BNSOL WBTC PAXG XAUT".split())
_LEVERAGED = re.compile(r"(UP|DOWN|BULL|BEAR)$")
_NOT_LEVERAGED = frozenset({"JUP", "SYRUP"})


@dataclass(frozen=True)
class Series:
    """Unbroken daily candles of one coin, with the quote volume of each day."""

    symbol: str
    candles: list[Candle]
    quote_volume: list[float]


def to_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def tradable(symbol: str) -> bool:
    base = symbol.split("/")[0]
    return base not in EXCLUDED and (base in _NOT_LEVERAGED or not _LEVERAGED.search(base))


def split_series(symbol: str, candles: Sequence[Candle], quote_volume: Sequence[float]) -> list[Series]:
    """Cut wherever more than MAX_GAP_DAYS days are missing."""
    cuts = [0] + [i for i in range(1, len(candles))
                  if candles[i].timestamp - candles[i - 1].timestamp > (MAX_GAP_DAYS + 1) * DAY_MS] + [len(candles)]
    return [Series(symbol, list(candles[a:b]), list(quote_volume[a:b])) for a, b in zip(cuts, cuts[1:]) if b > a]


def _candle(row: dict[str, str]) -> Candle:
    """Six archived rows are damaged: one close outside its range, five negative base volumes. The exam
    only uses opens, closes and the quote volume, so those fields are patched and no day is dropped."""
    o, h, low, c = (float(row[k]) for k in ("open", "high", "low", "close"))
    return make_candle(int(row["timestamp"]), o, max(o, h, c), min(o, low, c), c, max(float(row["volume"]), 0.0))


def load_klines(folder: Path) -> list[Series]:
    out = []
    for path in sorted(folder.glob("*USDT.csv")):
        symbol = f"{path.stem[:-4]}/USDT"
        with path.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        candles = [_candle(r) for r in rows]
        out += split_series(symbol, candles, [float(r["quote_volume"]) for r in rows])
    return out


def load_coinmetrics_btc(path: Path) -> Series:
    """Daily closes only: each day opens at the previous close."""
    with path.open(newline="", encoding="utf-8") as fh:
        closes = [(date.fromisoformat(r["time"]), float(r["PriceUSD"])) for r in csv.DictReader(fh) if r["PriceUSD"]]
    candles = [make_candle(to_ms(day), prev, max(prev, close), min(prev, close), close, 0.0)
               for (_, prev), (day, close) in zip(closes, closes[1:])]
    return Series("BTC/USD", candles, [0.0] * len(candles))


def universe(series: Sequence[Series], day: date, top: int = TOP) -> list[Series]:
    """The ``top`` coins by median volume of the 30 days up to ``day``, using nothing after it."""
    ts, ranked = to_ms(day), []
    for s in series:
        if not tradable(s.symbol):
            continue
        n = next((i + 1 for i, c in enumerate(s.candles) if c.timestamp == ts), 0)
        if n >= MIN_CLOSES:
            ranked.append((median(s.quote_volume[n - VOLUME_DAYS:n]), s.symbol, s))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [s for _, _, s in ranked[:top]]


@dataclass(frozen=True)
class Curves:
    times: list[int]
    equity: list[float]
    hold: list[float]
    invested: list[float]
    orders: int
    halted: list[str]  # stopped for good by the drawdown kill switch
    delisted: list[str]


def combine(symbols: Sequence[str], sleeves: Sequence[_Sleeve], cost: float) -> Curves:
    """Equal shares, never rebalanced between coins. Holding pays its purchase. A coin whose data
    ends early is sold at its last close, with costs, in both portfolios, and stays in cash."""
    times = sorted(set().union(*(s.equity for s in sleeves)))
    n = len(sleeves)
    equity, hold, value_in = ([0.0] * len(times) for _ in range(3))
    delisted = []
    for symbol, s in zip(symbols, sleeves):
        first, last = min(s.equity), max(s.equity)
        if first != times[0]:
            raise ValueError(f"{symbol} no empieza con las demás")
        if last != times[-1]:
            delisted.append(symbol)
        e = h = 1.0
        inv = 0.0
        for i, ts in enumerate(times):
            if ts in s.equity:
                e = s.equity[ts] / s.equity[first]
                h = s.price[ts] / s.price[first] * (1.0 if ts == first else 1 - cost)
                inv = s.invested[ts]
            elif ts > last and inv is not None:
                e, h, inv = e * (1 - cost * inv), h * (1 - cost), None
            equity[i] += e / n
            hold[i] += h / n
            value_in[i] += (inv or 0.0) * e / n
    return Curves(times, equity, hold, [v / e for v, e in zip(value_in, equity)], sum(s.orders for s in sleeves),
                  [sym for sym, s in zip(symbols, sleeves) if s.halted], delisted)


def run_period(pool, coins: Sequence[Series], selection: date, end: date, settings: Settings) -> Curves:
    """First decision at the close of ``selection``; last candle ``end``."""
    begin, stop, jobs = to_ms(selection), to_ms(end), []
    for s in coins:
        candles = [c for c in s.candles if c.timestamp <= stop]
        at = next(i for i, c in enumerate(candles) if c.timestamp == begin)
        skip = max(0, at + 1 - settings.history_candles)  # older candles are never read
        jobs.append((s.symbol, candles[skip:], settings, at + 1 - skip))
    sleeves = list(pool.map(_trend_sleeve, jobs))
    return combine([s.symbol for s in coins], sleeves, (settings.fee_pct + settings.slippage_pct) / 100)


def chain(parts: Sequence[Curves]) -> Curves:
    """Consecutive periods, each one reinvesting everything the previous one left."""
    times, equity, hold, invested = [parts[0].times[0]], [1.0], [1.0], [parts[0].invested[0]]
    for p in parts:
        e, h = equity[-1], hold[-1]
        times += p.times[1:]
        equity += [e * v for v in p.equity[1:]]
        hold += [h * v for v in p.hold[1:]]
        invested += p.invested[1:]
    return Curves(times, equity, hold, invested, sum(p.orders for p in parts),
                  [x for p in parts for x in p.halted], [x for p in parts for x in p.delisted])


def alpha_beta(strategy: Sequence[float], hold: Sequence[float]) -> tuple[float, float]:
    """Annualized alpha (percent) and beta of daily returns against holding."""
    n = len(hold)
    return _fit(n, sum(hold), sum(strategy), sum(x * x for x in hold), sum(x * y for x, y in zip(hold, strategy)))


def _fit(n: int, sx: float, sy: float, sxx: float, sxy: float) -> tuple[float, float]:
    variance = sxx - sx * sx / n
    beta = (sxy - sx * sy / n) / variance if variance > 1e-18 else 0.0
    return (sy - beta * sx) / n * 365 * 100, beta


def alpha_interval(strategy: Sequence[float], hold: Sequence[float], block: int = BLOCK,
                   resamples: int = RESAMPLES, seed: int = SEED) -> tuple[float, float]:
    """95 % circular block bootstrap interval of the annualized alpha (days resampled in pairs)."""
    n = len(hold)
    y, x = list(strategy) + list(strategy[:block]), list(hold) + list(hold[:block])
    sums = [[0.0, *accumulate(v)] for v in (x, y, [a * a for a in x], [a * b for a, b in zip(x, y)])]
    blocks = [tuple(s[i + block] - s[i] for s in sums) for i in range(n)]
    rng, count, values = random.Random(seed), n // block, []
    for _ in range(resamples):
        picked = [blocks[rng.randrange(n)] for _ in range(count)]
        values.append(_fit(count * block, *(sum(column) for column in zip(*picked)))[0])
    values.sort()
    return values[int(0.025 * (resamples - 1))], values[int(0.975 * (resamples - 1))]


def summarize(c: Curves) -> dict:
    rs, rh = _returns(c.equity), _returns(c.hold)
    alpha, beta = alpha_beta(rs, rh)
    low, high = alpha_interval(rs, rh)
    same_risk = 1.0
    for r in rh:
        same_risk *= 1 + beta * r

    def day(ts: int) -> str:  # points are stamped with the close, the next midnight
        return datetime.fromtimestamp((ts - DAY_MS) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    return {
        "from": day(c.times[0]), "to": day(c.times[-1]), "days": len(rs),
        "return_pct": (c.equity[-1] / c.equity[0] - 1) * 100, "hold_return_pct": (c.hold[-1] / c.hold[0] - 1) * 100,
        "same_risk_hold_return_pct": (same_risk - 1) * 100,
        "sharpe": sharpe_ratio(rs, 365), "hold_sharpe": sharpe_ratio(rh, 365),
        "max_drawdown_pct": _max_drawdown_pct(c.equity), "hold_max_drawdown_pct": _max_drawdown_pct(c.hold),
        "exposure_pct": 100 * sum(c.invested) / len(c.invested), "beta": beta,
        "alpha_pct": alpha, "alpha_low_pct": low, "alpha_high_pct": high,
        "orders": c.orders, "halted": c.halted, "delisted": c.delisted,
    }


def verdict(base: dict, double_cost: dict) -> str:
    """The rule of the protocol, applied to exam A."""
    if base["return_pct"] <= base["hold_return_pct"] or base["alpha_pct"] <= 0:
        return "no le gana"
    if double_cost["return_pct"] > 0 and base["alpha_low_pct"] > 0:
        return "le gana"
    return "no demostrado"


def won(result: dict) -> bool:
    """Beat holding, and not only by sitting in cash while the market fell."""
    return result["return_pct"] > result["hold_return_pct"] and result["alpha_pct"] > 0


def with_cost(settings: Settings, per_side_pct: float) -> Settings:
    """A third of the default cost is slippage; keep that split."""
    return settings.with_overrides(fee_pct=per_side_pct * 2 / 3, slippage_pct=per_side_pct / 3)


def run_exams(klines: Path, coinmetrics_btc: Path | None, settings: Settings, workers: int = 4) -> dict:
    series = load_klines(klines)
    bitcoin = [s for s in series if s.symbol == "BTC/USDT"]
    majors = bitcoin + [s for s in series if s.symbol == "ETH/USDT"]
    out: dict = {}
    done: dict = {}  # B and its cut version share most years
    with ProcessPoolExecutor(max_workers=workers) as pool:
        def exam(name: str, periods: Sequence[tuple[list[Series], date, date]], costs: Sequence[float]) -> None:
            entry: dict = {"coins": {str(a): [s.symbol for s in coins] for coins, a, _ in periods}, "costs": {}}
            for cost in costs:
                for coins, a, b in periods:
                    key = (tuple(s.symbol for s in coins), a, b, cost)
                    if key not in done:
                        done[key] = run_period(pool, coins, a, b, with_cost(settings, cost))
                parts = [done[tuple(s.symbol for s in coins), a, b, cost] for coins, a, b in periods]
                result = summarize(chain(parts))
                if len(parts) > 1:
                    result["periods"] = [summarize(p) for p in parts]
                entry["costs"][f"{cost:g}"] = result
            out[name] = entry

        exam("control_2018", [(majors, date(2018, 8, 11), END)], [0.15])
        exam("control_2025", [(majors, date(2024, 12, 31), END)], [0.15, 0.30])
        selection = date(2025, 3, 31)
        exam("A", [(universe(series, selection), selection, END)], [0.15, 0.30])
        years = [date(y, 12, 31) for y in range(2018, 2026)]
        exam("B", [(universe(series, a), a, min(b, END)) for a, b in zip(years, years[1:] + [END])], [0.15, 0.30])
        # The project's goal: three periods that do not overlap. The second is B, cut where A starts.
        early_years = [(universe(series, a), a, min(b, selection)) for a, b in zip(years[:7], years[1:8])]
        exam("B_2025-03", early_years, [0.15, 0.30])
        if coinmetrics_btc:
            early = load_coinmetrics_btc(coinmetrics_btc)
            first = datetime.fromtimestamp(early.candles[MIN_CLOSES - 1].timestamp / 1000, tz=timezone.utc).date()
            exam("C", [([early], max(first, date(2011, 7, 17)), date(2017, 7, 31))], [0.50, 1.00])
    for name in ("A", "B"):
        a, b = out[name]["costs"]["0.15"]["from"], END
        prices = {c.timestamp: c.close for s in bitcoin for c in s.candles}
        out[name]["bitcoin_hold_return_pct"] = (prices[to_ms(b)] / prices[to_ms(date.fromisoformat(a))] - 1) * 100
    goal = [out[n]["costs"][c] for n, c in (("C", "0.5"), ("B_2025-03", "0.15"), ("A", "0.15")) if n in out]
    out["periods_won"] = f"{sum(won(r) for r in goal)} de {len(goal)}"
    out["verdict"] = verdict(out["A"]["costs"]["0.15"], out["A"]["costs"]["0.3"])
    return out


def render(results: dict) -> str:
    lines = [f"{'Examen':<13}{'Costo':>6}  {'Período':<24}{'Estrat.':>9}{'Mantener':>10}{'=riesgo':>9}"
             f"{'Alfa anual (95 %)':>25}{'Invert.':>9}{'Caída':>7}{'Caída M':>8}"]
    for name, entry in results.items():
        if name in ("verdict", "periods_won"):
            continue
        for cost, r in entry["costs"].items():
            for label, x in [(name, r)] + [("  " + p["to"][:4], p) for p in r.get("periods", [])]:
                alpha = f"{x['alpha_pct']:+.1f} ({x['alpha_low_pct']:+.1f} a {x['alpha_high_pct']:+.1f})"
                lines.append(f"{label:<13}{cost:>6}  {x['from']} → {x['to']} {x['return_pct']:>+9.1f}"
                             f"{x['hold_return_pct']:>+10.1f}{x['same_risk_hold_return_pct']:>+9.1f}{alpha:>25}"
                             f"{x['exposure_pct']:>9.1f}{x['max_drawdown_pct']:>7.1f}{x['hold_max_drawdown_pct']:>8.1f}")
    return "\n".join(lines + ["", f"Períodos ganados: {results['periods_won']}", f"Veredicto (examen A): {results['verdict'].upper()}"])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jev.exam", description=__doc__.splitlines()[0])
    parser.add_argument("--klines", type=Path, required=True)
    parser.add_argument("--coinmetrics-btc", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    # An empty environment: the exam always runs the published defaults, never a local .env.
    results = run_exams(args.klines, args.coinmetrics_btc, load_settings({}, None, engine="trend"))
    print(render(results))
    if args.json:
        args.json.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
