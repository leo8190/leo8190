"""Slow trend follower on daily closes: an ensemble of breakouts, sized by volatility.

Nine independent long/flat models, one per lookback (5 to 360 days). Each one:
    enters  when the close is the highest of its last N closes;
    exits   when the close falls to its trailing stop, the highest midpoint of the N-day
            channel seen since the entry (the stop never moves down).

    target weight = (models long / 9) x min(vol target / 90-day annualized volatility, 1)

The position is moved to the target only when it is off by more than a no-trade band, so
costs stay small. The rules and their parameters come from published work (Zarattini, Pagani
and Barbon, 2025, "Catching Crypto Trends"); they were not tuned on our data.

The state is recomputed from the closes on every decision, so a restart or a missed day
cannot corrupt it. An optional ``shadow`` engine (Jev) is asked for its forecast on every
decision and its answer is journaled, but it has no vote: `jev skill` measures it first.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from ..models import Action, Decision, MarketSnapshot, PortfolioView
from .base import DecisionEngine

logger = logging.getLogger(__name__)

LOOKBACKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
DAYS_PER_YEAR = 365  # crypto trades every day


@dataclass(frozen=True)
class TrendParams:
    lookbacks: tuple[int, ...] = LOOKBACKS
    vol_target_pct: float = 25.0  # annualized volatility a full position is scaled to
    vol_window: int = 90  # daily returns
    min_vol_returns: int = 60  # below this there is no position: volatility is unknown
    buffer_pct: float = 20.0  # no-trade band, % of the target weight


def breakout_is_long(closes: Sequence[float], lookback: int) -> bool:
    """State of one breakout model after the last close (oldest first). Never long without
    ``lookback`` closes."""
    highs: deque[int] = deque()  # indices whose closes can still be the window's maximum ...
    lows: deque[int] = deque()  # ... and minimum
    is_long, stop = False, 0.0
    for i, close in enumerate(closes):
        while highs and closes[highs[-1]] <= close:
            highs.pop()
        highs.append(i)
        while lows and closes[lows[-1]] >= close:
            lows.pop()
        lows.append(i)
        if highs[0] <= i - lookback:
            highs.popleft()
        if lows[0] <= i - lookback:
            lows.popleft()
        if i < lookback - 1:
            continue
        top, bottom = closes[highs[0]], closes[lows[0]]
        middle = (top + bottom) / 2
        if is_long:
            stop = max(stop, middle)
            is_long = close > stop
        elif close >= top > bottom:
            is_long, stop = True, middle
    return is_long


def annualized_volatility_pct(closes: Sequence[float], window: int, minimum: int) -> float | None:
    """Sample stdev of the last ``window`` daily log returns, annualized, in percent."""
    tail = closes[-(window + 1):]
    returns = [math.log(cur / prev) for prev, cur in zip(tail, tail[1:])]
    if len(returns) < max(minimum, 2):
        return None
    mean = math.fsum(returns) / len(returns)
    variance = math.fsum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return math.sqrt(variance * DAYS_PER_YEAR) * 100.0


class TrendDecisionEngine:
    """Target-weight engine; see the module docstring. Only meaningful on 1d candles."""

    name = "trend"

    def __init__(self, params: TrendParams | None = None, shadow: DecisionEngine | None = None) -> None:
        self.params = params or TrendParams()
        self.shadow = shadow

    def decide(self, snapshot: MarketSnapshot, portfolio: PortfolioView) -> Decision:
        """Never raises: any unexpected error returns HOLD (source="fallback")."""
        try:
            decision = self._decide(snapshot, portfolio)
        except Exception as exc:  # contract: decide() must never raise
            logger.warning("trend engine error: %s: %s", type(exc).__name__, exc)
            decision = Decision.hold(f"trend engine error ({type(exc).__name__})", source="fallback")
        return self._with_shadow(decision, snapshot, portfolio)

    def _decide(self, snapshot: MarketSnapshot, portfolio: PortfolioView) -> Decision:
        p, closes = self.params, snapshot.closes
        volatility = annualized_volatility_pct(closes, p.vol_window, p.min_vol_returns)
        if volatility is None:
            return Decision.hold(f"trend: only {len(closes)} daily closes, volatility unknown", source=self.name)
        if portfolio.equity <= 0:
            return Decision.hold("trend: no equity", source=self.name)
        votes = sum(breakout_is_long(closes, n) for n in p.lookbacks)
        strength = votes / len(p.lookbacks)
        scale = min(p.vol_target_pct / volatility, 1.0) if volatility > 0 else 1.0
        target = strength * scale
        current = portfolio.position_value / portfolio.equity
        why = (f"trend: {votes}/{len(p.lookbacks)} breakouts long, volatility {volatility:.0f}%/yr "
               f"-> target {target:.1%} of equity (now {current:.1%})")
        if target <= 0 and not portfolio.in_position:
            return Decision.hold(f"{why}: stay flat", source=self.name)
        if target > 0 and portfolio.in_position and abs(target - current) < target * p.buffer_pct / 100.0:
            return Decision.hold(f"{why}: inside the {p.buffer_pct:g}% band", source=self.name)
        buying = target > current
        return Decision(
            action=Action.BUY if buying else Action.SELL,
            confidence=strength,
            size_pct=target - current if buying else 1.0 - target / current,
            target_weight=target,
            reasoning=why,
            source=self.name,
        )

    def _with_shadow(self, decision: Decision, snapshot: MarketSnapshot, portfolio: PortfolioView) -> Decision:
        """Append the shadow engine's forecast (always asked as if flat) and its cost fields."""
        if self.shadow is None:
            return decision
        flat = PortfolioView(quote_currency=portfolio.quote_currency, base_currency=portfolio.base_currency,
                             cash=portfolio.equity, base_qty=0.0, equity=portfolio.equity)
        try:
            forecast = self.shadow.decide(snapshot, flat)
        except Exception as exc:  # engines must not raise, but a forecast must never stop a trade
            logger.warning("shadow engine raised %s", type(exc).__name__)
            return decision
        return decision.model_copy(update={
            "reasoning": f"{decision.reasoning} | shadow, no vote: {forecast.reasoning}",
            "model": forecast.model,
            "latency_ms": forecast.latency_ms,
            "input_tokens": forecast.input_tokens,
            "output_tokens": forecast.output_tokens,
            "cost_usd": forecast.cost_usd,
        })
