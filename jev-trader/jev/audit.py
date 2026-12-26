"""Does somebody else's strategy beat buy and hold? An independent check of its daily weights.

    python -m jev.audit --prices btc.csv --weights strategy.csv [--trials 20] [--json out.json]

``prices`` is a daily candle CSV (the format of `jev download`). ``weights`` has the columns
``date,weight``: the fraction of the money (0 to 1) wanted after seeing that day's close. A day
without a row keeps the previous weight, and prices older than the first weight are left out: the
strategy said nothing about them. The strategy itself is never needed.

Every weight is filled at the NEXT open, plus costs, and the result is compared with holding
the same coin:

- the money: total return of both;
- the skill: alpha, what is earned beyond always holding the same fixed fraction. Sitting in
  cash while the market falls "beats" holding without any skill, and alpha does not count it.

The usual ways a backtest lies are tested one by one: costs, a single lucky period, a few lucky
days, looking at the future, and picking the best of many attempts (``trials``).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from itertools import accumulate
from pathlib import Path

from .market.csv_source import load_candles
from .models import Candle, JevError

DAY_MS = 86_400_000
DAYS_PER_YEAR = 365
BLOCK = 20  # daily returns are resampled in blocks: nearby days are alike
MIN_DAYS = 180  # below this nothing is ever proven
PERIODS = 3
MAX_TRIALS = 10_000  # the resamples grow with the attempts: more than this would look hung

WINS, LOSES, UNPROVEN = "le gana", "no le gana", "no demostrado"


class AuditError(JevError):
    """The input cannot be audited."""


def simulate(candles: Sequence[Candle], weights: Sequence[float], cost_pct: float,
             same_close: bool = False) -> tuple[list[float], list[float]]:
    """Daily returns of the strategy and of holding, marked at each close.

    ``weights[i]`` is decided at the close of candle ``i`` and filled at the open of ``i + 1``
    (``same_close`` fills it at the close it was decided on, which nobody can do: it is only
    used to detect strategies that live on that instant). The position is touched only when the
    wanted weight changes. The first candle only decides; holding buys at the second open.
    """
    if len(candles) != len(weights):
        raise AuditError("hace falta un peso por vela")
    rate = cost_pct / 100
    cash, coins, applied = 1.0, 0.0, 0.0
    before, hold_before = 1.0, 1.0
    first_price = candles[0].close if same_close else candles[1].open
    hold_coins = 1 / (first_price * (1 + rate))
    strategy, hold = [], []
    for previous, candle, weight in zip(candles, candles[1:], weights):
        price = previous.close if same_close else candle.open
        if weight != applied:
            total = cash + coins * price
            gap = weight * total - coins * price
            if gap > 0:  # the cost of a purchase comes out of the money spent
                spent = min(gap, cash)
                coins += spent / (price * (1 + rate))
                cash -= spent
            else:
                sold = min(-gap / price, coins)
                coins = 0.0 if weight == 0 else coins - sold
                cash += sold * price * (1 - rate)
            applied = weight
        value, hold_value = cash + coins * candle.close, hold_coins * candle.close
        strategy.append(value / before - 1)
        hold.append(hold_value / hold_before - 1)
        before, hold_before = value, hold_value
    return strategy, hold


def growth_pct(returns: Sequence[float]) -> float:
    return (math.prod(1 + r for r in returns) - 1) * 100


def _fit(n: int, sx: float, sy: float, sxx: float, sxy: float) -> tuple[float, float]:
    variance = sxx - sx * sx / n
    beta = (sxy - sx * sy / n) / variance if variance > 1e-18 else 0.0
    return (sy - beta * sx) / n * DAYS_PER_YEAR * 100, beta


def alpha_beta(strategy: Sequence[float], hold: Sequence[float]) -> tuple[float, float]:
    """Alpha (percent per year) and beta of daily returns against holding."""
    return _fit(len(hold), sum(hold), sum(strategy), sum(x * x for x in hold),
                sum(x * y for x, y in zip(hold, strategy)))


def alpha_interval(strategy: Sequence[float], hold: Sequence[float], confidence: float = 0.95,
                   resamples: int = 4000, seed: int = 7) -> tuple[float, float]:
    """Circular block bootstrap interval of alpha: days are resampled in pairs."""
    n = len(hold)
    x, y = list(hold) + list(hold[:BLOCK]), list(strategy) + list(strategy[:BLOCK])
    sums = [[0.0, *accumulate(v)] for v in (x, y, [a * a for a in x], [a * b for a, b in zip(x, y)])]
    blocks = [tuple(s[i + BLOCK] - s[i] for s in sums) for i in range(n)]
    rng, count, values = random.Random(seed), n // BLOCK, []
    for _ in range(resamples):
        values.append(_fit(count * BLOCK, *map(sum, zip(*rng.choices(blocks, k=count))))[0])
    values.sort()
    tail = (1 - confidence) / 2
    return values[int(tail * (resamples - 1))], values[math.ceil((1 - tail) * (resamples - 1))]


def years_to_prove(alpha_pct: float, low: float, high: float, years: float, confidence: float = 0.95) -> float | None:
    """Years of data that would separate this alpha from zero 4 times out of 5, if it is real."""
    if alpha_pct <= 0 or high <= low:
        return None
    z = {0.95: 1.96}.get(confidence) or _normal_quantile(1 - (1 - confidence) / 2)
    error_one_year = (high - low) / (2 * z) * math.sqrt(years)
    return ((z + 0.84) * error_one_year / alpha_pct) ** 2


def _normal_quantile(p: float) -> float:
    from statistics import NormalDist

    return NormalDist().inv_cdf(p)


@dataclass
class Audit:
    days: int
    first_day: str
    last_day: str
    verdict: str
    return_pct: float
    hold_return_pct: float
    double_cost_return_pct: float
    double_cost_alpha_pct: float
    exposure_pct: float
    changes: int
    alpha_pct: float
    alpha_low_pct: float
    alpha_high_pct: float
    beta: float
    trials: int
    periods_won: int
    periods: list[dict] = field(default_factory=list)
    without_best_days_alpha_pct: float = 0.0
    best_days: int = 0
    late_alpha_pct: float = 0.0
    years_needed: float | None = None
    warnings: list[str] = field(default_factory=list)


def _day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def audit(candles: Sequence[Candle], weights: Sequence[float], cost_pct: float = 0.15, trials: int = 1,
          resamples: int = 4000) -> Audit:
    """Judge a series of daily weights. ``trials``: how many variants were tried before this one."""
    if trials < 1:
        raise AuditError("trials tiene que ser 1 o más")
    if trials > MAX_TRIALS:
        # Refused rather than capped: a capped number would make the verdict easier to pass.
        raise AuditError(f"trials puede ser como máximo {MAX_TRIALS}")
    if not (math.isfinite(cost_pct) and 0 <= cost_pct < 50):
        raise AuditError("el costo tiene que estar entre 0 y 50 %")
    if len(candles) < BLOCK * PERIODS:
        raise AuditError(f"hacen falta al menos {BLOCK * PERIODS} velas diarias")
    for a, b in zip(candles, candles[1:]):
        if b.timestamp - a.timestamp != DAY_MS:
            raise AuditError(f"los precios tienen que ser diarios y sin huecos: {_day(a.timestamp)} → {_day(b.timestamp)}")
    if any(not (math.isfinite(w) and 0 <= w <= 1) for w in weights):
        raise AuditError("cada peso tiene que estar entre 0 y 1 (sin deuda ni ventas en corto)")

    strategy, hold = simulate(candles, weights, cost_pct)
    n, confidence = len(hold), 1 - 0.05 / trials
    alpha, beta = alpha_beta(strategy, hold)
    low, high = alpha_interval(strategy, hold, confidence, max(resamples, 200 * trials))
    costly, costly_hold = simulate(candles, weights, cost_pct * 2)
    costly_alpha = alpha_beta(costly, costly_hold)[0]

    periods = []
    for k in range(PERIODS):
        a, b = n * k // PERIODS, n * (k + 1) // PERIODS
        s, h = strategy[a:b], hold[a:b]
        item = {"from": _day(candles[a + 1].timestamp), "to": _day(candles[b].timestamp),
                "return_pct": growth_pct(s), "hold_return_pct": growth_pct(h), "alpha_pct": alpha_beta(s, h)[0]}
        item["won"] = item["return_pct"] > item["hold_return_pct"] and item["alpha_pct"] > 0
        periods.append(item)

    # The 1 % of days that helped most, against what a fixed fraction would have earned on them.
    excess = [s - beta * h for s, h in zip(strategy, hold)]
    dropped = max(1, n // 100)
    best = set(sorted(range(n), key=excess.__getitem__)[-dropped:])
    kept = [i for i in range(n) if i not in best]
    without_best = alpha_beta([strategy[i] for i in kept], [hold[i] for i in kept])[0]

    late, late_hold = simulate(candles, [0.0, *weights[:-1]], cost_pct)
    late_alpha = alpha_beta(late, late_hold)[0]

    # An edge that needs the very next open may come from tomorrow's prices: not proven, whatever else it passes.
    instant = alpha > 0 and late_alpha < alpha / 2
    warnings = []
    if n < MIN_DAYS:
        warnings.append(f"sólo {n} días: no alcanza para demostrar nada")
    changes = sum(a != b for a, b in zip([0.0, *weights], weights[:-1]))
    if changes == 0:
        warnings.append("nunca compra: no hay nada que medir")
    if alpha > 0:
        if costly_alpha <= 0:
            warnings.append("la ventaja desaparece con costos dobles")
        if instant:
            warnings.append("actuar un día tarde se come más de la mitad de la ventaja: puede estar usando datos "
                            "del futuro, y así no se da por demostrada")
        if without_best <= 0:
            warnings.append(f"toda la ventaja sale de {dropped} día(s) de {n}")
    wins = sum(p["won"] for p in periods)
    total, hold_total = growth_pct(strategy), growth_pct(hold)
    if total <= hold_total or alpha <= 1e-9:
        verdict = LOSES
    elif low > 0 and costly_alpha > 0 and wins == PERIODS and n >= MIN_DAYS and not instant:
        verdict = WINS
    else:
        verdict = UNPROVEN
    return Audit(
        days=n, first_day=_day(candles[1].timestamp), last_day=_day(candles[-1].timestamp), verdict=verdict,
        return_pct=total, hold_return_pct=hold_total, double_cost_return_pct=growth_pct(costly),
        double_cost_alpha_pct=costly_alpha, exposure_pct=100 * sum(weights[:-1]) / n, changes=changes,
        alpha_pct=alpha, alpha_low_pct=low, alpha_high_pct=high, beta=beta, trials=trials, periods_won=wins,
        periods=periods, without_best_days_alpha_pct=without_best, best_days=dropped, late_alpha_pct=late_alpha,
        years_needed=years_to_prove(alpha, low, high, n / DAYS_PER_YEAR, confidence), warnings=warnings)


def load_weights(path: Path, candles: Sequence[Candle]) -> tuple[list[Candle], list[float]]:
    """The candles from the first weight on, and one weight for each, from a ``date,weight`` CSV.
    Days without a row keep the last one."""
    wanted: dict[int, float] = {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            names = {(name or "").strip().lower(): name for name in reader.fieldnames or []}
            if not {"date", "weight"} <= names.keys():
                raise AuditError(f"{path.name}: faltan las columnas date,weight")
            for row in reader:
                try:
                    day = date.fromisoformat((row[names["date"]] or "").strip())
                    weight = float(row[names["weight"]])
                except (TypeError, ValueError):
                    raise AuditError(f"{path.name}, línea {reader.line_num}: fecha o peso inválido") from None
                ts = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)
                if ts in wanted:
                    raise AuditError(f"{path.name}, línea {reader.line_num}: fecha repetida {day}")
                wanted[ts] = weight
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise AuditError(f"no se puede leer {path}: {exc}") from exc
    known = {c.timestamp for c in candles}
    if not wanted:
        raise AuditError(f"{path.name}: no tiene ningún peso")
    unknown = [ts for ts in wanted if ts not in known]
    if unknown:
        raise AuditError(f"{path.name}: hay {len(unknown)} fecha(s) sin precio, la primera {_day(min(unknown))}")
    # Older days are not "in cash": counting them would credit or blame a strategy for days it never saw.
    covered = [c for c in candles if c.timestamp >= min(wanted)]
    weights, current = [], 0.0
    for candle in covered:
        current = wanted.get(candle.timestamp, current)
        weights.append(current)
    return covered, weights


def render(a: Audit) -> str:
    lines = [
        f"VEREDICTO: {a.verdict} a comprar y mantener",
        f"{a.first_day} → {a.last_day} ({a.days} días) · invertida {a.exposure_pct:.0f} % · {a.changes} cambios de posición",
        f"Plata: {a.return_pct:+.1f} % contra {a.hold_return_pct:+.1f} % de mantener "
        f"(costos dobles: {a.double_cost_return_pct:+.1f} %)",
        f"Ventaja propia (alfa): {a.alpha_pct:+.1f} % por año, entre {a.alpha_low_pct:+.1f} y {a.alpha_high_pct:+.1f}"
        + (f" (corregido por {a.trials} intentos)" if a.trials > 1 else ""),
        f"Períodos ganados: {a.periods_won} de {len(a.periods)}",
    ]
    lines += [f"  {p['from']} → {p['to']}: {p['return_pct']:+.1f} % contra {p['hold_return_pct']:+.1f} %, "
              f"alfa {p['alpha_pct']:+.1f} %{' · ganado' if p['won'] else ''}" for p in a.periods]
    if a.years_needed is not None and a.verdict == UNPROVEN:
        lines.append(f"Si esa ventaja fuera real, harían falta unos {a.years_needed:.0f} años de datos para demostrarla")
    lines += [f"AVISO: {w}" for w in a.warnings]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jev.audit", description=__doc__.splitlines()[0])
    parser.add_argument("--prices", required=True, type=Path, help="CSV de velas diarias")
    parser.add_argument("--weights", required=True, type=Path, help="CSV date,weight (0 a 1), decidido al cierre")
    parser.add_argument("--cost", type=float, default=0.15, help="costo por lado en %% (por defecto 0,15)")
    parser.add_argument("--trials", type=int, default=1, help="cuántas variantes se probaron antes de elegir esta")
    parser.add_argument("--json", type=Path, help="guardar también el resultado completo")
    args = parser.parse_args(argv)
    try:
        prices = load_candles(args.prices)
        candles, weights = load_weights(args.weights, prices)
        result = audit(candles, weights, args.cost, args.trials)
        if len(candles) < len(prices):
            result.warnings.append(f"{len(prices) - len(candles)} día(s) de precios anteriores al primer peso "
                                   "quedaron afuera")
        if args.json:
            args.json.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (JevError, OSError) as exc:
        print(f"PROBLEMA {exc}", file=sys.stderr)
        return 2
    print(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
