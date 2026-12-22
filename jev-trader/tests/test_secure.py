"""Security boundaries of the 1Password launcher, using synthetic credentials only."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jev import secure
from jev.config import LIVE_CONFIRM_PHRASE


def refs(path: Path, live: bool = False) -> Path:
    names = ["TYPESAFE_API_KEY"] + (["JEV_API_KEY", "JEV_API_SECRET"] if live else [])
    path.write_text("\n".join(f'{name}="op://Codex/Jev Trader/{name}"' for name in names))
    return path


def captured_identity(monkeypatch, *, kind="SERVICE_ACCOUNT", name="Codex lectura", vaults=None):
    calls = []

    def captured(args, env):
        calls.append((args, dict(env)))
        if args[0] == "/usr/bin/security":
            return "synthetic-service-token\n"
        if "user" in args:
            return json.dumps({"type": kind, "name": name})
        return json.dumps(vaults if vaults is not None else [{"name": "Codex"}])

    monkeypatch.setattr(secure, "_captured", captured)
    return calls


@pytest.mark.parametrize("value", ["synthetic-plaintext-secret", "op://Private/Item/key", "op://Codex/Item",
                                 "op://Codex//key", "op://Codex/<item>/key"])
def test_invalid_references_never_echo_their_value(tmp_path, value):
    p = tmp_path / "refs.env"
    p.write_text(f"TYPESAFE_API_KEY={value}\n")
    with pytest.raises(secure.SetupError) as exc:
        secure.validate_references(p, "paper")
    assert value not in str(exc.value)


def test_paper_profile_cannot_fetch_binance_credentials(tmp_path):
    p = refs(tmp_path / "refs.env", live=True)
    with pytest.raises(secure.SetupError, match="no necesita"):
        secure.validate_references(p, "paper")
    secure.validate_references(p, "live")


@pytest.mark.parametrize("setting", ["JEV_MODE", "JEV_USE_TESTNET", "JEV_LIVE_CONFIRM", "OP_SERVICE_ACCOUNT_TOKEN"])
def test_env_file_cannot_override_network_or_service_auth(tmp_path, setting):
    p = refs(tmp_path / "refs.env")
    p.write_text(p.read_text() + f"\n{setting}=synthetic-value\n")
    with pytest.raises(secure.SetupError, match="controla el lanzador"):
        secure.validate_references(p, "paper")


def test_ref_file_cannot_fetch_a_secret_as_an_ordinary_setting(tmp_path):
    p = refs(tmp_path / "refs.env")
    p.write_text(p.read_text() + "\nJEV_SYMBOL=op://Codex/Other/item\n")
    with pytest.raises(secure.SetupError, match="Sólo las claves"):
        secure.validate_references(p, "paper")


def test_launcher_refuses_an_exchange_other_than_binance(tmp_path):
    p = refs(tmp_path / "refs.env", live=True)
    p.write_text(p.read_text() + "\nJEV_EXCHANGE=another-exchange\n")
    with pytest.raises(secure.SetupError, match="Binance testnet"):
        secure.validate_references(p, "live")


@pytest.mark.parametrize("identity", [
    {"kind": "USER"}, {"name": "Other account"}, {"vaults": [{"name": "Codex"}, {"name": "Private"}]},
])
def test_identity_or_vault_mismatch_stops_before_loading_api_keys(monkeypatch, identity):
    calls = captured_identity(monkeypatch, **identity)
    with pytest.raises(secure.SetupError, match="únicamente"):
        secure.service_environment("/fake/op", "live")
    assert all("run" not in args for args, env in calls)


def test_service_token_only_goes_to_op_and_ambient_access_is_discarded(monkeypatch):
    calls = captured_identity(monkeypatch)
    monkeypatch.setenv("OP_CONNECT_TOKEN", "synthetic-other-token")
    monkeypatch.setenv("OP_SESSION_other", "synthetic-session")
    monkeypatch.setenv("JEV_USE_TESTNET", "false")
    monkeypatch.setenv("JEV_API_KEY", "synthetic-api-key")
    env = secure.service_environment("/fake/op", "live")
    assert "OP_SERVICE_ACCOUNT_TOKEN" not in calls[0][1]  # Keychain itself gets no token
    assert env["OP_SERVICE_ACCOUNT_TOKEN"] == "synthetic-service-token"
    assert env["JEV_MODE"] == "live" and env["JEV_USE_TESTNET"] == "true" and env["JEV_LIVE_CONFIRM"] == ""
    assert not any(k in env for k in ("OP_CONNECT_TOKEN", "OP_SESSION_other", "JEV_API_KEY"))
    assert all("synthetic-service-token" not in arg for args, captured_env in calls for arg in args)


def test_keychain_error_is_not_forwarded(monkeypatch):
    monkeypatch.setattr(secure.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=1, stdout="synthetic-secret", stderr="synthetic-secret in provider error"))
    with pytest.raises(secure.SetupError) as exc:
        secure._captured(["/usr/bin/security"], {})
    assert "synthetic-secret" not in str(exc.value)


def test_live_launch_strips_vault_token_and_is_bounded_with_separate_journal(tmp_path):
    p = refs(tmp_path / "testnet.env", live=True)
    args = secure.run_command("/fake/op", p, "live", iterations=None, timeframe=None)
    assert args[:4] == ["/fake/op", "run", f"--env-file={p}", "--"]
    assert args[4:7] == ["/usr/bin/env", "-u", "OP_SERVICE_ACCOUNT_TOKEN"]
    assert args[args.index("--max-iterations") + 1] == "1"
    assert Path(args[args.index("--journal") + 1]).name == "jev_testnet.sqlite3"
    assert args[args.index("--env-file") + 1] == str(p)  # never falls back to the old .env


def test_missing_keychain_access_does_not_start_the_bot(tmp_path, monkeypatch, capsys):
    p = refs(tmp_path / "refs.env")
    monkeypatch.setattr(secure, "reference_file", lambda command: p)
    monkeypatch.setattr(secure.shutil, "which", lambda command: "/fake/op")
    monkeypatch.setattr(secure.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(secure, "supervise", lambda *a, **kw: pytest.fail("Bot must not start"))
    assert secure.main(["doctor"]) == 1
    assert "Falta acceso autorizado" in capsys.readouterr().err


def test_successful_launch_clears_token_after_op_exits(tmp_path, monkeypatch):
    p = refs(tmp_path / "refs.env")
    captured_identity(monkeypatch)
    monkeypatch.setattr(secure, "reference_file", lambda command: p)
    monkeypatch.setattr(secure.shutil, "which", lambda command: "/fake/op")
    seen = []

    def call(args, env):
        seen.append(env)
        assert env["JEV_MODE"] == "paper" and env["JEV_USE_TESTNET"] == "true"
        assert env["OP_SERVICE_ACCOUNT_TOKEN"] == "synthetic-service-token"
        return 0

    monkeypatch.setattr(secure, "supervise", call)
    assert secure.main(["paper", "--max-iterations", "2"]) == 0
    assert "OP_SERVICE_ACCOUNT_TOKEN" not in seen[0]


# ---------------------------------------------------------------------------- trend sessions


@pytest.mark.parametrize("command, mode", [("trend", "paper"), ("trend-testnet", "live")])
def test_trend_sessions_can_only_reach_paper_or_testnet(monkeypatch, command, mode):
    captured_identity(monkeypatch)
    monkeypatch.setenv("JEV_USE_TESTNET", "false")
    monkeypatch.setenv("JEV_LIVE_CONFIRM", LIVE_CONFIRM_PHRASE)
    env = secure.service_environment("/fake/op", command)
    assert (env["JEV_MODE"], env["JEV_ENGINE"]) == (mode, "trend")
    assert env["JEV_USE_TESTNET"] == "true" and env["JEV_LIVE_CONFIRM"] == ""


def test_trend_launch_arguments(tmp_path):
    path = tmp_path / "refs.env"
    paper = secure.run_command("/fake/op", path, "trend", iterations=None, timeframe=None)
    assert paper[-3:] == ["trend", "--env-file", str(path)] and "--testnet" not in paper
    testnet = secure.run_command("/fake/op", path, "trend-testnet", iterations=2, timeframe=None, capital=1000.0)
    assert testnet[-7:] == ["--env-file", str(path), "--testnet", "--capital", "1000", "--max-iterations", "2"]
    assert testnet[testnet.index("jev") + 1] == "trend"
    for args in (paper, testnet):  # the trading process never receives the 1Password token
        assert args[args.index("--") + 1:][:3] == ["/usr/bin/env", "-u", "OP_SERVICE_ACCOUNT_TOKEN"]


def test_only_the_testnet_session_may_load_exchange_keys(tmp_path):
    keys = refs(tmp_path / "refs.env", live=True)
    with pytest.raises(secure.SetupError, match="no necesita"):
        secure.validate_references(keys, "trend")
    secure.validate_references(keys, "trend-testnet")
    assert secure.reference_file("trend") == secure.reference_file("paper")
    assert secure.reference_file("trend-testnet") == secure.reference_file("live")


@pytest.mark.parametrize("argv", [["trend", "--timeframe", "1h"], ["paper", "--capital", "100"],
                                  ["trend", "--capital", "-1"], ["trend-testnet", "--capital", "nan"]])
def test_trend_flags_are_checked_before_anything_starts(monkeypatch, argv):
    monkeypatch.setattr(secure.shutil, "which", lambda command: pytest.fail("must not start"))
    with pytest.raises(SystemExit):
        secure.main(argv)


# ---------------------------------------------------------------------------- stopping


BOT = """
import signal, sys, time
def stop(*_):
    time.sleep(0.3)  # saving the state takes a moment
    print("state saved", flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
print("running", flush=True)
time.sleep(30)
"""


def test_stopping_the_launcher_stops_the_bot_first(tmp_path):
    """regression: launchd signalled only the launcher and the bot kept trading next to its replacement."""
    launcher = subprocess.Popen(
        [sys.executable, "-c", "import os, sys; from jev import secure; "
                               "sys.exit(secure.supervise([sys.executable, '-c', sys.argv[1]], dict(os.environ)))", BOT],
        stdout=subprocess.PIPE, text=True, cwd=secure.ROOT)
    try:
        assert launcher.stdout.readline() == "running\n"
        launcher.send_signal(signal.SIGTERM)  # only to the launcher, not to its group
        assert launcher.wait(timeout=10) == 0
        assert launcher.stdout.read() == "state saved\n"  # already written: the launcher waited for it
    finally:
        launcher.kill()


def test_launcher_returns_the_exit_code_of_the_bot():
    assert secure.supervise([sys.executable, "-c", "raise SystemExit(3)"], dict(os.environ)) == 3
