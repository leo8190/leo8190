"""`jev.cloud`: the simulation that runs on a throwaway machine, offline with a fake archive."""

from __future__ import annotations

import hashlib
import http.client
import io
import math
import shutil
import urllib.request
import zipfile
from datetime import date, timedelta

import pytest

from jev import cloud
from jev.journal import Journal
from jev.lock import SessionBusyError
from jev.models import InsufficientFundsError, JevError, MarketDataError

DAY = 86_400_000
START = "2026-12-21"


class Archive:
    """Serves zipped daily klines like Binance's bucket, up to ``last`` (in microseconds)."""

    def __init__(self, last: str, missing: tuple[str, ...] = ()) -> None:
        self.last, self.missing, self.asked = date.fromisoformat(last), set(missing), []

    def __call__(self, url: str) -> bytes | None:
        if url.endswith(".CHECKSUM"):
            body = self._zip(url.removesuffix(".CHECKSUM"))
            return None if body is None else f"{hashlib.sha256(body).hexdigest()}  x.zip".encode()
        self.asked.append(url)
        return self._zip(url)

    def _zip(self, url: str) -> bytes | None:
        stamp = url.rsplit("-1d-", 1)[1].removesuffix(".zip")
        if "/monthly/" in url:
            first = date.fromisoformat(stamp + "-01")
            days = [first + timedelta(days=i) for i in range(31)]
            days = [d for d in days if d.month == first.month]
            if days[-1] > self.last:
                return None
        else:
            days = [date.fromisoformat(stamp)]
        if days[0] > self.last or stamp in self.missing:
            return None
        rows = []
        for day in days:
            n = day.toordinal()
            close = 100 + n % 97 + 30 * math.sin(n / 40)
            rows.append(f"{cloud._day_ms(day) * 1000},{close},{close + 1},{close - 1},{close},10,0")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            info = zipfile.ZipInfo("x.csv", date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(info, "\n".join(rows))
        return buffer.getvalue()


def _now(day: str) -> int:
    return cloud._day_ms(date.fromisoformat(day)) + 3 * 3_600_000


def _curve(state, pair="btcusdt"):
    with Journal(str(state / f"jev_trend_{pair}.sqlite3"), read_only=True) as journal:
        return journal.equity_curve()


def test_runs_every_pending_day_and_resumes(tmp_path):
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-23"), _now("2026-12-24"))
    assert ok, report
    assert len(_curve(tmp_path)) == 3
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-26"), _now("2026-12-27"))
    assert ok, report
    assert len(_curve(tmp_path)) == len(_curve(tmp_path, "ethusdt")) == 6


def test_a_late_run_decides_the_same_as_daily_runs(tmp_path):
    for day in range(22, 29):
        cloud.run(tmp_path / "daily", START, Archive(f"2026-12-{day - 1}"), _now(f"2026-12-{day}"))
    cloud.run(tmp_path / "once", START, Archive("2026-12-27"), _now("2026-12-28"))
    assert _curve(tmp_path / "daily") == _curve(tmp_path / "once")


def test_a_second_run_without_new_data_changes_nothing(tmp_path):
    archive = Archive("2026-12-23")
    cloud.run(tmp_path, START, archive, _now("2026-12-24"))
    before = _curve(tmp_path)
    archive.asked.clear()
    report, ok = cloud.run(tmp_path, START, archive, _now("2026-12-24"))
    assert ok and _curve(tmp_path) == before
    assert not archive.asked  # everything closed is already cached


def test_stale_archive_is_a_problem(tmp_path):
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-23"), _now("2026-12-27"))
    assert not ok and "datos atrasados" in report


def test_a_missing_day_stops_there_and_is_reported(tmp_path):
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-26", missing=("2026-12-23",)), _now("2026-12-27"))
    assert not ok and "datos atrasados" in report
    assert len(_curve(tmp_path)) == 2  # 21 and 22: nothing is decided past the hole


def test_bad_checksum_is_rejected(tmp_path):
    archive = Archive("2026-12-23")
    with pytest.raises(MarketDataError, match="checksum"):
        cloud.run(tmp_path, START, lambda url: b"0" * 64 if url.endswith("CHECKSUM") else archive(url),
                  _now("2026-12-24"))


def test_machine_keys_and_live_mode_are_ignored(monkeypatch):
    for name, value in {"JEV_MODE": "live", "JEV_API_KEY": "k", "JEV_PAPER_START_CASH": "5",
                        "TYPESAFE_API_KEY": "t"}.items():
        monkeypatch.setenv(name, value)
    settings = cloud._settings()
    assert settings.mode == "paper" and not settings.api_key and settings.paper_start_cash == 1000
    assert settings.trend_shadow == "none"


# -- trying to break it ------------------------------------------------------

BTC, ETH = "jev_trend_btcusdt.sqlite3", "jev_trend_ethusdt.sqlite3"
MICROS = cloud._day_ms(date(2026, 12, 24)) * 1000
DAY_MICROS = DAY * 1000


def _seed(state):
    cloud.run(state, START, Archive("2026-12-23"), _now("2026-12-24"))


def _next(state, get=None):
    return cloud.run(state, START, get or Archive("2026-12-24"), _now("2026-12-25"))


def _saved(state):
    return {p.name: p.read_bytes() for p in state.iterdir() if p.name != "estado.txt"}


def _zipped(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("x.csv", text)
    return buffer.getvalue()


def _serving(body: bytes):
    """The archive with ``body`` (and its right checksum) as the BTC file of 2026-12-24."""
    archive = Archive("2026-12-24")

    def get(url: str) -> bytes | None:
        if "BTCUSDT-1d-2026-12-24" not in url:
            return archive(url)
        return hashlib.sha256(body).hexdigest().encode() if url.endswith(".CHECKSUM") else body
    return get


@pytest.mark.parametrize("body", [
    b"<html>",
    _zipped(""),
    _zipped(f"{MICROS},nan,1,1,1,1"),
    _zipped(f"{MICROS},0,0,0,0,1"),
    _zipped(f"{MICROS},100,90,110,100,1"),
    _zipped(f"{MICROS},100,101"),
    _zipped(f"{MICROS},1870,1880,1860,1870,1"),  # ten times the previous close
    _zipped(f"{MICROS},1.87,1.88,1.86,1.87,1"),
    _zipped(f"{MICROS - 3 * DAY_MICROS},187,188,186,187,1"),  # another day
    _zipped(f"{MICROS},187,188,186,187,1\n{MICROS},180,181,179,180,1"),  # the same day twice
    _zipped(f"{MICROS},187,188,186,187,1\n{MICROS + DAY_MICROS},187,188,186,187,1"),  # a day still open
    _zipped(f"{MICROS + 3_600_000_000},187,188,186,187,1"),
], ids=["not-zip", "no-rows", "nan", "zero", "high-below-low", "short-row", "x10", "div100", "other-day",
        "repeated", "open-day", "wrong-hour"])
def test_bad_data_decides_nothing_and_the_next_run_recovers(tmp_path, body):
    _seed(tmp_path)
    before = _saved(tmp_path)
    with pytest.raises(MarketDataError):
        _next(tmp_path, _serving(body))
    assert _saved(tmp_path) == before
    status = (tmp_path / "estado.txt").read_text(encoding="utf-8")
    assert "Corrida del 25/12/2026 00:00 ART" in status and "PROBLEMA" in status and "Todo en orden" not in status
    report, ok = _next(tmp_path)
    assert ok and len(_curve(tmp_path)) == 4
    assert "Todo en orden" in (tmp_path / "estado.txt").read_text(encoding="utf-8")


def test_an_empty_checksum_is_rejected(tmp_path):
    archive = Archive("2026-12-23")
    with pytest.raises(MarketDataError, match="checksum"):
        cloud.run(tmp_path, START, lambda url: b"" if url.endswith("CHECKSUM") else archive(url), _now("2026-12-24"))


def test_an_unexpected_failure_is_reported_too(tmp_path):
    _seed(tmp_path)

    def broken(url):
        raise RuntimeError("algo raro")
    with pytest.raises(RuntimeError):
        _next(tmp_path, broken)
    assert "RuntimeError: algo raro" in (tmp_path / "estado.txt").read_text(encoding="utf-8")


def test_a_download_cut_short_is_retried(monkeypatch):
    class Response:
        calls = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read(self):
            Response.calls += 1
            if Response.calls == 1:
                raise http.client.IncompleteRead(b"half")
            return b"whole"
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: Response())
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    assert cloud.http_get("https://example.invalid/x") == b"whole"


def _cut(p):
    p.write_bytes(p.read_bytes()[:-30])


def _hole(p):
    lines = p.read_text().splitlines(True)
    p.write_text("".join(lines[:200] + lines[203:]))


@pytest.mark.parametrize("damage", [_cut, _hole, lambda p: p.write_bytes(b""), lambda p: p.write_bytes(b"\xff\x00" * 50),
                                    lambda p: p.unlink()], ids=["cut", "hole", "empty", "binary", "gone"])
def test_a_damaged_price_copy_is_downloaded_again(tmp_path, damage):
    _seed(tmp_path / "a")
    _seed(tmp_path / "b")
    damage(tmp_path / "a" / "candles_btcusdt.csv")
    assert _next(tmp_path / "a")[1] and _next(tmp_path / "b")[1]
    assert _curve(tmp_path / "a") == _curve(tmp_path / "b")


@pytest.mark.parametrize("damage", [
    lambda state: (state / BTC).write_bytes((state / BTC).read_bytes()[:9000]),
    lambda state: (state / BTC).write_bytes(b"hola" * 999),
    lambda state: shutil.copyfile(state / BTC, state / ETH),
], ids=["cut", "garbage", "other-pair"])
def test_a_damaged_or_foreign_journal_is_left_alone(tmp_path, damage):
    _seed(tmp_path)
    damage(tmp_path)
    before = {name: (tmp_path / name).read_bytes() for name in (BTC, ETH)}
    with pytest.raises(JevError):
        _next(tmp_path)
    assert before == {name: (tmp_path / name).read_bytes() for name in (BTC, ETH)}


def test_a_lost_journal_is_rebuilt_the_same(tmp_path):
    _seed(tmp_path)
    before = _curve(tmp_path)
    (tmp_path / BTC).unlink()
    assert _next(tmp_path)[1]
    assert _curve(tmp_path)[:3] == before


def test_a_clock_in_the_past_is_a_problem(tmp_path):
    _seed(tmp_path)
    with pytest.raises(JevError, match="el registro llega al 2026-12-23"):
        cloud.run(tmp_path, START, Archive("2026-12-22"), _now("2026-12-23"))
    assert len(_curve(tmp_path)) == 3


def test_a_run_overtaken_by_another_saves_nothing(tmp_path):
    _seed(tmp_path)
    archive, done = Archive("2026-12-24"), []

    def get(url):
        if not done:  # the other run starts and ends while this one downloads
            done.append(True)
            _next(tmp_path)
            done.append((tmp_path / BTC).read_bytes())
        return archive(url)
    with pytest.raises(SessionBusyError):
        _next(tmp_path, get)
    assert (tmp_path / BTC).read_bytes() == done[1]
    assert "Todo en orden" in (tmp_path / "estado.txt").read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".*"))


