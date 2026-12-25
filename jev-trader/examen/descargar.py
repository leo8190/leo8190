"""Baja del archivo público de Binance las velas diarias de todos los pares USDT, incluidos los deslistados.

    python examen/descargar.py CARPETA          # reanudable: saltea lo ya bajado; unos 10 minutos

Verifica el checksum publicado de cada archivo. Omite los tokens apalancados y los pares que empezaron después de
enero de 2025: no llegan a las 361 velas que pide el protocolo. No usa claves.
"""

import concurrent.futures
import hashlib
import io
import re
import sys
import threading
import urllib.parse
import zipfile
from pathlib import Path

import requests

HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
LAST_MONTH = "2026-12"  # mes en curso: sale de los archivos diarios
LAST_DAY = "2026-12-23"
_local = threading.local()


def get(url: str) -> bytes:
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    for attempt in range(4):
        try:
            response = _local.session.get(url, timeout=30)
            response.raise_for_status()
            return response.content
        except requests.RequestException:
            if attempt == 3:
                raise
    raise AssertionError


def listing(query: str, tag: str) -> list[str]:
    found, marker = [], ""
    while True:
        text = get(f"{HOST}?{query}&marker={urllib.parse.quote(marker)}").decode()
        page = re.findall(rf"<{tag}>([^<]+)</{tag}>", text)
        found += page
        if "<IsTruncated>true" not in text:
            return found
        marker = page[-1]


def download(symbol: str, folder: Path) -> None:
    target = folder / f"{symbol}.csv"
    if target.exists():
        return
    base = f"data/spot/{{}}/klines/{symbol}/1d/"
    keys = listing("prefix=" + base.format("monthly"), "Key")
    keys += listing("prefix=" + base.format("daily") + f"{symbol}-1d-{LAST_MONTH}", "Key")
    keys = [k for k in keys if k.endswith(".zip") and k[-14:-4] <= LAST_DAY or k.endswith(".zip") and "monthly" in k]
    if not keys or min(re.search(r"-1d-(\d{4}-\d\d)", k).group(1) for k in keys) > "2025-01":
        return
    rows = {}
    for key in keys:
        blob = get(f"{HOST}/{key}")
        if hashlib.sha256(blob).hexdigest() != get(f"{HOST}/{key}.CHECKSUM").decode().split()[0]:
            raise ValueError(f"checksum distinto: {key}")
        archive = zipfile.ZipFile(io.BytesIO(blob))
        for line in archive.read(archive.namelist()[0]).decode().splitlines():
            c = line.split(",")
            if c[0].isdigit():
                ts = int(c[0]) // (1000 if len(c[0]) > 13 else 1)  # desde 2025 vienen en microsegundos
                rows[ts] = ",".join([str(ts), *c[1:6], c[7]])
    partial = target.with_suffix(".tmp")
    partial.write_text("timestamp,open,high,low,close,volume,quote_volume\n"
                       + "".join(rows[ts] + "\n" for ts in sorted(rows)), encoding="utf-8")
    partial.rename(target)


def main() -> int:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    prefixes = listing("delimiter=/&prefix=data/spot/monthly/klines/", "Prefix")
    symbols = {p.split("/")[-2] for p in prefixes if p.endswith("USDT/")}
    symbols = sorted(s for s in symbols if s.isascii() and not re.search(r"(DOWN|BULL|BEAR)USDT$", s))
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(48) as pool:
        jobs = {pool.submit(download, s, folder): s for s in symbols}
        for job in concurrent.futures.as_completed(jobs):
            if job.exception():
                failed += 1
                print(f"{jobs[job]}: {job.exception()}")
    print(f"{len(list(folder.glob('*.csv')))} pares en {folder}, {failed} con error")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
