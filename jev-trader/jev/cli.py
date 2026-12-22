"""Command-line interface: ``jev <command>``.

Settings come from the environment / ``.env`` (``jev.config.load_settings``); flags override them.
Exit codes: 0 ok, 1 runtime error, 2 configuration or usage error.
Secrets are never printed. Heavy imports (ccxt, anthropic) happen per command.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .config import LIVE_CONFIRM_PHRASE, Settings, load_dotenv, load_settings
from .models import Candle, ConfigError, Decision, JevError, MarketSnapshot, PortfolioView

logger = logging.getLogger(__name__)

EXIT_OK, EXIT_RUNTIME, EXIT_CONFIG = 0, 1, 2
DEFAULT_REPORT = "reports/backtest.html"
DEFAULT_CANDLES = 2000
DEFAULT_MAX_LLM_CALLS = 200
DEFAULT_WARMUP = 60
LLM_COST_CONFIRM_USD = 1.0  # a Claude backtest above this worst case needs --yes
TYPICAL_OUTPUT_TOKENS = 150
SCHEMA_OVERHEAD_TOKENS = 400  # structured-output schema + formatting, rough and conservative
CHARS_PER_TOKEN = 3  # conservative (real ratio is closer to 3.5-4 for this prompt)
# Jev tokenizes numbers densely: real calls (Oct 2026) used ~1,250 input tokens for ~2,400 chars
# of state + questions JSON (~1.9 chars/token). 1.8 keeps the estimate slightly above reality.
JEV_CHARS_PER_TOKEN = 1.8


class UsageError(Exception):
    """Invalid combination of command-line flags (exit code 2)."""


# ---------------------------------------------------------------------------- helpers


class _StderrHandler(logging.StreamHandler):
    """Always writes to the *current* ``sys.stderr`` (safe when stderr is swapped)."""

    def __init__(self) -> None:
        super().__init__()

    @property  # type: ignore[override]
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, value: Any) -> None:  # StreamHandler assigns it in __init__
        pass


class _SecretFilter(logging.Filter):
    """Replaces known secrets (API keys) with *** in every record the CLI prints.

    Library debug logs (``-vv``) can include request headers, e.g. ccxt logs the
    exchange API key header; this keeps the "secrets are never printed" promise.
    """

    MIN_LENGTH = 6

    def __init__(self) -> None:
        super().__init__()
        self.secrets: set[str] = set()

    def add(self, *secrets: str | None) -> None:
        self.secrets.update(s for s in secrets if s and len(s) >= self.MIN_LENGTH)

    def _redact(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:  # a broken format string: let the handler report it
            return True
        redacted = self._redact(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        return True


_SECRET_FILTER = _SecretFilter()
_API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TYPESAFE_API_KEY")


def _protect_secrets(settings: Settings) -> None:
    _SECRET_FILTER.add(settings.api_key, settings.api_secret, *(os.environ.get(var) for var in _API_KEY_VARS))


def _configure_logging(verbosity: int) -> None:
    level = logging.WARNING if verbosity <= 0 else logging.INFO if verbosity == 1 else logging.DEBUG
    root = logging.getLogger()
    if not any(isinstance(h, _StderrHandler) for h in root.handlers):
        handler = _StderrHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))
        handler.addFilter(_SECRET_FILTER)
        root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "anthropic", "ccxt", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING if verbosity < 2 else logging.DEBUG)


def _fmt(value: float | None, decimals: int = 2, signed: bool = False) -> str:
    from .metrics import format_number

    return "n/d" if value is None else format_number(value, decimals, signed)


def _fmt_price(value: float | None) -> str:
    if value is None:
        return "n/d"
    return _fmt(value, 2 if abs(value) >= 1 else 6)


def _iso(ts: int | None) -> str:
    from .engine import iso_utc

    return iso_utc(ts)


def _export_api_keys(env_file: str | None) -> None:
    """Make ANTHROPIC_API_KEY / TYPESAFE_API_KEY from .env visible to the SDKs (they only read os.environ)."""
    if not env_file:
        return
    values = load_dotenv(env_file)
    for var in ("ANTHROPIC_API_KEY", "TYPESAFE_API_KEY"):
        if not os.environ.get(var) and values.get(var):
            os.environ[var] = values[var]


def _has_anthropic_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def _load_settings(args: argparse.Namespace) -> Settings:
    from .market.timeframes import is_valid_timeframe

    settings = load_settings(dotenv_path=args.env_file, engine=getattr(args, "engine", None))
    overrides: dict[str, Any] = {}
    for attr in ("symbol", "symbols", "timeframe"):
        value = getattr(args, attr, None)
        if value:
            overrides[attr] = value
    journal = getattr(args, "journal", None)
    if journal and getattr(args, "journal_overrides_settings", True):
        overrides["journal_path"] = journal
    if overrides:
        settings = settings.with_overrides(**overrides)
    if not is_valid_timeframe(settings.timeframe):
        raise ConfigError(f"JEV_TIMEFRAME {settings.timeframe!r} is not valid (use e.g. 1m, 5m, 1h, 1d)")
    return settings


def _flat_view(settings: Settings) -> PortfolioView:
    cash = settings.paper_start_cash
    return PortfolioView(
        quote_currency=settings.quote_currency, base_currency=settings.base_currency,
        cash=cash, base_qty=0.0, equity=cash,
    )


def _ai_model(settings: Settings) -> str | None:
    """Which model the engine consults: "jev", "claude" or None (rules only)."""
    if settings.engine == "hybrid":
        return settings.hybrid_confirmer
    return settings.engine if settings.engine in ("jev", "claude") else None


def _ai_model_label(settings: Settings) -> str:
    if _ai_model(settings) == "jev":
        return f"{settings.jev_model} (Jev · TypeSafe AI)"
    return settings.claude_model


def _warn_missing_llm_key(settings: Settings) -> None:
    model = _ai_model(settings)
    if model == "jev":
        if not os.environ.get("TYPESAFE_API_KEY"):
            print(
                "Aviso: TYPESAFE_API_KEY no está configurada; cada consulta a Jev devolverá HOLD "
                "(fallback seguro). Usá --engine rules o configurá la clave en .env.",
                file=sys.stderr,
            )
        return
    if model == "claude" and not _has_anthropic_credentials():
        print(
            "Aviso: ANTHROPIC_API_KEY no está configurada; cada consulta a Claude devolverá HOLD "
            "(fallback seguro). Usá --engine rules o configurá la clave en .env.",
            file=sys.stderr,
        )


def _public_market(settings: Settings) -> Any:
    """Read-only public market data from the real exchange (no keys, never places orders)."""
    from .market.ccxt_source import CcxtMarket

    return CcxtMarket(settings.exchange, use_testnet=False)


def _parse_day(value: str) -> int:
    from .market.csv_source import parse_timestamp

    try:
        return parse_timestamp(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"fecha inválida {value!r} (usá YYYY-MM-DD): {exc}") from None


def _positive_amount(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"se esperaba un monto, no {value!r}") from None
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError(f"debe ser mayor que cero, no {value}")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"se esperaba un entero, no {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"debe ser >= 1, no {number}")
    return number


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"se esperaba un entero, no {value!r}") from None
    if number < 0:
        raise argparse.ArgumentTypeError(f"debe ser >= 0, no {number}")
    return number


# ---------------------------------------------------------------------------- backtest


def _backtest_candles(args: argparse.Namespace, settings: Settings) -> tuple[list[Candle], str, bool]:
    """(candles, source label, is historical market data)."""
    if args.source == "synthetic":
        from .market.synthetic import SyntheticMarket

        count = args.candles or DEFAULT_CANDLES
        market = SyntheticMarket(seed=args.seed, timeframe=settings.timeframe, initial_history=0)
        return market.generate(count), f"sintético (seed {args.seed})", False
    if args.source == "csv":
        if not args.csv:
            raise UsageError("--source csv requiere --csv RUTA")
        from .market.csv_source import CsvMarket

        candles = CsvMarket(args.csv, settings.timeframe).candles
        if args.candles:
            candles = candles[-args.candles:]
        return candles, f"CSV {args.csv}", True
    from .market.timeframes import timeframe_to_ms

    count = args.candles or DEFAULT_CANDLES
    tf_ms = timeframe_to_ms(settings.timeframe)
    until = int(time.time() * 1000)
    candles = _public_market(settings).download_history(
        settings.symbol, settings.timeframe, until - (count + 1) * tf_ms, until
    )
    return candles[-count:], f"{settings.exchange} (datos públicos)", True


def _llm_cost_per_call(settings: Settings, candles: Sequence[Candle]) -> tuple[float, float]:
    """(typical, worst case) USD per model call, from a real prompt of this data set."""
    from .features import build_snapshot

    snapshot = build_snapshot(settings.symbol, settings.timeframe, candles[: settings.history_candles])
    if _ai_model(settings) == "jev":
        import json

        from .brain.jev_engine import REWARD_RISK, _flat_questions, build_state, reference_stop_pct

        cost_pct = 2.0 * (settings.fee_pct + settings.slippage_pct)
        state = build_state(snapshot, _flat_view(settings), cost_pct)
        risk = settings.risk
        stop_pct = reference_stop_pct(snapshot.indicators.atr_pct, risk.min_stop_pct, risk.max_stop_pct,
                                      risk.default_stop_pct)
        questions = _flat_questions(f"12 candles of {settings.timeframe}", snapshot.price, stop_pct,
                                    stop_pct * REWARD_RISK, cost_pct)
        chars = len(json.dumps(state)) + len(json.dumps({k: q.model_dump() for k, q in questions.items()}))
        in_tokens = chars / JEV_CHARS_PER_TOKEN
        cost = in_tokens * settings.jev_price_per_mtok_input / 1_000_000  # Jev output tokens are free
        return cost, cost
    from .brain.claude_engine import SYSTEM_PROMPT, format_prompt, price_for

    prompt = format_prompt(snapshot, _flat_view(settings))
    in_tokens = (len(SYSTEM_PROMPT) + len(prompt)) / CHARS_PER_TOKEN + SCHEMA_OVERHEAD_TOKENS
    in_price, out_price = price_for(settings.claude_model)
    typical = (in_tokens * in_price + TYPICAL_OUTPUT_TOKENS * out_price) / 1_000_000
    worst = (in_tokens * in_price + settings.claude_max_tokens * out_price) / 1_000_000
    return typical, worst


def _settings_summary(
    settings: Settings, source: str, candles: int, warmup: int, max_llm_calls: int | None
) -> dict[str, str]:
    r = settings.risk
    summary = {
        "Datos": source,
        "Símbolo": settings.symbol,
        "Timeframe": settings.timeframe,
        "Velas": str(candles),
        "Warm-up (velas)": str(warmup),
        "Motor": settings.engine,
    }
    if _ai_model(settings):
        summary["Modelo"] = _ai_model_label(settings)
        summary["Máx. llamadas IA"] = str(max_llm_calls)
    if settings.engine == "hybrid":
        summary["Heartbeat híbrido (velas)"] = str(settings.heartbeat_candles)
    summary.update({
        "Capital inicial": _fmt(settings.paper_start_cash),
        "Comisión por lado": f"{_fmt(settings.fee_pct, 3)} %",
        "Slippage por lado": f"{_fmt(settings.slippage_pct, 3)} %",
        "Riesgo por operación": f"{_fmt(r.risk_per_trade_pct)} %",
        "Posición máxima": f"{_fmt(r.max_position_pct)} %",
        "Pérdida diaria máx.": f"{_fmt(r.max_daily_loss_pct)} %",
        "Drawdown máx.": f"{_fmt(r.max_drawdown_pct)} %",
        "Operaciones/día máx.": str(r.max_trades_per_day),
        "Confianza mínima": _fmt(r.min_confidence),
        "Cooldown (velas)": str(r.cooldown_candles),
        "Stop / TP por defecto": f"{_fmt(r.default_stop_pct)} % / {_fmt(r.default_take_profit_pct)} %",
        "Historia por decisión (velas)": str(settings.history_candles),
    })
    return summary


def cmd_backtest(args: argparse.Namespace, settings: Settings) -> int:
    from .backtest import run_backtest
    from .brain.factory import build_engine
    from .journal import Journal
    from .metrics import render_text_summary
    from .report import render_html_report, write_report

    if settings.engine == "trend":  # forecasts about the past prove nothing and cost money
        settings = settings.with_overrides(trend_shadow="none")
    candles, source, historical = _backtest_candles(args, settings)
    if len(candles) < args.warmup + 1:
        raise UsageError(f"hacen falta al menos {args.warmup + 1} velas (warm-up {args.warmup}), hay {len(candles)}")
    uses_llm = _ai_model(settings) is not None
    max_calls = args.max_llm_calls
    if uses_llm and max_calls is None:
        max_calls = DEFAULT_MAX_LLM_CALLS
    print(f"Backtest {settings.symbol} {settings.timeframe} · {len(candles)} velas · datos: {source} · "
          f"motor: {settings.engine}")
    if uses_llm:
        typical, worst = _llm_cost_per_call(settings, candles)
        calls = min(max_calls or 0, len(candles) - args.warmup)
        print(f"Coste IA estimado ({_ai_model_label(settings)}): hasta {calls} llamadas · "
              f"típico ~US${typical * calls:.4f}, peor caso ~US${worst * calls:.4f} "
              f"(US${typical:.6f}-{worst:.6f} por llamada). "
              f"El presupuesto diario (US${settings.max_ai_cost_usd_per_day:.2f}) también limita el gasto real.")
        if worst * calls > LLM_COST_CONFIRM_USD and not args.yes:
            print(f"El peor caso supera US${LLM_COST_CONFIRM_USD:.2f}: repetí con --yes para confirmar, "
                  "o bajá --max-ai-calls / --candles.", file=sys.stderr)
            return EXIT_CONFIG
        _warn_missing_llm_key(settings)

    engine = build_engine(settings)
    journal = Journal(args.journal) if args.journal else None
    progress = _progress_printer() if uses_llm else None
    try:
        result = run_backtest(
            candles, settings, engine, warmup=args.warmup, max_llm_calls=max_calls,
            journal=journal, historical_data=historical, progress=progress,
        )
    finally:
        if journal is not None:
            journal.close()
    warnings = list(result.warnings)
    if not historical:
        warnings.insert(0, "Datos sintéticos: no son el mercado real; sirven para probar el sistema, no la estrategia.")

    print()
    print(render_text_summary(result.metrics))
    a = result.actions
    print(f"\nDecisiones: {result.decisions} (BUY {a['BUY']} · SELL {a['SELL']} · HOLD {a['HOLD']}) · "
          f"aprobadas por riesgo: {result.approved} · fills: {len(result.fills)}")
    if warnings:
        print("\nAdvertencias:")
        for warning in warnings:
            print(f"  - {warning}")
    title = f"Jev Trader · backtest {settings.symbol} {settings.timeframe} · motor {settings.engine}"
    html = render_html_report(
        result.metrics, result.equity_curve, result.price_curve, result.trades, title,
        _settings_summary(settings, source, len(candles), args.warmup, max_calls), warnings,
    )
    path = write_report(args.report, html)
    print(f"\nInforme HTML: {path}")
    return EXIT_OK


def _progress_printer() -> Any:
    def progress(done: int, total: int) -> None:
        print(f"  progreso: {done}/{total} velas", file=sys.stderr)

    return progress


# ---------------------------------------------------------------------------- decide


def _indicator_line(snapshot: MarketSnapshot) -> str:
    ind = snapshot.indicators
    parts = [
        f"EMA9 {_fmt_price(ind.ema_fast)}",
        f"EMA21 {_fmt_price(ind.ema_slow)}",
        f"EMA50 {_fmt_price(ind.ema_trend)}",
        f"RSI {_fmt(ind.rsi, 1)}",
        f"MACD hist {_fmt(ind.macd_hist, 3)}",
        f"ATR {_fmt(ind.atr_pct, 2)} %",
        f"BB %b {_fmt(ind.bb_pct_b, 2)}",
        f"vol x{_fmt(ind.volume_ratio, 2)}",
    ]
    return " · ".join(parts)


def _print_decision(decision: Decision, elapsed_ms: float) -> None:
    stop = f"{_fmt(decision.stop_loss_pct)} %" if decision.stop_loss_pct is not None else "-"
    tp = f"{_fmt(decision.take_profit_pct)} %" if decision.take_profit_pct is not None else "-"
    print(f"Decisión     {decision.action.value} · confianza {_fmt(decision.confidence)} · "
          f"tamaño {_fmt(decision.size_pct)} · fuente {decision.source}")
    print(f"Stop / TP    {stop} / {tp}")
    print(f"Razonamiento {decision.reasoning or '-'}")
    llm = f" (modelo {_fmt(decision.latency_ms, 0)} ms)" if decision.latency_ms is not None else ""
    print(f"Latencia     {_fmt(elapsed_ms, 1)} ms total{llm}")
    model = f" · {decision.model}" if decision.model else ""
    print(f"Coste        US${decision.cost_usd:.5f} · tokens {decision.input_tokens} in / "
          f"{decision.output_tokens} out{model}")


def cmd_decide(args: argparse.Namespace, settings: Settings) -> int:
    from .brain.factory import build_engine
    from .engine import safe_decide
    from .features import build_snapshot

    if args.synthetic:
        from .market.synthetic import SyntheticMarket

        market: Any = SyntheticMarket(seed=args.seed, timeframe=settings.timeframe)
        source = f"sintético (seed {args.seed})"
    else:
        market = _public_market(settings)
        source = f"{settings.exchange} (datos públicos)"
    candles = market.fetch_candles(settings.symbol, settings.timeframe, settings.history_candles)
    if not candles:
        raise JevError("el mercado no devolvió velas cerradas")
    snapshot = build_snapshot(settings.symbol, settings.timeframe, candles)
    view = _flat_view(settings)
    _warn_missing_llm_key(settings)
    engine = build_engine(settings)

    started = time.perf_counter()
    decision = safe_decide(engine, snapshot, view)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    print("Jev Trader · decisión rápida (demo: NO se envían órdenes)")
    print(f"Mercado      {settings.symbol} {settings.timeframe} · {source} · {len(candles)} velas cerradas")
    print(f"Última vela  {_iso(snapshot.timestamp)} (apertura, UTC) · cierre {_fmt_price(snapshot.price)}")
    print(f"Indicadores  {_indicator_line(snapshot)}")
    print(f"Cartera      sin posición · efectivo {_fmt(view.cash)} {view.quote_currency}")
    print(f"Motor        {getattr(engine, 'name', settings.engine)}")
    _print_decision(decision, elapsed_ms)
    return EXIT_OK


# ---------------------------------------------------------------------------- paper / live


def _tick_printer(settings: Settings, totals: dict[str, float], label: str = "") -> Any:
    def on_tick(result: Any) -> None:
        totals["steps"] += 1
        decision = result.decision
        if decision is not None:
            totals["llm_cost"] += decision.cost_usd
        if result.status != "ok":
            print(f"[{_iso(result.timestamp)}] {label}{result.status} {', '.join(result.events)}".rstrip())
            return
        if decision is not None:
            verdict = "aprobada" if result.verdict and result.verdict.approved else "rechazada"
            what = f"{decision.action.value} ({decision.source}, conf {_fmt(decision.confidence)}, {verdict})"
            if decision.action.value == "HOLD":
                what = f"HOLD ({decision.source})"
        else:
            what = "sin decisión"
        halted = f" · HALT {result.halted}" if result.halted else ""
        print(f"[{_iso(result.timestamp)}] {label}precio {_fmt_price(result.price)} · {what} · "
              f"equity {_fmt(result.equity)} {settings.quote_currency}{halted}")
        for fill in result.fills:
            print(f"    -> {fill.side.value.upper()} {fill.quantity:.8g} @ {_fmt_price(fill.price)} "
                  f"(comisión {_fmt(fill.fee, 4)})")
        for trade in result.trades:
            print(f"    <- operación cerrada ({trade.exit_reason}): PnL {_fmt(trade.pnl, 2, signed=True)} "
                  f"({_fmt(trade.pnl_pct, 2, signed=True)} %)")
        for kind in result.events:
            print(f"    !! {kind}")

    return on_tick


def _graceful_sigint(engine: Any) -> Any:
    """First Ctrl+C: stop after the current step (an order in flight is still booked and
    journaled). A second Ctrl+C forces the exit (KeyboardInterrupt)."""

    def handler(*_: Any) -> None:
        if engine.stopping:
            raise KeyboardInterrupt
        print("\nCtrl+C: el bot se detiene al terminar el paso en curso (Ctrl+C otra vez para forzar).",
              file=sys.stderr)
        engine.stop()

    return handler


def _run_engine(engine: Any, **kwargs: Any) -> None:
    """``engine.run_forever`` with SIGTERM and Ctrl+C mapped to a graceful stop (restored afterwards)."""
    _with_graceful_stop(engine, lambda: engine.run_forever(**kwargs))


def _with_graceful_stop(engine: Any, run: Any) -> None:
    previous: dict[int, Any] = {}
    for sig, handler in ((signal.SIGTERM, lambda *_: engine.stop()), (signal.SIGINT, _graceful_sigint(engine))):
        try:
            previous[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):  # not in the main thread / unsupported platform
            pass
    try:
        run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _print_session_end(engine: Any, totals: dict[str, float]) -> None:
    p = engine.portfolio
    try:
        balances = engine.broker.balances()
        cash = f"{_fmt(balances.cash)} {p.quote_currency}"
    except JevError:
        cash = "n/d"
    position = f"{p.qty:.8g} {p.base_currency} @ {_fmt_price(p.avg_entry_price)}" if p.in_position else "sin posición"
    print(f"\nFin de la sesión: {int(totals['steps'])} pasos · efectivo {cash} · {position} · "
          f"operaciones cerradas {len(p.trades)} · PnL realizado {_fmt(p.realized_pnl, 2, signed=True)} · "
          f"coste IA de la sesión US${totals['llm_cost']:.4f}")
    if p.halted_reason:
        print(f"Trading detenido por kill switch: {p.halted_reason} (ver `jev status --reset-halt`).")


def cmd_paper(args: argparse.Namespace, settings: Settings) -> int:
    from .brain.factory import build_engine
    from .engine import TradingEngine
    from .execution.paper import PaperBroker
    from .journal import Journal
    from .lock import lock_journal

    if args.synthetic:
        from .market.synthetic import SyntheticMarket

        market: Any = SyntheticMarket(seed=args.seed, timeframe=settings.timeframe)
        label = "synthetic"
    else:
        if args.fast:
            raise UsageError("--fast solo tiene sentido con --synthetic")
        market = _public_market(settings)
        label = settings.exchange
    _warn_missing_llm_key(settings)
    broker = PaperBroker(settings.symbol, settings.paper_start_cash, settings.fee_pct, settings.slippage_pct)
    lock = lock_journal(settings.journal_path)
    journal = Journal(settings.journal_path)
    try:
        engine = TradingEngine(
            settings, market, broker, build_engine(settings), journal,
            state_key=f"paper:{label}:{settings.symbol}:{settings.timeframe}",
        )
        resumed = False if (args.synthetic or args.fresh) else engine.restore_state()
        print(f"Jev Trader · PAPER TRADING (dinero simulado) · {settings.symbol} {settings.timeframe} · datos: "
              f"{'sintéticos' if args.synthetic else label + ' (públicos)'} · motor {settings.engine} · "
              f"journal {settings.journal_path}" + (" · sesión reanudada" if resumed else ""))
        totals = {"steps": 0.0, "llm_cost": 0.0}
        printer = _tick_printer(settings, totals)

        def on_tick(result: Any) -> None:
            printer(result)
            if args.synthetic:
                market.advance()

        _run_engine(
            engine,
            max_iterations=args.max_iterations,
            wait_for_close=not args.synthetic,
            interval_s=0.0 if args.fast else 1.0,
            on_tick=on_tick,
        )
        _print_session_end(engine, totals)
    finally:
        journal.close()
        lock.close()
    return EXIT_OK


def _confirm_mainnet(args: argparse.Namespace, settings: Settings) -> bool:
    if args.yes and settings.live_confirm == LIVE_CONFIRM_PHRASE:
        print("Confirmación por --yes + JEV_LIVE_CONFIRM.")
        return True
    try:
        answer = input(f"Escribí el símbolo exacto ({settings.symbol}) para operar con DINERO REAL: ")
    except EOFError:
        return False
    return answer.strip() == settings.symbol


def cmd_live(args: argparse.Namespace, settings: Settings) -> int:
    if not settings.is_live:
        print(
            "El modo live está desactivado: requiere JEV_MODE=live y JEV_API_KEY/JEV_API_SECRET "
            "(para mainnet además JEV_USE_TESTNET=false y JEV_LIVE_CONFIRM). Usá `jev paper` para simular.",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    if settings.engine == "trend":
        raise UsageError("el motor trend no opera con `jev live`: usá `jev trend --testnet`")
    from .brain.factory import build_engine
    from .engine import TradingEngine
    from .execution.ccxt_broker import CcxtBroker
    from .journal import Journal
    from .lock import lock_journal
    from .market.ccxt_source import CcxtMarket
    from .portfolio import Portfolio

    network = "TESTNET (fondos de prueba)" if settings.use_testnet else "MAINNET — DINERO REAL"
    capital = (f"capital máximo {_fmt(settings.live_max_capital)} {settings.quote_currency} (JEV_LIVE_MAX_CAPITAL)"
               if settings.live_max_capital > 0 else
               f"usa TODO el {settings.quote_currency} libre de la cuenta (limitalo con JEV_LIVE_MAX_CAPITAL)")
    bar = "=" * 72
    print(f"{bar}\n  Jev Trader LIVE · órdenes REALES en {settings.exchange} {network}\n"
          f"  {settings.symbol} {settings.timeframe} · motor {settings.engine} · journal {settings.journal_path}\n"
          f"  {capital}\n"
          f"  Usá claves SIN permiso de retiro y con whitelist de IP. Ctrl+C detiene y guarda el estado.\n{bar}")
    allow_mainnet = False
    if not settings.use_testnet:
        if not _confirm_mainnet(args, settings):
            print("Confirmación inválida: no se opera en mainnet.", file=sys.stderr)
            return EXIT_CONFIG
        allow_mainnet = True
    _warn_missing_llm_key(settings)
    broker = CcxtBroker(
        settings.symbol, exchange_id=settings.exchange, api_key=settings.api_key, api_secret=settings.api_secret,
        use_testnet=settings.use_testnet, allow_mainnet=allow_mainnet, fee_pct_estimate=settings.fee_pct,
    )
    market = CcxtMarket(
        settings.exchange, use_testnet=settings.use_testnet, api_key=settings.api_key,
        api_secret=settings.api_secret, exchange=broker.exchange,
    )
    portfolio = Portfolio(
        settings.symbol, settings.quote_currency, settings.base_currency,
        dust_notional=settings.risk.min_order_notional,
    )
    net_label = "testnet" if settings.use_testnet else "mainnet"
    lock = lock_journal(settings.journal_path)
    journal = Journal(settings.journal_path)
    try:
        session = f"live:{net_label}:{settings.exchange}:{settings.symbol}:"
        orphaned = _open_positions_elsewhere(journal, f"engine:{session}", f"engine:{session}{settings.timeframe}")
        if orphaned:
            print(
                f"Hay una posición abierta guardada en otra sesión live ({', '.join(orphaned)}): con este "
                f"timeframe ({settings.timeframe}) el bot no la vería y quedaría sin stop. Volvé a correr con el "
                "JEV_TIMEFRAME de esa sesión hasta cerrarla (si ya la cerraste a mano, la reconciliación la da "
                "por cerrada al arrancar).",
                file=sys.stderr,
            )
            return EXIT_CONFIG
        engine = TradingEngine(
            settings, market, broker, build_engine(settings), journal, portfolio=portfolio,
            state_key=f"{session}{settings.timeframe}", max_capital=settings.live_max_capital,
        )
        if engine.restore_state():
            print("Estado anterior reanudado.")
        _warn_unmanaged_coins(engine, market, settings)
        totals = {"steps": 0.0, "llm_cost": 0.0}
        _run_engine(engine, max_iterations=args.max_iterations, on_tick=_tick_printer(settings, totals))
        _print_session_end(engine, totals)
    finally:
        journal.close()
        lock.close()
    return EXIT_OK


def trend_journal(base: str, symbol: str) -> str:
    """One journal per pair, next to ``base``: jev_trend.sqlite3 -> jev_trend_btcusdt.sqlite3."""
    path = Path(base)
    return str(path.with_name(f"{path.stem}_{symbol.replace('/', '').lower()}{path.suffix or '.sqlite3'}"))


def cmd_trend(args: argparse.Namespace, settings: Settings) -> int:
    """Daily trend strategy on several pairs with one loop. Paper, or test orders on the exchange
    testnet: there is deliberately no path to mainnet here."""
    from .brain.factory import build_engine
    from .engine import TradingEngine, run_engines
    from .execution.ccxt_broker import CcxtBroker
    from .execution.paper import PaperBroker
    from .journal import Journal
    from .lock import lock_journal
    from .portfolio import Portfolio

    testnet = args.testnet
    capital = args.capital or (settings.live_max_capital if testnet else settings.paper_start_cash)
    if testnet:
        if not settings.api_key or not settings.api_secret:
            raise ConfigError("--testnet necesita JEV_API_KEY y JEV_API_SECRET de la testnet")
        if capital <= 0:
            raise ConfigError("--testnet necesita --capital o JEV_LIVE_MAX_CAPITAL (fondos de prueba a repartir "
                              "entre los pares)")
        settings = settings.with_overrides(trend_shadow="none")  # the paper session already journals the forecasts
    pairs = settings.symbol_list
    share = capital / len(pairs)
    base = args.journal or ("jev_trend_testnet.sqlite3" if testnet else "jev_trend.sqlite3")
    if settings.trend_shadow == "jev" and not os.environ.get("TYPESAFE_API_KEY"):
        print("Aviso: sin TYPESAFE_API_KEY no se registran los pronósticos de Jev (no afecta las operaciones).",
              file=sys.stderr)
    # Decisions always read the real market. The testnet's candles have wicks that never happened
    # (10 of its 11 stops in Oct-Dec 2026 were false); it is only the place where orders are sent.
    market = _public_market(settings)
    session = f"live:testnet:{settings.exchange}" if testnet else f"paper:{settings.exchange}"
    _warn_dropped_pairs(base, pairs, session)
    engines: list[Any] = []
    files: list[Any] = []  # journals and their locks
    try:
        for pair in pairs:
            own = settings.with_overrides(symbol=pair)
            path = trend_journal(base, pair)
            files.append(lock_journal(path))
            journal = Journal(path)
            files.append(journal)
            if testnet:
                broker: Any = CcxtBroker(pair, exchange_id=own.exchange, api_key=own.api_key,
                                         api_secret=own.api_secret, use_testnet=True, fee_pct_estimate=own.fee_pct)
            else:
                broker = PaperBroker(pair, share, own.fee_pct, own.slippage_pct)
            portfolio = Portfolio(pair, own.quote_currency, own.base_currency,
                                  dust_notional=own.risk.min_order_notional if testnet else 0.0)
            engine = TradingEngine(
                own, market, broker, build_engine(own), journal, portfolio=portfolio,
                state_key=f"{session}:{pair}:{own.timeframe}", max_capital=share if testnet else 0.0,
            )
            engine.restore_state()
            engines.append(engine)
        r = settings.risk
        print(f"Jev Trader · TENDENCIA DIARIA · {', '.join(pairs)} · "
              f"{'órdenes de prueba en la TESTNET de ' + settings.exchange if testnet else 'PAPER (dinero simulado)'} · "
              f"{_fmt(share)} {settings.quote_currency} por par · volatilidad objetivo "
              f"{_fmt(settings.trend_vol_target_pct, 0)} % · kill switch {_fmt(r.max_daily_loss_pct, 0)} % diario / "
              f"{_fmt(r.max_drawdown_pct, 0)} % desde el máximo", flush=True)
        totals = {e.settings.symbol: {"steps": 0.0, "llm_cost": 0.0} for e in engines}
        printers = {e.settings.symbol: _tick_printer(e.settings, totals[e.settings.symbol], f"{e.settings.symbol} ")
                    for e in engines}

        def on_tick(engine: Any, result: Any) -> None:
            printers[engine.settings.symbol](result)
            if result.decision is not None:
                print(f"    {result.decision.reasoning}")
            sys.stdout.flush()  # the log must be readable while the bot waits for the next day

        # A candle published late may take an hour to appear before the day is given up.
        _with_graceful_stop(engines[0], lambda: run_engines(
            engines, args.max_iterations, on_tick=on_tick, grace_s=5.0, poll_s=30.0, max_candle_retries=120))
        for engine in engines:
            _print_session_end(engine, totals[engine.settings.symbol])
    finally:
        for file in reversed(files):
            file.close()
    return EXIT_OK


def _warn_dropped_pairs(base: str, pairs: Sequence[str], session: str) -> None:
    """A pair taken out of JEV_SYMBOLS while it holds a position is no longer managed: say so."""
    from .journal import Journal

    current = {trend_journal(base, pair) for pair in pairs}
    root = Path(base)
    for path in sorted(str(p) for p in root.parent.glob(f"{root.stem}_*{root.suffix or '.sqlite3'}")):
        if path in current:
            continue
        with Journal(path, read_only=True) as journal:
            for key in _open_positions_elsewhere(journal, f"engine:{session}:", ""):
                print(f"Aviso: hay una posición abierta que esta sesión NO gestiona ({key}, en {path}): "
                      "volvé a poner ese par en JEV_SYMBOLS para cerrarla.", file=sys.stderr)


def _open_positions_elsewhere(journal: Any, prefix: str, current_key: str) -> list[str]:
    """Saved live states for the same exchange/symbol (other timeframe) that hold a position."""
    from .portfolio import Portfolio

    found = []
    for key in journal.state_keys(prefix):
        raw = (journal.load_state(key) or {}).get("portfolio")
        if key != current_key and raw and Portfolio.from_state(raw).in_position:
            found.append(key.removeprefix("engine:"))
    return found


def _warn_unmanaged_coins(engine: Any, market: Any, settings: Settings) -> None:
    """Coins in the account the bot does not manage have no stop: say so at start."""
    try:
        base = engine.broker.balances().base_qty
        price = market.fetch_last_price(settings.symbol)
    except JevError as exc:
        logger.warning("could not check for unmanaged coins: %s", exc)
        return
    p = engine.portfolio
    extra = base - (p.qty if p.in_position else p.carry_qty)
    if extra * price >= settings.risk.min_order_notional:
        print(f"Aviso: la cuenta tiene {extra:.8g} {settings.base_currency} (~{_fmt(extra * price)} "
              f"{settings.quote_currency}) que el bot NO gestiona: sin stop ni take-profit. Pueden ser fondos "
              "previos (la testnet trae saldo inicial) o una posición de otra sesión/journal.", file=sys.stderr)


# ---------------------------------------------------------------------------- download / status


def cmd_download(args: argparse.Namespace, settings: Settings) -> int:
    from .market.csv_source import save_candles

    until = args.until if args.until is not None else int(time.time() * 1000)
    if until <= args.since:
        raise UsageError("--until debe ser posterior a --since")
    candles = _public_market(settings).download_history(settings.symbol, settings.timeframe, args.since, until)
    save_candles(args.out, candles)
    span = f"{_iso(candles[0].timestamp)} → {_iso(candles[-1].timestamp)}" if candles else "sin datos"
    print(f"{len(candles)} velas {settings.symbol} {settings.timeframe} de {settings.exchange} ({span}) "
          f"guardadas en {args.out}")
    return EXIT_OK


def _print_states(journal: Any, reset_halt: bool, settings: Settings) -> None:
    from .portfolio import Portfolio
    from .risk import RiskManager

    for key in journal.state_keys("engine:"):
        state = journal.load_state(key) or {}
        raw = state.get("portfolio")
        if not raw:
            continue
        p = Portfolio.from_state(raw)
        position = "sin posición"
        if p.in_position:
            position = (f"{p.qty:.8g} {p.base_currency} @ {_fmt_price(p.avg_entry_price)} "
                        f"(stop {_fmt_price(p.stop_loss)}, tp {_fmt_price(p.take_profit)})")
        halt = f" · HALT {p.halted_reason}" if p.halted_reason else ""
        print(f"  {key.removeprefix('engine:')}: {position} · PnL realizado {_fmt(p.realized_pnl, 2, signed=True)} · "
              f"última vela {_iso(state.get('last_candle_ts'))}{halt}")
        if reset_halt and p.halted_reason:
            previous = p.halted_reason
            RiskManager(settings.risk, settings.fee_pct, settings.slippage_pct).reset_kill_switch(p)
            state["portfolio"] = p.to_state()
            journal.save_state(key, state)
            journal.record_event(int(time.time() * 1000), "halt_reset", f"{key}: {previous} cleared by the operator")
            print(f"    halt '{previous}' eliminado (pico y equity diaria re-basados al último valor).")


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    from .journal import Journal

    path = settings.journal_path
    if path != ":memory:" and not Path(path).exists():
        print(f"Todavía no hay journal en {path}: ejecutá `jev paper` o `jev live` primero.")
        return EXIT_OK
    with Journal(path) as journal:
        s = journal.summary()
        a = s["actions"]
        print(f"Journal {path}")
        print(f"Decisiones   {s['decisions']} (BUY {a['BUY']} · SELL {a['SELL']} · HOLD {a['HOLD']}) · "
              f"aprobadas {s['approved']}")
        if s["sources"]:
            print("Fuentes      " + " · ".join(f"{k} {v}" for k, v in s["sources"].items()))
        latency = f" · latencia media {_fmt(s['avg_latency_ms'], 0)} ms" if s["avg_latency_ms"] is not None else ""
        print(f"IA           {s['llm_calls']} llamadas · US${s['llm_cost_usd']:.4f}{latency}")
        print(f"Fills        {s['fills']} · comisiones {_fmt(s['fees_paid'], 4)}")
        print(f"Operaciones  {s['trades']} (ganadoras {s['winning_trades']}) · PnL realizado "
              f"{_fmt(s['realized_pnl'], 2, signed=True)}")
        print(f"Eventos      {s['events']}")
        sessions = journal.state_keys("engine:")
        if len(sessions) > 1:
            print("Nota: los totales de arriba suman TODAS las sesiones de este journal (sintético, paper y live); "
                  "el PnL de cada una está en 'Estado guardado'. Usá --journal distintos para separarlas.")
        if sessions:
            print("Estado guardado:")
            _print_states(journal, args.reset_halt, settings)
        decisions = journal.recent_decisions(args.limit)
        if decisions:
            print(f"\nÚltimas {len(decisions)} decisiones:")
            for d in decisions:
                ok = "-" if d["action"] == "HOLD" else {True: "aprobada", False: "rechazada", None: "-"}[d["approved"]]
                reason = " ".join((d["reasoning"] or "").split())[:90]
                print(f"  {_iso(d['ts'])} {d['action']:<4} {d['source']:<8} conf {_fmt(d['confidence'])} "
                      f"{ok:<9} {reason}")
        events = journal.recent_events(args.limit)
        if events:
            print(f"\nÚltimos {len(events)} eventos:")
            for e in events:
                print(f"  {_iso(e['ts'])} {e['kind']}: {' '.join(e['message'].split())[:110]}")
    return EXIT_OK


def cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    from .forward_report import ReportUsageError, build_forward_report
    from .journal import Journal
    from .metrics import render_text_summary
    from .report import write_report

    path = args.journal or settings.journal_path
    if not Path(path).is_file():
        raise UsageError(f"no existe el journal {path}")
    with Journal(path, read_only=True) as journal:  # never writes: safe while the bot runs
        try:
            report = build_forward_report(journal, timeframe=args.timeframe, symbol=args.symbol)
        except ReportUsageError as exc:
            raise UsageError(str(exc)) from None
    out = args.out or f"reports/forward-{Path(path).stem}.html"
    write_report(out, report.html)
    print(render_text_summary(report.metrics))
    for warning in report.warnings:
        print(f"Aviso: {warning}")
    print(f"\nInforme HTML: {Path(out).resolve()}")
    return EXIT_OK


def _evaluation_datasets(args: argparse.Namespace, settings: Settings) -> tuple[list[tuple[str, list[Candle]]], bool]:
    """((symbol, candles) per data set, is real historical data)."""
    if args.synthetic:
        from .market.synthetic import SyntheticMarket

        market = SyntheticMarket(seed=args.seed, timeframe=settings.timeframe, initial_history=0)
        return [(settings.symbol, market.generate(args.candles or 6000))], False
    if not args.csv:
        raise UsageError("pasá al menos un --csv [PAR=]RUTA (o --synthetic para una demo offline)")
    from .market.csv_source import CsvMarket
    from .models import MarketDataError

    datasets = []
    for item in args.csv:
        symbol, sep, path = item.partition("=")
        if not sep:
            symbol, path = settings.symbol, item
        if "/" not in symbol:
            raise UsageError(f"--csv {item!r}: el par debe ser BASE/QUOTE, por ejemplo BTC/USDT=datos.csv")
        if not Path(path).is_file():
            raise UsageError(f"no existe el archivo {path}")
        try:
            datasets.append((symbol, CsvMarket(path, settings.timeframe).candles))
        except MarketDataError as exc:  # e.g. the file was downloaded with another timeframe
            raise UsageError(f"{exc} (pasá el --timeframe con el que lo descargaste)") from None
    symbols = [symbol for symbol, _ in datasets]
    if len(set(symbols)) != len(symbols):
        raise UsageError("hay pares repetidos: usá PAR=RUTA para distinguir cada --csv")
    return datasets, True


def _save_json(path: str | None, result: Any) -> None:
    import json

    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
        print(f"\nResultado en JSON: {Path(path).resolve()}")


def cmd_evaluate(args: argparse.Namespace, settings: Settings) -> int:
    from .evaluate import evaluate, evaluate_trend, render_evaluation, render_trend_evaluation

    datasets, historical = _evaluation_datasets(args, settings)
    if settings.engine == "trend":
        if not historical:
            raise UsageError("la evaluación de trend usa datos reales: pasá --csv con velas de 1d (`jev download`)")
        try:
            result = evaluate_trend(datasets, settings, since_ms=args.since)
        except ValueError as exc:
            raise UsageError(str(exc)) from None
        print(render_trend_evaluation(result))
        _save_json(args.json, result)
        return EXIT_OK
    if args.since is not None:
        raise UsageError("--since solo se usa con --engine trend")
    total = sum(len(candles) for _, candles in datasets)
    print(f"Evaluación walk-forward · motor rules · {settings.timeframe} · {len(datasets)} par(es) · "
          f"{total} velas · {args.folds} tramos por par · comisión {_fmt(settings.fee_pct, 3)} % + slippage "
          f"{_fmt(settings.slippage_pct, 3)} % por lado\n")
    try:
        result = evaluate(datasets, settings, folds=args.folds, warmup=args.warmup, historical_data=historical)
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    print(render_evaluation(result))
    if not historical:
        print("\nAviso: datos sintéticos, sin ventaja explotable por construcción. Sirven para probar el "
              "comando, no la estrategia.")
    _save_json(args.json, result)
    return EXIT_OK


def cmd_skill(args: argparse.Namespace, settings: Settings) -> int:
    from .journal import Journal
    from .market.timeframes import timeframe_to_ms
    from .skill import HORIZON_CANDLES, evaluate_skill, read_forecasts, render_skill, score

    rows: list[Any] = []
    timeframes = set()
    for path in args.journal or [settings.journal_path]:
        if not Path(path).is_file():
            raise UsageError(f"no existe el journal {path}")
        with Journal(path, read_only=True) as journal:
            symbol = (journal.symbols() or [settings.symbol])[0]
            forecasts = read_forecasts(journal, symbol)
            timeframe = args.timeframe or _journal_timeframe(journal) or settings.timeframe
        timeframes.add(timeframe)
        if not forecasts:
            continue
        tf_ms = timeframe_to_ms(timeframe)
        candles = _public_market(settings).download_history(
            symbol, timeframe, forecasts[0].ts, forecasts[-1].ts + (HORIZON_CANDLES + 1) * tf_ms)
        rows += score(forecasts, candles, tf_ms)
    if len(timeframes) > 1:
        raise UsageError(f"los journals tienen distintos timeframes ({', '.join(sorted(timeframes))}): medilos por separado")
    rows.sort(key=lambda r: r.forecast.ts)
    timeframe = timeframes.pop()
    print(f"¿Jev acierta? · velas de {timeframe} · ventana de {HORIZON_CANDLES} velas · pronósticos hechos en vivo")
    print(render_skill(evaluate_skill(rows, timeframe_to_ms(timeframe))))
    return EXIT_OK


def _journal_timeframe(journal: Any) -> str | None:
    from .forward_report import journal_timeframes

    found = journal_timeframes(journal)
    return found[0] if len(found) == 1 else None


def cmd_health(args: argparse.Namespace, settings: Settings) -> int:
    from .health import check_sessions, notify, render_health

    paths = args.journal or sorted(str(p) for p in Path(".").glob("jev_trend_*.sqlite3"))
    missing = [p for p in paths if not Path(p).is_file()]
    if missing or not paths:
        message = f"no existe el journal {', '.join(missing)}" if missing else "no hay sesiones de `jev trend` acá"
        print(f"PROBLEMA {message}")
        if args.notify:
            notify(message)
        return EXIT_RUNTIME
    sessions = check_sessions(paths, wait_s=60.0 * (args.wait or 0))
    print(render_health(sessions))
    problems = [f"{s.mode} {s.symbol}: {p}" for s in sessions for p in s.problems]
    if problems and args.notify:
        notify("; ".join(problems)[:200])
    return EXIT_RUNTIME if problems else EXIT_OK


def cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    from .doctor import FAIL, run_checks

    marks = {"ok": "✓", "warn": "!", "fail": "✗", "skip": "-"}
    print(f"Jev Trader · chequeo previo (solo lectura) · motor {settings.engine} · "
          f"{settings.exchange} {settings.symbol} {settings.timeframe}")
    checks = run_checks(settings, os.environ, online=not args.offline)
    for c in checks:
        print(f"  {marks[c.status]} {c.name:<20} {c.detail}")
    failed = [c for c in checks if c.status == FAIL]
    print("Listo para paper trading." if not failed else f"{len(failed)} problema(s) para resolver.")
    return EXIT_RUNTIME if failed else EXIT_OK


# ---------------------------------------------------------------------------- parser


def _common(parser: argparse.ArgumentParser, *, market: bool = True, engine: bool = True) -> None:
    parser.add_argument("-v", "--verbose", action="count", default=argparse.SUPPRESS,
                        help="más logs (-v INFO, -vv DEBUG)")
    parser.add_argument("--env-file", default=argparse.SUPPRESS, help="archivo .env (por defecto ./.env)")
    if market:
        parser.add_argument("--symbol", help="par BASE/QUOTE (por defecto JEV_SYMBOL)")
        parser.add_argument("--timeframe", help="p. ej. 1m, 5m, 1h (por defecto JEV_TIMEFRAME)")
    if engine:
        parser.add_argument("--engine", choices=("hybrid", "jev", "rules", "claude", "trend"),
                            help="motor (por defecto JEV_ENGINE: hybrid = reglas + confirmación de Jev; "
                                 "trend solo usa velas de 1d)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jev",
        description="Jev Trader: trading de cripto spot con Jev (TypeSafe AI) como cerebro de decisiones "
                    "rápidas, reglas deterministas y un gestor de riesgo con la última palabra. Claude es un "
                    "motor opcional. Paper trading por defecto.",
    )
    parser.add_argument("-v", "--verbose", action="count", default=0, help="más logs (-v INFO, -vv DEBUG)")
    parser.add_argument("--env-file", default=".env", help="archivo .env (por defecto ./.env)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMANDO")

    p = sub.add_parser("backtest", help="backtest sin look-ahead con informe HTML")
    _common(p)
    p.add_argument("--source", choices=("synthetic", "csv", "exchange"), default="synthetic")
    p.add_argument("--csv", help="archivo CSV de velas (con --source csv)")
    p.add_argument("--candles", type=_positive_int, help=f"número de velas (por defecto {DEFAULT_CANDLES}; CSV: todas)")
    p.add_argument("--seed", type=int, default=42, help="semilla del mercado sintético")
    p.add_argument("--warmup", type=_positive_int, default=DEFAULT_WARMUP, help="velas de historia antes de decidir")
    p.add_argument("--max-ai-calls", "--max-llm-calls", dest="max_llm_calls", type=_non_negative_int,
                   help=f"tope de llamadas al modelo (Jev/Claude); luego sigue con reglas "
                        f"(por defecto {DEFAULT_MAX_LLM_CALLS})")
    p.add_argument("--report", default=DEFAULT_REPORT, help=f"ruta del informe HTML (por defecto {DEFAULT_REPORT})")
    p.add_argument("--journal", help="registrar el backtest en este journal SQLite (opcional)")
    p.add_argument("--yes", action="store_true", help="aceptar un coste de IA estimado > US$1")
    p.set_defaults(handler=cmd_backtest, journal_overrides_settings=False)

    p = sub.add_parser("decide", help="una decisión rápida de demostración (no envía órdenes)")
    _common(p)
    p.add_argument("--synthetic", action="store_true", help="usar datos sintéticos (offline)")
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(handler=cmd_decide)

    p = sub.add_parser("paper", help="paper trading en tiempo real (dinero simulado)")
    _common(p)
    p.add_argument("--synthetic", action="store_true", help="mercado sintético offline")
    p.add_argument("--fast", action="store_true", help="con --synthetic: sin esperas entre velas")
    p.add_argument("--max-iterations", type=_positive_int, help="detenerse tras N velas")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--journal", help="ruta del journal SQLite (por defecto JEV_JOURNAL_PATH)")
    p.add_argument("--fresh", action="store_true", help="no reanudar el estado guardado")
    p.set_defaults(handler=cmd_paper)

    p = sub.add_parser("trend", help="estrategia de tendencia diaria sobre varios pares (paper, o testnet con --testnet)")
    _common(p, market=False, engine=False)
    p.add_argument("--symbols", help="pares separados por coma (por defecto JEV_SYMBOLS: BTC/USDT,ETH/USDT)")
    p.add_argument("--testnet", action="store_true", help="enviar órdenes de prueba a la testnet del exchange")
    p.add_argument("--capital", type=_positive_amount, help="monto simulado a repartir entre los pares (por defecto "
                                                            "JEV_PAPER_START_CASH; con --testnet, JEV_LIVE_MAX_CAPITAL)")
    p.add_argument("--max-iterations", type=_positive_int, help="detenerse tras N velas diarias")
    p.add_argument("--journal", help="base de los journals, uno por par (por defecto jev_trend.sqlite3)")
    p.set_defaults(handler=cmd_trend, engine="trend", journal_overrides_settings=False)

    p = sub.add_parser("health", help="¿las sesiones de `jev trend` están al día? Resumen y resultado (sale con 1 si no)")
    _common(p, market=False, engine=False)
    p.add_argument("--journal", action="append", help="journal a revisar; repetible (por defecto ./jev_trend_*.sqlite3)")
    p.add_argument("--notify", action="store_true", help="notificación de macOS si hay un problema")
    p.add_argument("--wait", type=_positive_int, metavar="MIN",
                   help="si una sesión está atrasada, darle hasta MIN minutos para ponerse al día antes de avisar")
    p.set_defaults(handler=cmd_health, journal_overrides_settings=False)

    p = sub.add_parser("skill", help="¿los pronósticos de Jev aciertan? Compara los del journal con lo que pasó después")
    _common(p, market=False, engine=False)
    p.add_argument("--journal", action="append", help="journal a medir; repetible (por defecto JEV_JOURNAL_PATH)")
    p.add_argument("--timeframe", help="timeframe de las decisiones (por defecto: el del journal)")
    p.set_defaults(handler=cmd_skill, journal_overrides_settings=False)

    p = sub.add_parser("live", help="órdenes reales vía ccxt (testnet por defecto)")
    _common(p, market=False)
    p.add_argument("--max-iterations", type=_positive_int, help="detenerse tras N velas")
    p.add_argument("--journal", help="ruta del journal SQLite (por defecto JEV_JOURNAL_PATH)")
    p.add_argument("--yes", action="store_true", help="mainnet: omitir la confirmación interactiva "
                   "(solo si JEV_LIVE_CONFIRM también está configurado)")
    p.set_defaults(handler=cmd_live)

    p = sub.add_parser("download", help="descargar velas históricas a CSV")
    _common(p, engine=False)
    p.add_argument("--since", type=_parse_day, required=True, help="inicio, YYYY-MM-DD (UTC)")
    p.add_argument("--until", type=_parse_day, help="fin (exclusivo), YYYY-MM-DD; por defecto ahora")
    p.add_argument("--out", required=True, help="archivo CSV de salida")
    p.set_defaults(handler=cmd_download)

    p = sub.add_parser("status", help="resumen del journal y últimas decisiones")
    _common(p, market=False, engine=False)
    p.add_argument("--journal", help="ruta del journal SQLite (por defecto JEV_JOURNAL_PATH)")
    p.add_argument("--limit", type=_positive_int, default=10, help="decisiones/eventos a mostrar")
    p.add_argument("--reset-halt", action="store_true",
                   help="quitar un kill switch activo del estado guardado (detené el bot antes)")
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("evaluate", help="¿la estrategia tiene ventaja después de costos? Prueba sobre velas históricas")
    _common(p, engine=False)
    p.add_argument("--engine", choices=("rules", "trend"), default="rules",
                   help="rules: operación media por tramos; trend: curva diaria contra comprar y mantener")
    p.add_argument("--since", type=_parse_day, help="con --engine trend: evaluar desde YYYY-MM-DD (lo anterior es historia)")
    p.add_argument("--csv", action="append", metavar="[PAR=]RUTA",
                   help="CSV de velas (de `jev download`); repetible, p. ej. --csv BTC/USDT=btc.csv --csv ETH/USDT=eth.csv")
    p.add_argument("--synthetic", action="store_true", help="demo offline con datos sintéticos")
    p.add_argument("--candles", type=_positive_int, help="con --synthetic: número de velas (por defecto 6000)")
    p.add_argument("--seed", type=int, default=42, help="con --synthetic: semilla")
    p.add_argument("--folds", type=_positive_int, default=6, help="tramos consecutivos por par (por defecto 6)")
    p.add_argument("--warmup", type=_positive_int, default=DEFAULT_WARMUP, help="velas de historia antes de decidir")
    p.add_argument("--json", help="guardar también el resultado en este archivo JSON")
    p.set_defaults(handler=cmd_evaluate)

    p = sub.add_parser("report", help="informe HTML del forward test (paper/testnet) desde un journal, solo lectura")
    _common(p, market=False, engine=False)
    p.add_argument("--symbol", help="par del informe (por defecto: el del journal)")
    p.add_argument("--timeframe", help="timeframe del informe (por defecto: el del journal)")
    p.add_argument("--journal", help="journal SQLite (por defecto JEV_JOURNAL_PATH)")
    p.add_argument("--out", help="ruta del HTML (por defecto reports/forward-<journal>.html)")
    p.set_defaults(handler=cmd_report)

    p = sub.add_parser("doctor", help="chequeo previo: claves, conexión a Jev y datos del exchange (solo lectura)")
    _common(p)
    p.add_argument("--offline", action="store_true", help="no probar la red (Jev ni exchange)")
    p.set_defaults(handler=cmd_doctor)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help or a usage error
        return exc.code if isinstance(exc.code, int) else EXIT_CONFIG
    _configure_logging(args.verbose)
    try:
        _export_api_keys(args.env_file)
        settings = _load_settings(args)
        _protect_secrets(settings)
        return args.handler(args, settings)
    except (ConfigError, UsageError) as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
        return EXIT_RUNTIME
    except (JevError, OSError, ValueError) as exc:
        logger.debug("command failed", exc_info=True)
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_RUNTIME
    except Exception as exc:  # last resort: no raw traceback for the user (use -vv to see it)
        logger.debug("unexpected error", exc_info=True)
        print(f"Error inesperado ({type(exc).__name__}): {exc}", file=sys.stderr)
        return EXIT_RUNTIME


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
