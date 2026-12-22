"""Does the model predict anything? (`jev skill`)

Every forecast Jev gives is journaled before its outcome exists, so a journal is a clean test
of the model: no training-data contamination, no hindsight. This compares each forecast with
what the market did in the following candles:

- AUC: probability that a forecast ranks a good outcome above a bad one (0.5 = a coin).
- Predicted vs real frequency: are the probabilities calibrated?

Forecasts one candle apart share most of their outcome window, and those of two coins on the
same day move together, so the confidence interval resamples whole stretches of time and the
sample is counted in independent windows.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .journal import Journal
from .metrics import format_number
from .models import Candle

HORIZON_CANDLES = 12  # the window Jev is asked about (JevDecisionEngine.horizon_candles)
MIN_WINDOWS = 30  # independent windows needed for a verdict
RESAMPLES = 400
SKILLED, UNSKILLED, NOT_ENOUGH = "acierta", "no acierta", "faltan datos"

# Written by JevDecisionEngine._interpret for every forecast made while flat.
FORECAST_RE = re.compile(
    r"p_buy=(?P<p_buy>[\d.]+), p_tp=(?P<p_tp>[\d.]+), p_stop=(?P<p_stop>[\d.]+), "
    r"stop=(?P<stop>[\d.]+)%, tp=(?P<tp>[\d.]+)%, ev=(?P<ev>[+-][\d.]+)% after (?P<cost>[\d.]+)% costs"
)


@dataclass(frozen=True)
class Forecast:
    ts: int  # open time of the candle it was made on (made at its close)
    price: float
    p_buy: float
    p_tp: float
    p_stop: float
    stop_pct: float
    take_profit_pct: float
    cost_pct: float


@dataclass(frozen=True)
class Scored:
    forecast: Forecast
    tp_first: bool
    stop_first: bool
    net_pct: float  # result of the long Jev was asked about, after costs


@dataclass(frozen=True)
class SkillReport:
    forecasts: int
    windows: int  # independent outcome windows
    tp_predicted: float
    tp_real: float
    stop_predicted: float
    stop_real: float
    auc: float | None  # p_buy vs "the long would have made money after costs"
    auc_low: float | None
    auc_high: float | None
    mean_net_pct: float  # of every long it was asked about
    mean_net_liked_pct: float | None  # of the ones with p_buy >= 0.5
    verdict: str


def read_forecasts(journal: Journal, symbol: str) -> list[Forecast]:
    out = []
    for ts, price, text in journal.reasonings(symbol):
        match = FORECAST_RE.search(text)
        if match:
            g = {k: float(v) for k, v in match.groupdict().items()}
            out.append(Forecast(ts, price, g["p_buy"], g["p_tp"], g["p_stop"], g["stop"], g["tp"], g["cost"]))
    return out


def score(forecasts: Sequence[Forecast], candles: Sequence[Candle], tf_ms: int,
          horizon: int = HORIZON_CANDLES) -> list[Scored]:
    """Outcome of each forecast whose whole window is available. When one candle touches both
    levels the stop counts as first (same rule as the risk manager)."""
    by_ts = {c.timestamp: c for c in candles}
    out = []
    for f in forecasts:
        window = [by_ts.get(f.ts + k * tf_ms) for k in range(1, horizon + 1)]
        if None in window:
            continue
        stop, target = f.price * (1 - f.stop_pct / 100), f.price * (1 + f.take_profit_pct / 100)
        tp_first = stop_first = False
        for c in window:
            stop_first, tp_first = c.low <= stop, c.low > stop and c.high >= target
            if stop_first or tp_first:
                break
        gross = (-f.stop_pct if stop_first else f.take_profit_pct if tp_first
                 else (window[-1].close / f.price - 1) * 100)
        out.append(Scored(f, tp_first, stop_first, gross - f.cost_pct))
    return out


def auc(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """Area under the ROC curve (ties count half); None unless both classes are present."""
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        return None
    order = sorted(zip(scores, labels))
    rank_sum, i = 0.0, 0
    while i < len(order):
        j = i
        while j < len(order) and order[j][0] == order[i][0]:
            j += 1
        rank_sum += (i + j + 1) / 2 * sum(label for _, label in order[i:j])
        i = j
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def _interval(rows: Sequence[Scored], statistic: Callable[[Sequence[Scored]], float | None],
              stretch_ms: int, seed: int = 1) -> tuple[float, float] | None:
    """95 % block bootstrap interval; a block is everything forecast within ``stretch_ms``."""
    by_stretch: dict[int, list[Scored]] = {}
    for r in rows:
        by_stretch.setdefault((r.forecast.ts - rows[0].forecast.ts) // stretch_ms, []).append(r)
    blocks = list(by_stretch.values())
    if len(blocks) < 5:
        return None
    rng = random.Random(seed)
    values = []
    for _ in range(RESAMPLES):
        value = statistic([r for b in rng.choices(blocks, k=len(blocks)) for r in b])
        if value is not None:
            values.append(value)
    if len(values) < RESAMPLES / 2:
        return None
    values.sort()
    return values[int(0.025 * (len(values) - 1))], values[int(0.975 * (len(values) - 1))]


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _buy_auc(rows: Sequence[Scored]) -> float | None:
    return auc([r.forecast.p_buy for r in rows], [r.net_pct > 0 for r in rows])


def evaluate_skill(rows: Sequence[Scored], tf_ms: int, horizon: int = HORIZON_CANDLES) -> SkillReport:
    """``rows`` oldest first; several journals may be mixed if they share the timeframe."""
    windows, last = 0, None
    for r in rows:
        if last is None or r.forecast.ts >= last + horizon * tf_ms:
            windows, last = windows + 1, r.forecast.ts
    interval = _interval(rows, _buy_auc, stretch_ms=4 * horizon * tf_ms)
    if windows < MIN_WINDOWS or interval is None:
        verdict = NOT_ENOUGH
    else:
        verdict = SKILLED if interval[0] > 0.5 else UNSKILLED
    liked = [r.net_pct for r in rows if r.forecast.p_buy >= 0.5]
    return SkillReport(
        forecasts=len(rows), windows=windows,
        tp_predicted=_mean([r.forecast.p_tp for r in rows]), tp_real=_mean([float(r.tp_first) for r in rows]),
        stop_predicted=_mean([r.forecast.p_stop for r in rows]), stop_real=_mean([float(r.stop_first) for r in rows]),
        auc=_buy_auc(rows), auc_low=interval[0] if interval else None, auc_high=interval[1] if interval else None,
        mean_net_pct=_mean([r.net_pct for r in rows]), mean_net_liked_pct=_mean(liked) if liked else None,
        verdict=verdict,
    )


def render_skill(report: SkillReport) -> str:
    r, num = report, format_number
    if r.auc is None:
        ranking = "n/d"
    else:
        ranking = num(r.auc)
        if r.auc_low is not None and r.auc_high is not None:
            ranking += f" (95 %: {num(r.auc_low)} a {num(r.auc_high)}; 0,50 = azar)"
    liked = "n/d" if r.mean_net_liked_pct is None else f"{num(r.mean_net_liked_pct, signed=True)} %"
    explanation = {
        SKILLED: "Sus probabilidades ordenan mejor que el azar: se puede evaluar darle voto.",
        UNSKILLED: "Sus probabilidades no distinguen las compras buenas de las malas: no debería decidir.",
        NOT_ENOUGH: f"Hacen falta al menos {MIN_WINDOWS} ventanas independientes para opinar.",
    }[r.verdict]
    return "\n".join([
        f"Pronósticos con resultado  {r.forecasts} ({r.windows} ventanas independientes)",
        f"Toca la ganancia primero   predijo {num(100 * r.tp_predicted, 0)} %, pasó {num(100 * r.tp_real, 0)} %",
        f"Toca el stop primero       predijo {num(100 * r.stop_predicted, 0)} %, pasó {num(100 * r.stop_real, 0)} %",
        f"Capacidad de ordenar (AUC) {ranking}",
        f"Resultado medio por compra {num(r.mean_net_pct, signed=True)} % todas · {liked} las que Jev aprobaba",
        "",
        f"Veredicto: {r.verdict.upper()}. {explanation}",
    ])
