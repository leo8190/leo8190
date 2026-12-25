"""Evaluation on real history (`jev evaluate`): does a strategy have an edge after costs?

Forward testing collects a few trades per month, far too slow to judge a strategy. This
replays real historical candles through the same pipeline as live trading (risk manager,
fees, slippage, next-open fills), split into consecutive folds, and asks one question:
is the average trade positive after costs, with a confidence interval?

Only deterministic engines are evaluated (rules, trend): they have no training data, so
history is a fair test as long as their parameters were not tuned on the same candles. AI
engines (Jev, Claude) may have seen the period, so their historical results would be
contaminated.

The trend engine resizes one position for months, so "the average trade" says little about it:
``evaluate_trend`` judges its daily equity curve instead (Sharpe ratio with a block bootstrap
interval, drawdown, every calendar year) against buying and holding the same coins.
"""

from __future__ import annotations

import math
import random
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from itertools import accumulate
from typing import Callable, Sequence

from .backtest import run_backtest
from .brain.base import DecisionEngine
from .brain.rules_engine import RulesDecisionEngine
from .brain.trend_engine import LOOKBACKS, TrendDecisionEngine, TrendParams
from .config import Settings
from .metrics import format_number, sharpe_ratio
from .models import Candle

MIN_TRADES = 30  # below this the verdict is always "inconclusive"
MIN_FOLD_CANDLES = 50  # trading candles per fold
LOSES, INCONCLUSIVE, EDGE = "pierde", "no concluyente", "ventaja"


@dataclass(frozen=True)
class FoldResult:
    symbol: str
    fold: int
    start_ts: int
    end_ts: int
    return_pct: float
    buy_hold_pct: float | None
    trades: int
    win_rate_pct: float
    max_drawdown_pct: float
    fees: float
    halted: bool  # a kill switch tripped during the fold


@dataclass(frozen=True)
class Evaluation:
    timeframe: str
    folds: list[FoldResult]
    trade_returns_pct: list[float] = field(repr=False)
    trades: int
    mean_trade_pct: float
    ci_low_pct: float | None  # 95 % bootstrap interval of the mean trade, net of costs
    ci_high_pct: float | None
    win_rate_pct: float
    profit_factor: float | None
    folds_positive: int
    folds_beating_hold: int
    verdict: str
    explanation: str

    def to_dict(self) -> dict:
        return asdict(self)


def split_folds(candles: Sequence[Candle], folds: int, warmup: int) -> list[list[Candle]]:
    """Consecutive folds over the candles after the first ``warmup``. Each fold carries the
    ``warmup`` candles before it, so indicators are ready and no fold trades on another's data."""
    if folds < 1:
        raise ValueError(f"folds must be >= 1, got {folds}")
    tradable = len(candles) - warmup
    size = tradable // folds
    if size < MIN_FOLD_CANDLES:
        need = warmup + folds * MIN_FOLD_CANDLES
        raise ValueError(f"hacen falta al menos {need} velas para {folds} tramos (hay {len(candles)}); "
                         "bajá --folds o descargá más historia")
    out = []
    for k in range(folds):
        start = warmup + k * size
        end = len(candles) if k == folds - 1 else start + size
        out.append(list(candles[start - warmup:end]))
    return out


def bootstrap_mean_ci(values: Sequence[float], resamples: int = 4000, seed: int = 7,
                      confidence: float = 0.95) -> tuple[float, float] | None:
    """Percentile bootstrap interval of the mean. Deterministic for a given seed."""
    n = len(values)
    if n < 2:
        return None
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(resamples))
    tail = (1.0 - confidence) / 2.0
    low = means[int(math.floor(tail * (resamples - 1)))]
    high = means[int(math.ceil((1.0 - tail) * (resamples - 1)))]
    return low, high


def _verdict(trades: int, ci: tuple[float, float] | None, folds_positive: int, folds: int) -> tuple[str, str]:
    if trades < MIN_TRADES or ci is None:
        return INCONCLUSIVE, (f"Solo {trades} operaciones: hacen falta al menos {MIN_TRADES}. "
                              "Sumá más historia o más pares.")
    low, high = ci
    if high < 0:
        return LOSES, ("La operación media es negativa después de costos, con 95 % de confianza. "
                       "Esta estrategia pierde plata: no la uses con dinero real.")
    if low > 0 and folds_positive * 2 > folds:
        return EDGE, ("La operación media es positiva después de costos y la mayoría de los tramos ganó. "
                      "Es evidencia de backtest, no una garantía: confirmala en paper antes de arriesgar plata.")
    return INCONCLUSIVE, ("El intervalo de la operación media incluye el cero: no hay evidencia de ventaja. "
                          "Sin ventaja demostrada, no la uses con dinero real.")


