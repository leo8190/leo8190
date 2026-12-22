from __future__ import annotations

import builtins
import os

import pytest

from jev import cli
from jev.cli import main
from jev.journal import Journal


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Run every CLI test in an empty directory with no JEV_* / Anthropic credentials."""
    monkeypatch.chdir(tmp_path)
    keys = {k for k in os.environ if k.startswith("JEV_")} | {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
    for key in keys:
        # setenv first so the undo is recorded even when the variable did not exist
        # (the CLI may export ANTHROPIC_API_KEY from a .env file into os.environ).
        monkeypatch.setenv(key, "placeholder")
        monkeypatch.delenv(key)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")  # never reach a real API
    return tmp_path


def test_backtest_synthetic_writes_html_report(tmp_path, capsys):
    report = tmp_path / "out" / "bt.html"
    code = main(["backtest", "--source", "synthetic", "--engine", "rules", "--candles", "300", "--report", str(report)])
    out = capsys.readouterr().out
    assert code == 0
    assert report.is_file() and "<html" in report.read_text(encoding="utf-8").lower()
    assert "Resumen de rendimiento" in out and str(report) in out
    assert "Datos sintéticos" in out


def test_backtest_default_report_path_is_under_reports(tmp_path):
    assert main(["backtest", "--engine", "rules", "--candles", "200"]) == 0
    assert (tmp_path / "reports" / "backtest.html").is_file()


def test_backtest_llm_cost_guard_requires_yes(tmp_path, capsys):
    report = tmp_path / "c.html"
    code = main(["backtest", "--engine", "claude", "--candles", "3000", "--max-llm-calls", "1000",
                 "--report", str(report)])
    captured = capsys.readouterr()
    assert code == 2 and not report.exists()
    assert "Coste IA estimado" in captured.out and "--yes" in captured.err


def test_backtest_hybrid_without_key_degrades_to_hold(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    report = tmp_path / "h.html"
    code = main(["backtest", "--engine", "hybrid", "--candles", "150", "--max-ai-calls", "3", "--report", str(report)])
    captured = capsys.readouterr()
    assert code == 0 and report.is_file()
    assert "TYPESAFE_API_KEY" in captured.err and "Traceback" not in captured.err
    assert "Jev" in captured.out  # the cost estimate names the model
    # no key means no request is ever sent, so nothing counts toward the call cap
    assert "Límite de 3 llamadas" not in captured.out


def test_backtest_hybrid_with_claude_confirmer_warns_about_anthropic_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("JEV_HYBRID_CONFIRMER", "claude")
    code = main(["backtest", "--engine", "hybrid", "--candles", "150", "--max-llm-calls", "2",
                 "--report", str(tmp_path / "c.html")])
    captured = capsys.readouterr()
    assert code == 0
    assert "ANTHROPIC_API_KEY" in captured.err and "Traceback" not in captured.err


def test_backtest_csv_needs_a_path(capsys):
    assert main(["backtest", "--source", "csv"]) == 2
    assert "--csv" in capsys.readouterr().err


def test_backtest_from_csv(tmp_path, capsys):
    from jev.market.csv_source import save_candles
    from jev.market.synthetic import SyntheticMarket

    path = tmp_path / "data.csv"
    save_candles(path, SyntheticMarket(seed=1, initial_history=0).generate(150))
    code = main(["backtest", "--source", "csv", "--csv", str(path), "--engine", "rules", "--report",
                 str(tmp_path / "r.html")])
    assert code == 0 and "CSV" in capsys.readouterr().out


def test_decide_synthetic_rules(capsys):
    assert main(["decide", "--synthetic", "--engine", "rules"]) == 0
    out = capsys.readouterr().out
    assert "NO se envían órdenes" in out
    assert "Decisión" in out and "fuente rules" in out and "Latencia" in out and "Coste" in out


def test_decide_synthetic_claude_without_key_is_a_clean_fallback(capsys):
    assert main(["decide", "--synthetic", "--engine", "claude"]) == 0
    captured = capsys.readouterr()
    assert "HOLD" in captured.out and "fuente fallback" in captured.out
    assert "Traceback" not in captured.err and "ANTHROPIC_API_KEY" in captured.err


def test_paper_synthetic_fast_runs_and_status_reads_it(tmp_path, capsys):
    journal = tmp_path / "paper.sqlite3"
    code = main(["paper", "--synthetic", "--fast", "--max-iterations", "30", "--engine", "rules",
                 "--journal", str(journal)])
    out = capsys.readouterr().out
    assert code == 0 and "PAPER TRADING" in out and "Fin de la sesión: 30 pasos" in out
    with Journal(str(journal)) as j:
        assert j.summary()["decisions"] >= 25
        assert j.state_keys("engine:") == ["engine:paper:synthetic:BTC/USDT:5m"]

    assert main(["status", "--journal", str(journal), "--limit", "3"]) == 0
    status = capsys.readouterr().out
    assert "Decisiones" in status and "Últimas 3 decisiones" in status and "paper:synthetic" in status


def test_paper_fast_requires_synthetic(capsys):
    assert main(["paper", "--fast"]) == 2


def test_status_without_journal_does_not_create_one(tmp_path, capsys):
    assert main(["status"]) == 0
    assert "Todavía no hay journal" in capsys.readouterr().out
    assert not (tmp_path / "jev_journal.sqlite3").exists()


def test_status_on_an_empty_journal(tmp_path, capsys):
    path = tmp_path / "empty.sqlite3"
    Journal(str(path)).close()
    assert main(["status", "--journal", str(path)]) == 0
    assert "Decisiones   0" in capsys.readouterr().out


def test_status_reset_halt(tmp_path, capsys):
    from jev.portfolio import Portfolio

    path = str(tmp_path / "j.sqlite3")
    p = Portfolio("BTC/USDT", "USDT", "BTC")
    p.mark(1_767_225_600_000, 900.0)
    p.halt("max_drawdown")
    with Journal(path) as j:
        j.save_state("engine:live:x", {"portfolio": p.to_state(), "last_candle_ts": None})
    assert main(["status", "--journal", path, "--reset-halt"]) == 0
    assert "HALT max_drawdown" in capsys.readouterr().out
    with Journal(path) as j:
        assert j.load_state("engine:live:x")["portfolio"]["halted_reason"] is None
        assert any(e["kind"] == "halt_reset" for e in j.recent_events())


def test_live_is_refused_without_live_mode(capsys):
    assert main(["live"]) == 2
    assert "JEV_MODE=live" in capsys.readouterr().err


def test_live_mode_without_keys_is_a_config_error(monkeypatch, capsys):
    monkeypatch.setenv("JEV_MODE", "live")
    assert main(["live"]) == 2
    assert "JEV_API_KEY" in capsys.readouterr().err


def test_live_mainnet_requires_typing_the_symbol(monkeypatch, capsys):
    monkeypatch.setenv("JEV_MODE", "live")
    monkeypatch.setenv("JEV_USE_TESTNET", "false")
    monkeypatch.setenv("JEV_API_KEY", "key-123")
    monkeypatch.setenv("JEV_API_SECRET", "secret-456")
    monkeypatch.setenv("JEV_LIVE_CONFIRM", "YES_I_ACCEPT_REAL_MONEY_RISK")
    monkeypatch.setattr(builtins, "input", lambda prompt="": "ETH/USDT")
    created = []
    monkeypatch.setattr("jev.execution.ccxt_broker.CcxtBroker.__init__", lambda *a, **k: created.append(1))
    assert main(["live"]) == 2
    captured = capsys.readouterr()
    assert "MAINNET" in captured.out and "DINERO REAL" in captured.out
    assert created == []
    assert "key-123" not in captured.out + captured.err and "secret-456" not in captured.out + captured.err


def test_mainnet_confirmation_rules(monkeypatch):
    from argparse import Namespace

    from jev.config import Settings

    s = Settings(symbol="BTC/USDT", live_confirm="YES_I_ACCEPT_REAL_MONEY_RISK")
    assert cli._confirm_mainnet(Namespace(yes=True), s) is True
    monkeypatch.setattr(builtins, "input", lambda prompt="": "BTC/USDT")
    assert cli._confirm_mainnet(Namespace(yes=False), Settings(symbol="BTC/USDT")) is True

    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr(builtins, "input", eof)
    assert cli._confirm_mainnet(Namespace(yes=True), Settings(symbol="BTC/USDT")) is False


def test_download_rejects_bad_ranges_and_unknown_exchanges(tmp_path, monkeypatch, capsys):
    out = str(tmp_path / "x.csv")
    assert main(["download", "--since", "2024-02-01", "--until", "2024-01-01", "--out", out]) == 2
    monkeypatch.setenv("JEV_EXCHANGE", "no-such-exchange")
    assert main(["download", "--since", "2024-01-01", "--until", "2024-01-02", "--out", out]) == 1
    assert "no-such-exchange" in capsys.readouterr().err


def test_bad_arguments_and_bad_config_exit_2(monkeypatch, capsys):
    assert main(["download", "--since", "yesterday", "--out", "x.csv"]) == 2
    assert main(["nope"]) == 2
    monkeypatch.setenv("JEV_ENGINE", "magic")
    assert main(["decide", "--synthetic"]) == 2
    assert "JEV_ENGINE" in capsys.readouterr().err
    monkeypatch.delenv("JEV_ENGINE")
    monkeypatch.setenv("JEV_TIMEFRAME", "1M")
    assert main(["decide", "--synthetic", "--engine", "rules"]) == 2


def test_dotenv_with_inline_comments_and_anthropic_key(tmp_path, monkeypatch, capsys):
    (tmp_path / ".env").write_text(
        "ANTHROPIC_API_KEY=sk-ant-test-0000000000\nJEV_ENGINE=rules   # hybrid | claude | rules\n", encoding="utf-8"
    )
    assert main(["decide", "--synthetic"]) == 0
    captured = capsys.readouterr()
    assert "Motor        rules" in captured.out
    assert os.environ.get("ANTHROPIC_API_KEY") == "sk-ant-test-0000000000"
    assert "sk-ant-test" not in captured.out + captured.err


def test_help_exits_0(capsys):
    assert main(["--help"]) == 0
    assert "backtest" in capsys.readouterr().out


# ---------------------------------------------------------------------------- regressions (review)


def test_debug_logs_never_print_api_keys(capsys):
    # regression safety-5: `jev -vv live` printed the X-MBX-APIKEY header through ccxt's DEBUG log
    import logging

    from jev.config import Settings

    cli._configure_logging(2)
    try:
        cli._protect_secrets(Settings(api_key="MYAPIKEY_SHOULD_NOT_LEAK", api_secret="MYSECRET_SHOULD_NOT_LEAK"))
        logging.getLogger("ccxt.base.exchange").debug(
            "%s %s, Request: %s %s", "GET", "https://testnet.binance.vision/api/v3/account",
            {"X-MBX-APIKEY": "MYAPIKEY_SHOULD_NOT_LEAK"}, None,
        )
        try:
            raise RuntimeError("secret MYSECRET_SHOULD_NOT_LEAK in a traceback")
        except RuntimeError:
            logging.getLogger("ccxt").exception("boom")
    finally:
        cli._configure_logging(0)
    err = capsys.readouterr().err
    assert "X-MBX-APIKEY" in err and "***" in err
    assert "SHOULD_NOT_LEAK" not in err


def test_ctrl_c_stops_gracefully_then_forces_on_the_second_press():
    # regression runtime-1: Ctrl+C raised inside a live order and lost the fill
    class Engine:
        stopping = False

        def stop(self):
            self.stopping = True

    engine = Engine()
    handler = cli._graceful_sigint(engine)
    handler()
    assert engine.stopping
    with pytest.raises(KeyboardInterrupt):
        handler()


def _live_env(monkeypatch):
    monkeypatch.setenv("JEV_MODE", "live")
    monkeypatch.setenv("JEV_USE_TESTNET", "true")
    monkeypatch.setenv("JEV_API_KEY", "key-123456")
    monkeypatch.setenv("JEV_API_SECRET", "secret-456789")
    monkeypatch.setenv("JEV_ENGINE", "rules")


def test_live_refuses_to_start_when_another_timeframe_holds_a_position(tmp_path, monkeypatch, capsys):
    # regression safety-3: restarting with another JEV_TIMEFRAME silently dropped a real
    # position and its stop-loss (the state key includes the timeframe)
    from jev.portfolio import Portfolio

    _live_env(monkeypatch)
    monkeypatch.setenv("JEV_TIMEFRAME", "15m")
    path = str(tmp_path / "live.sqlite3")
    p = Portfolio("BTC/USDT", "USDT", "BTC")
    from jev.models import Fill, Side

    p.apply_fill(Fill(order_id="1", symbol="BTC/USDT", side=Side.BUY, quantity=0.0025, price=100_000.0, fee=0.25,
                      timestamp=1_767_225_600_000), stop_loss=98_000.0)
    with Journal(path) as j:
        j.save_state("engine:live:testnet:binance:BTC/USDT:5m", {"portfolio": p.to_state()})
    assert main(["live", "--journal", path, "--max-iterations", "1"]) == 2
    captured = capsys.readouterr()
    assert "live:testnet:binance:BTC/USDT:5m" in captured.err and "JEV_TIMEFRAME" in captured.err
    assert "USDT libre" in captured.out  # the banner says the whole free balance is used


def test_status_warns_that_totals_mix_sessions(tmp_path, capsys):
    # regression runtime-5: synthetic, paper and live totals were summed without saying so
    from jev.portfolio import Portfolio

    path = str(tmp_path / "mix.sqlite3")
    with Journal(path) as j:
        for key in ("engine:paper:synthetic:BTC/USDT:5m", "engine:live:mainnet:binance:BTC/USDT:5m"):
            j.save_state(key, {"portfolio": Portfolio("BTC/USDT", "USDT", "BTC").to_state()})
    assert main(["status", "--journal", path]) == 0
    assert "suman TODAS las sesiones" in capsys.readouterr().out


def test_decide_with_the_jev_engine_without_key_is_a_clean_fallback(monkeypatch, capsys):
    # regression runtime-9: the Jev engine was not selectable from the CLI
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert main(["decide", "--synthetic", "--engine", "jev"]) == 0
    captured = capsys.readouterr()
    assert "Motor        jev" in captured.out and "HOLD" in captured.out and "fuente fallback" in captured.out
    assert "TYPESAFE_API_KEY" in captured.err and "Traceback" not in captured.err


# ---------------------------------------------------------------------------- trend, health, skill


class DailyMarket:
    """A year and a half of daily candles in a steady uptrend; the clock is the last close."""

    DAY = 86_400_000

    def __init__(self, days: int = 500) -> None:
        import time

        from jev.models import Candle

        first = int(time.time() * 1000) // self.DAY * self.DAY - days * self.DAY
        closes = [100.0 * 1.01 ** i * (1.02 if i % 2 else 1.0) for i in range(days)]
        self.candles = [Candle(timestamp=first + i * self.DAY, open=c, high=c * 1.01, low=c * 0.99, close=c, volume=1.0)
                        for i, c in enumerate(closes)]

    def fetch_candles(self, symbol, timeframe, limit):
        assert timeframe == "1d"
        return self.candles[-limit:]

    def fetch_last_price(self, symbol):
        return self.candles[-1].close

    def download_history(self, symbol, timeframe, since, until):
        return [c for c in self.candles if since <= c.timestamp < until]


@pytest.fixture
def daily(monkeypatch):
    market = DailyMarket()
    monkeypatch.setattr(cli, "_public_market", lambda settings: market)
    monkeypatch.setenv("JEV_TREND_SHADOW", "none")
    return market


def test_trend_paper_trades_every_pair_with_its_share_and_resumes(tmp_path, capsys, daily):
    assert main(["trend", "--max-iterations", "1"]) == 0
    out = capsys.readouterr().out
    assert "TENDENCIA DIARIA" in out and "PAPER" in out and "500,00 USDT por par" in out
    for pair in ("btcusdt", "ethusdt"):
        with Journal(str(tmp_path / f"jev_trend_{pair}.sqlite3")) as j:
            fills = j.fills()
            assert len(fills) == 1 and fills[0]["quantity"] * fills[0]["price"] < 500.0
    assert main(["trend", "--max-iterations", "1"]) == 0  # same candle: nothing to do
    assert "no_new_candle" in capsys.readouterr().out
    assert main(["health"]) == 0
    assert "Todo en orden." in capsys.readouterr().out


def test_trend_capital_and_pairs_can_be_chosen(tmp_path, capsys, daily):
    assert main(["trend", "--symbols", "sol/usdt", "--capital", "200", "--max-iterations", "1"]) == 0
    assert "SOL/USDT · PAPER (dinero simulado) · 200,00 USDT por par" in capsys.readouterr().out
    assert [p.name for p in tmp_path.glob("*.sqlite3")] == ["jev_trend_solusdt.sqlite3"]
    for bad in ("0", "-5", "nan", "inf", "x"):
        assert main(["trend", "--capital", bad]) == 2


def test_trend_warns_about_a_position_in_a_pair_no_longer_traded(capsys, daily):
    assert main(["trend", "--max-iterations", "1"]) == 0
    capsys.readouterr()
    assert main(["trend", "--symbols", "BTC/USDT", "--max-iterations", "1"]) == 0
    err = capsys.readouterr().err
    assert "NO gestiona" in err and "ETH/USDT" in err


def test_trend_testnet_needs_keys_and_capital(monkeypatch, capsys, daily):
    assert main(["trend", "--testnet", "--capital", "1000"]) == 2
    assert "JEV_API_KEY" in capsys.readouterr().err
    monkeypatch.setenv("JEV_API_KEY", "test-key")
    monkeypatch.setenv("JEV_API_SECRET", "test-secret")
    assert main(["trend", "--testnet"]) == 2
    assert "--capital" in capsys.readouterr().err


@pytest.mark.parametrize("mainnet", [False, True])
def test_trend_has_no_path_to_mainnet(monkeypatch, tmp_path, capsys, daily, mainnet):
    """Even with every mainnet switch on, orders go to the testnet; signals come from the real market."""
    from jev.config import LIVE_CONFIRM_PHRASE
    from jev.execution import ccxt_broker
    from jev.execution.paper import PaperBroker

    built = []

    def broker(pair, **kwargs):
        built.append(kwargs)
        return PaperBroker(pair, 10_000.0, 0.1, 0.0)

    monkeypatch.setattr(ccxt_broker, "CcxtBroker", broker)
    monkeypatch.setenv("JEV_API_KEY", "test-key")
    monkeypatch.setenv("JEV_API_SECRET", "test-secret")
    if mainnet:
        monkeypatch.setenv("JEV_MODE", "live")
        monkeypatch.setenv("JEV_USE_TESTNET", "false")
        monkeypatch.setenv("JEV_LIVE_CONFIRM", LIVE_CONFIRM_PHRASE)
    assert main(["trend", "--testnet", "--capital", "1000", "--max-iterations", "1"]) == 0
    assert "TESTNET" in capsys.readouterr().out
    assert len(built) == 2 and all(k["use_testnet"] is True and not k.get("allow_mainnet") for k in built)
    with Journal(str(tmp_path / "jev_trend_testnet_btcusdt.sqlite3")) as j:
        assert j.state_keys("engine:") == ["engine:live:testnet:binance:BTC/USDT:1d"]
        fill = j.fills()[0]
        assert fill["quantity"] * fill["price"] < 500.0  # its share, not the 10,000 in the account


def test_live_refuses_the_trend_engine(monkeypatch, capsys):
    monkeypatch.setenv("JEV_MODE", "live")
    monkeypatch.setenv("JEV_API_KEY", "test-key")
    monkeypatch.setenv("JEV_API_SECRET", "test-secret")
    assert main(["live", "--engine", "trend"]) == 2
    assert "jev trend --testnet" in capsys.readouterr().err


def test_health_fails_and_notifies_when_a_session_stopped(monkeypatch, capsys, daily):
    from jev import health

    sent = []
    monkeypatch.setattr(health, "notify", lambda message: sent.append(message) or True)
    assert main(["health", "--notify"]) == 1 and len(sent) == 1  # nothing is running here
    assert main(["trend", "--max-iterations", "1"]) == 0
    assert main(["health", "--notify"]) == 0 and len(sent) == 1
    real = health.time.time()
    monkeypatch.setattr(health.time, "time", lambda: real + 5 * 86_400)
    assert main(["health"]) == 1 and len(sent) == 1  # only --notify notifies
    assert main(["health", "--notify"]) == 1 and len(sent) == 2
    assert "atrasado" in sent[1] and "BTC/USDT" in sent[1]
    assert main(["health", "--journal", "missing.sqlite3"]) == 1


def test_skill_reads_a_journal_without_forecasts(capsys, daily):
    assert main(["trend", "--max-iterations", "1"]) == 0
    capsys.readouterr()
    assert main(["skill", "--journal", "jev_trend_btcusdt.sqlite3"]) == 0
    assert "FALTAN DATOS" in capsys.readouterr().out
    assert main(["skill", "--journal", "missing.sqlite3"]) == 2


def test_skill_refuses_to_mix_timeframes(tmp_path, capsys, daily):
    assert main(["trend", "--max-iterations", "1"]) == 0
    assert main(["paper", "--synthetic", "--fast", "--max-iterations", "2", "--engine", "rules", "--timeframe", "1h",
                 "--journal", "hourly.sqlite3"]) == 0
    capsys.readouterr()
    assert main(["skill", "--journal", "jev_trend_btcusdt.sqlite3", "--journal", "hourly.sqlite3"]) == 2
    assert "timeframes" in capsys.readouterr().err


def test_a_session_already_running_is_never_doubled(tmp_path, capsys, daily):
    from jev.lock import lock_journal

    running = lock_journal(str(tmp_path / "jev_trend_ethusdt.sqlite3"))
    assert main(["trend", "--max-iterations", "1"]) == 1
    assert "ya hay otro bot" in capsys.readouterr().err
    running.close()
    assert main(["trend", "--max-iterations", "1"]) == 0
    running = lock_journal(str(tmp_path / "paper.sqlite3"))
    argv = ["paper", "--synthetic", "--fast", "--max-iterations", "1", "--engine", "rules", "--journal", str(tmp_path / "paper.sqlite3")]
    assert main(argv) == 1
    running.close()
    assert main(argv) == 0