def test_a_run_killed_between_the_two_journals_is_completed_by_the_next(tmp_path, monkeypatch):
    _seed(tmp_path)
    put = cloud._put

    def killed(path, content):
        if path.name == ETH:
            raise KeyboardInterrupt
        put(path, content)
    monkeypatch.setattr(cloud, "_put", killed)
    with pytest.raises(KeyboardInterrupt):
        _next(tmp_path)
    monkeypatch.setattr(cloud, "_put", put)
    assert _next(tmp_path)[1]
    assert len(_curve(tmp_path)) == len(_curve(tmp_path, "ethusdt")) == 4


def test_an_order_that_failed_in_an_older_candle_is_reported(tmp_path, monkeypatch):
    first_close = cloud._day_ms(date(2026, 12, 22))

    class Broker(cloud.PaperBroker):
        def execute(self, order, market_price, timestamp):
            if timestamp == first_close:
                raise InsufficientFundsError("sin saldo")
            return super().execute(order, market_price, timestamp)
    monkeypatch.setattr(cloud, "PaperBroker", Broker)
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-25"), _now("2026-12-26"))
    assert not ok and "insufficient_funds en la vela del 2026-12-21" in report and "Todo en orden" not in report


def test_since_only_counts_for_a_new_state(tmp_path):
    _seed(tmp_path)
    report, ok = cloud.run(tmp_path, "2026-12-23", Archive("2026-12-24"), _now("2026-12-25"))
    assert ok and "desde la vela del 2026-12-21" in report


def test_a_late_archive_before_the_first_candle_is_a_problem(tmp_path):
    report, ok = cloud.run(tmp_path, START, Archive("2026-12-18"), _now("2026-12-24"))
    assert not ok and "datos atrasados" in report