def evaluate(
    datasets: Sequence[tuple[str, Sequence[Candle]]],
    settings: Settings,
    *,
    folds: int = 6,
    warmup: int = 60,
    engine_factory: Callable[[], DecisionEngine] = RulesDecisionEngine,
    historical_data: bool = True,
) -> Evaluation:
    """Run every fold of every ``(symbol, candles)`` dataset and pool the closed trades."""
    if not datasets:
        raise ValueError("no hay datos para evaluar")
    results: list[FoldResult] = []
    returns: list[float] = []
    for symbol, candles in datasets:
        fold_settings = settings.with_overrides(symbol=symbol, mode="paper")
        for k, chunk in enumerate(split_folds(candles, folds, warmup), start=1):
            run = run_backtest(chunk, fold_settings, engine_factory(), warmup=warmup,
                               historical_data=historical_data)
            m = run.metrics
            results.append(FoldResult(
                symbol=symbol, fold=k, start_ts=chunk[warmup - 1].timestamp, end_ts=chunk[-1].timestamp,
                return_pct=m.total_return_pct, buy_hold_pct=m.buy_and_hold_return_pct, trades=m.num_trades,
                win_rate_pct=m.win_rate_pct, max_drawdown_pct=m.max_drawdown_pct, fees=m.fees_paid,
                halted=any("Kill switch" in w for w in run.warnings),
            ))
            returns.extend(t.pnl_pct for t in run.trades)

    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    ci = bootstrap_mean_ci(returns)
    folds_positive = sum(1 for f in results if f.return_pct > 0)
    verdict, explanation = _verdict(len(returns), ci, folds_positive, len(results))
    return Evaluation(
        timeframe=settings.timeframe,
        folds=results,
        trade_returns_pct=returns,
        trades=len(returns),
        mean_trade_pct=sum(returns) / len(returns) if returns else 0.0,
        ci_low_pct=ci[0] if ci else None,
        ci_high_pct=ci[1] if ci else None,
        win_rate_pct=100.0 * len(wins) / len(returns) if returns else 0.0,
        profit_factor=sum(wins) / -sum(losses) if losses else None,
        folds_positive=folds_positive,
        folds_beating_hold=sum(1 for f in results if f.buy_hold_pct is not None and f.return_pct > f.buy_hold_pct),
        verdict=verdict,
        explanation=explanation,
    )


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def render_evaluation(result: Evaluation) -> str:
    """Plain-text summary for the terminal (Spanish)."""
    lines = [f"{'Par':<10} {'Tramo':>5}  {'Período (UTC)':<23} {'Retorno':>9} {'Buy&hold':>9} {'Ops':>4} "
             f"{'Aciertos':>9} {'Máx. DD':>8}"]
    for f in result.folds:
        hold = "n/d" if f.buy_hold_pct is None else format_number(f.buy_hold_pct, signed=True) + " %"
        halt = "  (kill switch)" if f.halted else ""
        lines.append(
            f"{f.symbol:<10} {f.fold:>5}  {_day(f.start_ts)} → {_day(f.end_ts)} "
            f"{format_number(f.return_pct, signed=True) + ' %':>9} {hold:>9} {f.trades:>4} "
            f"{format_number(f.win_rate_pct, 0) + ' %':>9} {format_number(f.max_drawdown_pct) + ' %':>8}{halt}"
        )
    n = len(result.folds)
    interval = "n/d"
    if result.ci_low_pct is not None and result.ci_high_pct is not None:
        interval = (f"{format_number(result.ci_low_pct, signed=True)} % a "
                    f"{format_number(result.ci_high_pct, signed=True)} %")
    factor = "n/d" if result.profit_factor is None else format_number(result.profit_factor)
    lines += [
        "",
        f"Operaciones cerradas   {result.trades}",
        f"Operación media        {format_number(result.mean_trade_pct, signed=True)} % (después de costos)",
        f"Intervalo 95 %         {interval}",
        f"Aciertos               {format_number(result.win_rate_pct, 1)} % · profit factor {factor}",
        f"Tramos con ganancia    {result.folds_positive} de {n}",
        f"Tramos mejor que hold  {result.folds_beating_hold} de {n}",
        "",
        f"Veredicto: {result.verdict.upper()}. {result.explanation}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------- trend engine

TREND_WARMUP = max(LOOKBACKS) + 1  # closes needed before every breakout model can vote
MIN_TREND_DAYS = 365
TREND_PUBLISHED_TS = 1_735_689_600_000  # 2025-01-01: earlier years were seen by the authors
BLOCK_DAYS = 20  # daily returns are resampled in blocks: trends make nearby days alike


@dataclass(frozen=True)
class YearResult:
    year: int
    return_pct: float
    max_drawdown_pct: float
    hold_return_pct: float
    hold_max_drawdown_pct: float


@dataclass(frozen=True)
class TrendEvaluation:
    symbols: list[str]
    start_ts: int
    end_ts: int
    total_return_pct: float
    cagr_pct: float
    sharpe: float
    sharpe_low: float | None  # 95 % block bootstrap interval
    sharpe_high: float | None
    max_drawdown_pct: float
    exposure_pct: float  # average share of the equity invested
    orders: int
    hold_return_pct: float
    hold_sharpe: float
    hold_max_drawdown_pct: float
    years: list[YearResult]
    verdict: str
    explanation: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class _Sleeve:
    """One coin traded with its own share of the capital, as `jev trend` does."""

    equity: dict[int, float]
    price: dict[int, float]
    invested: dict[int, float]
    orders: int
    halted: bool = False  # the drawdown kill switch stopped it for good


def _trend_sleeve(job: tuple[str, list[Candle], Settings, int]) -> _Sleeve:
    symbol, candles, settings, start = job
    engine = TrendDecisionEngine(TrendParams(vol_target_pct=settings.trend_vol_target_pct))
    run = run_backtest(candles, settings.with_overrides(symbol=symbol, mode="paper"), engine, warmup=start)
    equity, price = dict(run.equity_curve), dict(run.price_curve)
    fills, invested, qty, i = run.fills, {}, 0.0, 0
    for ts, value in run.equity_curve:
        while i < len(fills) and fills[i].timestamp < ts:
            qty += fills[i].quantity if fills[i].side.value == "buy" else -fills[i].quantity
            i += 1
        invested[ts] = max(qty, 0.0) * price[ts] / value if value > 0 else 0.0
    return _Sleeve(equity, price, invested, len(fills), any("'max_drawdown'" in w for w in run.warnings))


def sharpe_interval(returns: Sequence[float], periods_per_year: float, block: int = BLOCK_DAYS,
                    resamples: int = 2000, seed: int = 7) -> tuple[float, float] | None:
    """95 % circular block bootstrap interval of the annualized Sharpe ratio."""
    n = len(returns)
    if n < 5 * block:
        return None
    wrapped = list(returns) + list(returns[:block])
    sums = [0.0, *accumulate(wrapped)]
    squares = [0.0, *accumulate(r * r for r in wrapped)]
    rng, count, values = random.Random(seed), n // block, []
    size = count * block
    for _ in range(resamples):
        starts = [rng.randrange(n) for _ in range(count)]
        mean = sum(sums[s + block] - sums[s] for s in starts) / size
        variance = sum(squares[s + block] - squares[s] for s in starts) / size - mean * mean
        values.append(mean / math.sqrt(variance) * math.sqrt(periods_per_year) if variance > 1e-18 else 0.0)
    values.sort()
    return values[int(0.025 * (resamples - 1))], values[int(0.975 * (resamples - 1))]


def _max_drawdown_pct(values: Sequence[float]) -> float:
    peak, worst = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        worst = max(worst, (1 - value / peak) * 100)
    return worst


def _returns(values: Sequence[float]) -> list[float]:
    return [cur / prev - 1 for prev, cur in zip(values, values[1:])]


def _by_year(times: Sequence[int], equity: Sequence[float], hold: Sequence[float]) -> list[YearResult]:
    """Calendar years; each one starts from the last value of the year before."""
    # A point is stamped with the candle's close (next midnight): it belongs to the day before.
    years = [datetime.fromtimestamp((ts - 1) / 1000, tz=timezone.utc).year for ts in times]
    out = []
    for year in dict.fromkeys(years[1:]):
        first = max(years.index(year) - 1, 0)
        last = len(years) - years[::-1].index(year)
        e, h = equity[first:last], hold[first:last]
        out.append(YearResult(year, (e[-1] / e[0] - 1) * 100, _max_drawdown_pct(e),
                              (h[-1] / h[0] - 1) * 100, _max_drawdown_pct(h)))
    return out


def _trend_verdict(days: int, ci: tuple[float, float] | None, years: Sequence[YearResult],
                   start_ts: int = TREND_PUBLISHED_TS) -> tuple[str, str]:
    if days < MIN_TREND_DAYS or ci is None:
        return INCONCLUSIVE, f"Solo {days} días: hace falta al menos un año."
    if ci[1] < 0:
        return LOSES, "Pierde plata después de costos, con 95 % de confianza. No la uses con dinero real."
    if ci[0] > 0 and sum(y.return_pct > 0 for y in years) * 2 > len(years):
        known = (" Pero la estrategia se publicó en 2025 mirando los años anteriores: la prueba independiente es "
                 "`--since 2025-01-01`." if start_ts < TREND_PUBLISHED_TS else "")
        return EDGE, ("Ganó después de costos con 95 % de confianza y en la mayoría de los años." + known +
                      " Es historia, no una garantía: confirmala en paper antes de arriesgar plata.")
    return INCONCLUSIVE, ("El intervalo del Sharpe incluye el cero, o ganó en menos de la mitad de los años: en este "
                          "período no hay evidencia de ventaja.")


def evaluate_trend(datasets: Sequence[tuple[str, Sequence[Candle]]], settings: Settings, *,
                   since_ms: int | None = None, parallel: bool = True) -> TrendEvaluation:
    """Trade every ``(symbol, daily candles)`` with an equal share of the capital, from ``since_ms``
    (default: as soon as every breakout model has enough history), with one account throughout."""
    if not datasets:
        raise ValueError("no hay datos para evaluar")
    begin = max(candles[TREND_WARMUP - 1].timestamp if len(candles) >= TREND_WARMUP else math.inf
                for _, candles in datasets)
    if math.isinf(begin):
        raise ValueError(f"hacen falta al menos {TREND_WARMUP} velas diarias por par")
    begin = max(begin, since_ms or 0)
    jobs = []
    for symbol, candles in datasets:
        start = next((i for i, c in enumerate(candles) if c.timestamp >= begin), len(candles)) + 1
        if len(candles) < start + 2:
            raise ValueError(f"{symbol}: no hay velas después de {_day(int(begin))}")
        jobs.append((symbol, list(candles), settings, start))
    if parallel and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=min(len(jobs), 4)) as pool:
            sleeves = list(pool.map(_trend_sleeve, jobs))
    else:
        sleeves = [_trend_sleeve(job) for job in jobs]

    times = sorted(set.intersection(*(set(s.equity) for s in sleeves)))
    if len(times) < 2:
        raise ValueError("los pares no tienen fechas en común")
    first = times[0]
    equity = [sum(s.equity[ts] / s.equity[first] for s in sleeves) / len(sleeves) for ts in times]
    hold = [sum(s.price[ts] / s.price[first] for s in sleeves) / len(sleeves) for ts in times]
    invested = [sum(s.invested[ts] * s.equity[ts] / s.equity[first] for s in sleeves) / len(sleeves) / e
                for ts, e in zip(times, equity)]
    returns, days = _returns(equity), len(times) - 1
    ci = sharpe_interval(returns, 365)
    years = _by_year(times, equity, hold)
    verdict, explanation = _trend_verdict(days, ci, years, first)
    return TrendEvaluation(
        symbols=[symbol for symbol, _ in datasets], start_ts=first, end_ts=times[-1],
        total_return_pct=(equity[-1] - 1) * 100, cagr_pct=(equity[-1] ** (365 / days) - 1) * 100,
        sharpe=sharpe_ratio(returns, 365), sharpe_low=ci[0] if ci else None, sharpe_high=ci[1] if ci else None,
        max_drawdown_pct=_max_drawdown_pct(equity), exposure_pct=100 * sum(invested) / len(invested),
        orders=sum(s.orders for s in sleeves), hold_return_pct=(hold[-1] - 1) * 100,
        hold_sharpe=sharpe_ratio(_returns(hold), 365), hold_max_drawdown_pct=_max_drawdown_pct(hold),
        years=years, verdict=verdict, explanation=explanation,
    )


