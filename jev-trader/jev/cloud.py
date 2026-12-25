"""`jev trend` on a throwaway cloud machine: simulated money, no keys, no computer of your own.

    python -m jev.cloud --state DIR

Daily candles come from Binance's public data archive (the files behind data.binance.vision,
read from their S3 bucket), each checked against its published SHA-256. The archive publishes
a day a few hours after it closes, so a run can be one candle behind the live market. Every
pending candle is decided in order, using only the closes up to it, and filled at that close
plus costs. The journals in DIR are the record: they are worked on in a local copy (SQLite is
not safe on a network folder) and written back only when the whole run succeeds. Run one at a
time: a run that finds the journals changed by another one saves nothing. ``estado.txt`` always
tells how the last run went, also when it failed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import http.client
import io
import logging
import os
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .brain.factory import build_engine
from .cli import trend_journal
from .config import Settings, load_settings
from .engine import OK, TradingEngine
from .execution.paper import PaperBroker
from .health import GRACE_MS, ORDER_PROBLEMS, check_session, render_health
from .journal import Journal
from .lock import SessionBusyError
from .market.csv_source import load_candles, save_candles
from .market.timeframes import make_candle
from .models import Candle, JevError, MarketDataError
from .portfolio import Portfolio

logger = logging.getLogger(__name__)

SOURCE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot"
DAY_MS = 86_400_000
DEFAULT_START = "2026-12-21"  # first candle decided; the trend rules were committed the next day
MAX_DATA_AGE_DAYS = 2  # a newer closed day than this without a file is a problem
# A price this many times above or below the previous close is taken for a wrong one: the worst
# days of BTC and ETH stay well inside. A person has to look at it; nothing is decided meanwhile.
MAX_JUMP = 3.0
ART = timezone(timedelta(hours=-3))

Get = Callable[[str], "bytes | None"]


def http_get(url: str) -> bytes | None:
    """The body of ``url``, or None when the file does not exist (yet)."""
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            error: Exception = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as exc:
            error = exc
        time.sleep(2 ** attempt)
    raise MarketDataError(f"cannot download {url}: {error}")


def _day_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _date(ts_ms: int) -> date:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date()


def _archive(get: Get, url: str, first: date, following: date) -> list[Candle] | None:
    """The candles in the file at ``url``: exactly one per day from ``first`` until ``following``."""
    body = get(url)
    if body is None:
        return None
    checksum = get(url + ".CHECKSUM")
    if not checksum or checksum.split()[:1] != [hashlib.sha256(body).hexdigest().encode()]:
        raise MarketDataError(f"checksum mismatch or missing for {url}")
    candles = []
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            text = archive.read(archive.namelist()[0]).decode()
        for row in csv.reader(io.StringIO(text)):
            if not row or not row[0].isdigit():  # some files carry a header
                continue
            opened = int(row[0])
            if opened >= 10**14:  # spot files are in microseconds since 2025
                opened //= 1000
            candles.append(make_candle(opened, *(float(v) for v in row[1:6])))
    except (zipfile.BadZipFile, IndexError, TypeError, ValueError) as exc:
        raise MarketDataError(f"unreadable data in {url}: {exc}") from exc
    if [c.timestamp for c in candles] != list(range(_day_ms(first), _day_ms(following), DAY_MS)):
        raise MarketDataError(f"{url} does not hold exactly the days from {first} until {following}")
    return candles


def _check_history(symbol: str, candles: Sequence[Candle]) -> None:
    for previous, current in zip(candles, candles[1:]):
        if current.timestamp - previous.timestamp != DAY_MS:
            raise MarketDataError(f"{symbol}: missing days between {_date(previous.timestamp)} "
                                  f"and {_date(current.timestamp)}")
        if current.high > previous.close * MAX_JUMP or current.low < previous.close / MAX_JUMP:
            raise MarketDataError(f"{symbol}: implausible price on {_date(current.timestamp)} (low {current.low:g}, "
                                  f"high {current.high:g}) after a close of {previous.close:g}")


def _cached(symbol: str, cache: Path, since: date, today: date) -> list[Candle]:
    """The candles in ``cache``, or none when it cannot be used: it is only a copy of the archive."""
    if not cache.is_file():
        return []
    try:
        candles = [c for c in load_candles(cache) if c.timestamp < _day_ms(today)]
        _check_history(symbol, candles)
    except (MarketDataError, ValueError, csv.Error) as exc:
        logger.warning("%s cannot be used and is downloaded again: %s", cache.name, exc)
        return []
    if not candles or candles[0].timestamp > _day_ms(since) or candles[0].timestamp % DAY_MS:
        return []
    return candles


def update_history(symbol: str, cache: Path, since: date, today: date, get: Get = http_get) -> list[Candle]:
    """Daily candles from ``since`` to the newest published one, kept in the CSV ``cache``."""
    pair = symbol.replace("/", "")
    candles = _cached(symbol, cache, since, today)
    day = _date(candles[-1].timestamp) + timedelta(days=1) if candles else since
    while day < today:  # today's candle is still open
        first = day.replace(day=1)
        following = (first + timedelta(days=32)).replace(day=1)
        month = None
        if following <= today:
            url = f"{SOURCE}/monthly/klines/{pair}/1d/{pair}-1d-{day:%Y-%m}.zip"
            month = _archive(get, url, first, following)
        if month is not None:
            candles += [c for c in month if c.timestamp >= _day_ms(day)]
            day = following
            continue
        tomorrow = day + timedelta(days=1)
        one = _archive(get, f"{SOURCE}/daily/klines/{pair}/1d/{pair}-1d-{day:%Y-%m-%d}.zip", day, tomorrow)
        if one is None:
            break  # not published yet; if it stays that way, the age check reports it
        candles += one
        day = tomorrow
    if not candles:
        raise MarketDataError(f"{symbol}: no daily candles published since {since}")
    _check_history(symbol, candles)
    save_candles(cache, candles)
    return candles


class ReplayMarket:
    """The history as it looked right after the close of candle ``end - 1``."""

    def __init__(self, candles: Sequence[Candle]) -> None:
        self.candles = list(candles)
        self.end = len(self.candles)

    def fetch_candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        return self.candles[max(0, self.end - limit):self.end]

    def now_ms(self) -> int:
        return self.candles[self.end - 1].timestamp + DAY_MS


def _settings() -> Settings:
    # env={}: nothing on the machine (keys, live mode, limits) can change the simulation.
    return load_settings(env={}, dotenv_path=None, engine="trend").with_overrides(trend_shadow="none")


def _run_pair(settings: Settings, journal: Journal, market: ReplayMarket, share: float,
              start_ms: int) -> tuple[int, list[str]]:
    """Decide the pending candles. Returns how many and the order problems of all but the newest
    (`check_session` only looks at the last day)."""
    pair = settings.symbol
    engine = TradingEngine(
        settings, market, PaperBroker(pair, share, settings.fee_pct, settings.slippage_pct), build_engine(settings),
        journal, portfolio=Portfolio(pair, settings.quote_currency, settings.base_currency),
        state_key=f"paper:{settings.exchange}:{pair}:{settings.timeframe}",
    )
    saved = journal.state_keys()
    if saved not in ([], [engine.state_name]) or engine.restore_state() != bool(saved):
        raise JevError(f"{Path(journal.path).name} no es un registro de {pair} que se pueda continuar: {saved}")
    done = engine.last_candle_ts if engine.last_candle_ts is not None else start_ms - DAY_MS
    if saved and done > market.candles[-1].timestamp:
        raise JevError(f"{pair}: el registro llega al {_date(done)} y los precios sólo al "
                       f"{_date(market.candles[-1].timestamp)}")
    pending = [i for i, c in enumerate(market.candles) if c.timestamp > done]
    problems = []
    for i in pending:
        market.end = i + 1
        day = _date(market.candles[i].timestamp)
        result = engine.step()
        if result.status != OK:
            raise JevError(f"{pair} {day}: step {result.status} {result.events}")
        if i != pending[-1]:
            problems += [f"{pair}: {kind} en la vela del {day}" for kind in result.events if kind in ORDER_PROBLEMS]
    return len(pending), problems


def _check_journal(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        result = connection.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        result = str(exc)
    finally:
        connection.close()
    if result != "ok":
        raise JevError(f"registro dañado, no se tocó: {path.name} ({result}). Apartándolo de la carpeta, "
                       "la próxima corrida lo rehace desde la primera vela")


def _first_day(path: Path) -> date:
    with Journal(str(path), read_only=True) as journal:
        return _date(journal.equity_curve()[0][0] - DAY_MS)


def _read(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _put(path: Path, content: bytes) -> None:
    """Replace ``path`` in one step, through a temporary name no other run shares."""
    fd, partial = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def _write_report(state: Path, report: str, now_ms: int) -> None:
    ran = datetime.fromtimestamp(now_ms / 1000, tz=ART)
    _put(state / "estado.txt", f"Corrida del {ran:%d/%m/%Y %H:%M} ART\n{report}\n".encode())


def run(state: Path, start: str = DEFAULT_START, get: Get = http_get, now_ms: int | None = None) -> tuple[str, bool]:
    """Bring every pair up to date. Returns the report and whether everything is in order.

    The report is also left in ``estado.txt``. When the run fails, that file says so and the
    journals stay as they were."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    state.mkdir(parents=True, exist_ok=True)
    try:
        report, ok = _run(state, start, get, now)
    except SessionBusyError:
        raise  # the other run writes the report
    except Exception as exc:
        problem = str(exc) if isinstance(exc, JevError) else f"{type(exc).__name__}: {exc}"
        _write_report(state, f"PROBLEMA la corrida falló y no se decidió nada nuevo: {problem}", now)
        raise
    _write_report(state, report, now)
    return report, ok


