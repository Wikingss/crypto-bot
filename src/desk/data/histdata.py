"""Import HistData.com archives into UTC minute bars with separate bid and ask prices.

The vendor documents its files as "EST without daylight saving". The files say otherwise: US
payrolls (08:30 New York) spike at 08:30 of the file clock in summer as well as in winter. The
clock does change with the seasons, until 2018 on the American dates and from 2019 on the European
ones. Checked on every payroll release since 2010 and on gold's daily pause; a wrong hour would
move every session and every news release of the weeks in which the two calendars disagree.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from multiprocessing import get_context
from pathlib import Path

import polars as pl

from desk.data.barstore import BarStore
from desk.data.schema import BAR_SCHEMA, UTC_TIME

EUROPEAN_DATES_SINCE = 2019

#: The vendor's own minute files carry bid prices only.
BID_BAR_SCHEMA: dict[str, pl.DataType] = {
    "t": UTC_TIME,
    **dict.fromkeys(("bo", "bh", "bl", "bc"), pl.Float64()),
}

TICK_SCHEMA: dict[str, pl.DataType] = {"t": UTC_TIME, "bid": pl.Float64(), "ask": pl.Float64()}


def _localise(naive: pl.Expr, zone: str) -> pl.Expr:
    return naive.dt.replace_time_zone(zone, ambiguous="earliest", non_existent="null").dt.convert_time_zone(
        "UTC"
    )


def _utc(column: str, fmt: str) -> pl.Expr:
    naive = pl.col(column).str.to_datetime(fmt, strict=False, time_unit="us")
    american = _localise(naive, "America/New_York")
    european = _localise(naive.dt.offset_by("7h"), "Europe/Athens")  # seven hours ahead of New York
    return pl.when(naive.dt.year() >= EUROPEAN_DATES_SINCE).then(european).otherwise(american).alias("t")


def parse_ticks(raw: bytes) -> tuple[pl.DataFrame, dict[str, int]]:
    """Parse a tick file into sorted UTC quotes, returning how many rows were unusable and why."""
    dropped = {"crossed": 0, "non_positive": 0, "bad_time": 0}
    if not raw.strip():
        return pl.DataFrame(schema=TICK_SCHEMA), dropped
    frame = pl.read_csv(
        raw,
        has_header=False,
        new_columns=["ts", "bid", "ask", "volume"],
        schema_overrides={"ts": pl.String, "bid": pl.Float64, "ask": pl.Float64},
    )
    frame = frame.select(_utc("ts", "%Y%m%d %H%M%S%3f"), "bid", "ask")

    bad_time = pl.col("t").is_null()
    non_positive = (pl.col("bid") <= 0) | (pl.col("ask") <= 0)
    crossed = pl.col("ask") < pl.col("bid")
    dropped["bad_time"] = frame.filter(bad_time).height
    frame = frame.filter(~bad_time)
    dropped["non_positive"] = frame.filter(non_positive).height
    frame = frame.filter(~non_positive)
    dropped["crossed"] = frame.filter(crossed).height
    return frame.filter(~crossed).sort("t", maintain_order=True), dropped


def ticks_to_m1(ticks: pl.DataFrame) -> pl.DataFrame:
    """Aggregate sorted quotes into minute bars. Minutes without quotes stay absent."""
    if ticks.is_empty():
        return pl.DataFrame(schema=BAR_SCHEMA)
    bid, ask = pl.col("bid"), pl.col("ask")
    return (
        ticks.group_by(pl.col("t").dt.truncate("1m"), maintain_order=True)
        .agg(
            bid.first().alias("bo"),
            bid.max().alias("bh"),
            bid.min().alias("bl"),
            bid.last().alias("bc"),
            ask.first().alias("ao"),
            ask.max().alias("ah"),
            ask.min().alias("al"),
            ask.last().alias("ac"),
            (ask - bid).median().alias("sp"),
            pl.len().cast(pl.UInt32).alias("n"),
        )
        .sort("t")
        .cast(BAR_SCHEMA)  # type: ignore[arg-type]
    )


def parse_m1(raw: bytes) -> tuple[pl.DataFrame, dict[str, int]]:
    """Parse a vendor minute file (bid prices only) into sorted UTC bars."""
    dropped = {"bad_time": 0, "bad_ohlc": 0, "duplicate": 0}
    if not raw.strip():
        return pl.DataFrame(schema=BID_BAR_SCHEMA), dropped
    frame = pl.read_csv(
        raw,
        separator=";",
        has_header=False,
        new_columns=["ts", "bo", "bh", "bl", "bc", "volume"],
        schema_overrides={"ts": pl.String, **dict.fromkeys(("bo", "bh", "bl", "bc"), pl.Float64)},
    )
    frame = frame.select(_utc("ts", "%Y%m%d %H%M%S"), "bo", "bh", "bl", "bc")

    bad_time = pl.col("t").is_null()
    top = pl.max_horizontal("bo", "bc")
    bottom = pl.min_horizontal("bo", "bc")
    bad_ohlc = (pl.col("bl") <= 0) | (pl.col("bh") < top) | (pl.col("bl") > bottom)
    dropped["bad_time"] = frame.filter(bad_time).height
    frame = frame.filter(~bad_time)
    dropped["bad_ohlc"] = frame.filter(bad_ohlc).height
    frame = frame.filter(~bad_ohlc)
    unique = frame.unique(subset="t", keep="first", maintain_order=True)
    dropped["duplicate"] = frame.height - unique.height
    return unique.sort("t"), dropped


@dataclass(frozen=True)
class SpreadProfile:
    """Typical spread in basis points of the price, for each hour of the day in New York."""

    bp: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.bp) != 24 or min(self.bp) < 0:
            raise ValueError("profil spreadu wymaga 24 nieujemnych wartosci")


def measure_spread(samples: Iterable[pl.DataFrame]) -> SpreadProfile:
    """Build a cautious profile from tick samples: for each hour the widest of the sample medians."""
    hour = pl.col("t").dt.convert_time_zone("America/New_York").dt.hour().alias("hour")
    relative = ((pl.col("ask") - pl.col("bid")) / pl.col("bid") * 1e4).median().alias("bp")
    medians = pl.concat([ticks.group_by(hour).agg(relative) for ticks in samples])
    worst = dict(medians.group_by("hour").agg(pl.col("bp").max()).iter_rows())
    widest = max(worst.values())
    return SpreadProfile(tuple(worst.get(h, widest) for h in range(24)))


def with_modelled_ask(bid_bars: pl.DataFrame, profile: SpreadProfile) -> pl.DataFrame:
    """Add an ask side to bid-only bars. The spread is an estimate, so such bars form their own feed."""
    hour = pl.col("t").dt.convert_time_zone("America/New_York").dt.hour()
    spread = hour.replace_strict(dict(enumerate(profile.bp)), return_dtype=pl.Float64) / 1e4 * pl.col("bo")
    return (
        bid_bars.with_columns(spread.alias("sp"), pl.lit(0, pl.UInt32).alias("n"))
        .with_columns((pl.col(f"b{x}") + pl.col("sp")).alias(f"a{x}") for x in "ohlc")
        .select(list(BAR_SCHEMA))
    )


@dataclass(frozen=True)
class ImportResult:
    file: str
    symbol: str
    ticks: int = 0
    bars: int = 0
    dropped: dict[str, int] = field(default_factory=dict)
    error: str = ""


def _read_archive(path: Path) -> bytes:
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"oczekiwano jednego pliku CSV, jest {len(names)}")
        return archive.read(names[0])


type _Converted = tuple[ImportResult, pl.DataFrame | None]


def _convert(
    path: Path, pattern: str, parse: Callable[[bytes, str], tuple[int, dict[str, int], pl.DataFrame]]
) -> _Converted:
    match = re.search(pattern, path.name.upper())
    symbol = match.group(1) if match else ""
    try:
        if not symbol:
            raise ValueError("nie rozpoznano symbolu w nazwie pliku")
        rows, dropped, bars = parse(_read_archive(path), symbol)
    except (OSError, ValueError, zipfile.BadZipFile, pl.exceptions.PolarsError) as exc:
        return ImportResult(path.name, symbol, error=f"{type(exc).__name__}: {exc}"), None
    return ImportResult(path.name, symbol, rows, bars.height, dropped), bars


def _bars_from_ticks(raw: bytes, _: str) -> tuple[int, dict[str, int], pl.DataFrame]:
    ticks, dropped = parse_ticks(raw)
    return ticks.height, dropped, ticks_to_m1(ticks)


def _bars_from_minutes(
    raw: bytes, symbol: str, *, profiles: Mapping[str, SpreadProfile]
) -> tuple[int, dict[str, int], pl.DataFrame]:
    if symbol not in profiles:
        raise ValueError(f"brak profilu spreadu dla {symbol}")
    bars, dropped = parse_m1(raw)
    return 0, dropped, with_modelled_ask(bars, profiles[symbol])


def _import(
    convert: Callable[[Path], _Converted], paths: Iterable[Path], store: BarStore, feed: str, workers: int
) -> list[ImportResult]:
    """Convert archives in parallel. One bad file is reported and does not stop the rest.

    Workers only compute; this process alone writes. A New York month spills into the next UTC
    month, so neighbouring archives touch the same month file and parallel writers would corrupt it.
    """
    report: list[ImportResult] = []

    def store_all(converted: Iterable[_Converted]) -> None:
        for result, bars in converted:
            if bars is not None:
                store.write(feed, result.symbol, bars)
            report.append(result)

    files = list(paths)
    if workers <= 1:
        store_all(map(convert, files))
        return report
    # "spawn" because polars keeps threads that do not survive a fork, and Windows spawns anyway
    with ProcessPoolExecutor(workers, mp_context=get_context("spawn")) as pool:
        store_all(pool.map(convert, files))
    return report


_TICK_FILE = r"([A-Z]{6})_T_?\d{6}"
_MINUTE_FILE = r"([A-Z]{6})_M1_?\d{4}"


def import_tick_archives(
    paths: Iterable[Path], store: BarStore, *, feed: str = "histdata", workers: int = 2
) -> list[ImportResult]:
    """Real bid and ask, aggregated from ticks."""
    return _import(partial(_convert, pattern=_TICK_FILE, parse=_bars_from_ticks), paths, store, feed, workers)


def import_minute_archives(
    paths: Iterable[Path],
    store: BarStore,
    profiles: Mapping[str, SpreadProfile],
    *,
    feed: str = "histdata-m1",
    workers: int = 2,
) -> list[ImportResult]:
    """Real bid with a modelled ask, for markets whose full tick history would be too large to fetch."""
    parse = partial(_bars_from_minutes, profiles=dict(profiles))
    return _import(partial(_convert, pattern=_MINUTE_FILE, parse=parse), paths, store, feed, workers)