def render_trend_evaluation(r: TrendEvaluation) -> str:
    def pct(value: float, signed: bool = True) -> str:
        return format_number(value, 1, signed) + " %"

    lines = [f"{'Año':<6} {'Estrategia':>11} {'Caída máx.':>11}   {'Comprar y mantener':>19} {'Caída máx.':>11}"]
    for y in r.years:
        lines.append(f"{y.year:<6} {pct(y.return_pct):>11} {pct(y.max_drawdown_pct, False):>11}   "
                     f"{pct(y.hold_return_pct):>19} {pct(y.hold_max_drawdown_pct, False):>11}")
    interval = "" if r.sharpe_low is None or r.sharpe_high is None else (
        f" (95 %: {format_number(r.sharpe_low)} a {format_number(r.sharpe_high)})")
    lines += [
        "",
        f"Período        {_day(r.start_ts)} → {_day(r.end_ts)} · {', '.join(r.symbols)} en partes iguales",
        f"Estrategia     {pct(r.total_return_pct)} ({pct(r.cagr_pct)} anual) · Sharpe {format_number(r.sharpe)}"
        f"{interval} · caída máx. {pct(r.max_drawdown_pct, False)}",
        f"Mantener       {pct(r.hold_return_pct)} · Sharpe {format_number(r.hold_sharpe)} · "
        f"caída máx. {pct(r.hold_max_drawdown_pct, False)}",
        f"Invertido      {pct(r.exposure_pct, False)} del capital en promedio · {r.orders} órdenes",
        "",
        f"Veredicto: {r.verdict.upper()}. {r.explanation}",
    ]
    return "\n".join(lines)