def _run(state: Path, start: str, get: Get, now: int) -> tuple[str, bool]:
    settings = _settings()
    pairs = settings.symbol_list
    first = date.fromisoformat(start)
    since = first - timedelta(days=settings.history_candles)
    with tempfile.TemporaryDirectory() as tmp:
        paths = {p: Path(trend_journal(str(Path(tmp) / "jev_trend.sqlite3"), p)) for p in pairs}
        before = {p: _read(state / path.name) for p, path in paths.items()}
        for pair, path in paths.items():
            if before[pair] is not None:
                path.write_bytes(before[pair])
                _check_journal(path)
        histories = {p: update_history(p, state / f"candles_{p.replace('/', '').lower()}.csv", since, _date(now), get)
                     for p in pairs}
        newest = min(h[-1].timestamp for h in histories.values())  # both pairs stop on the same day
        age = (now - (newest + DAY_MS)) // DAY_MS
        fresh = age < MAX_DATA_AGE_DAYS
        late = [] if fresh else [f"PROBLEMA datos atrasados: faltan {age} día(s) en el archivo de Binance"]
        if newest < _day_ms(first) and not any(before.values()):
            return "\n".join([f"Sin velas para decidir todavía: la primera es la del {first}.", *late]), fresh
        processed, problems = {}, []
        for pair, path in paths.items():
            market = ReplayMarket([c for c in histories[pair] if c.timestamp <= newest])
            with Journal(str(path)) as journal:  # closing the only connection folds the WAL into the file
                processed[pair], failed = _run_pair(settings.with_overrides(symbol=pair), journal, market,
                                                    settings.paper_start_cash / len(pairs), _day_ms(first))
            problems += failed
        # `jev health` on the replay's clock, not the wall clock
        sessions = [check_session(p, newest + DAY_MS + GRACE_MS) for p in paths.values()]
        decided_from = min(_first_day(p) for p in paths.values())  # --since only counts for a new state
        if any(_read(state / path.name) != before[pair] for pair, path in paths.items()):
            raise SessionBusyError("otra corrida guardó su resultado mientras tanto: esta no guarda nada")
        for path in paths.values():
            _put(state / path.name, path.read_bytes())
    lines = [f"Simulación en la nube · dinero simulado · desde la vela del {decided_from}",
             f"Última vela publicada: la del {_date(newest)} (cerró a las 21:00 ART de ese día) · decisiones nuevas: "
             + ", ".join(f"{p} {n}" for p, n in processed.items()),
             *(f"PROBLEMA {p}" for p in problems), *late, render_health(sessions)]
    if problems or late:
        lines[-1] = lines[-1].removesuffix("\nTodo en orden.")
    return "\n".join(lines), fresh and not problems and not any(s.problems for s in sessions)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jev.cloud", description=__doc__.splitlines()[0])
    parser.add_argument("--state", required=True, type=Path, help="carpeta donde quedan los journals y las velas")
    parser.add_argument("--since", default=DEFAULT_START,
                        help=f"primera vela a decidir, solo al crear el estado (por defecto {DEFAULT_START})")
    args = parser.parse_args(argv)
    try:
        report, ok = run(args.state, args.since)
    except JevError as exc:
        print(f"PROBLEMA {exc}", file=sys.stderr)
        return 1
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
