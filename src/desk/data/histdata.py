"""Import HistData.com archives into UTC minute bars with separate bid and ask prices.

The vendor documents its files as "EST without daylight saving". The files say otherwise: US
payrolls (08:30 New York) spike at 08:30 of the file clock in summer as well as in winter. The
clock does change with the seasons, and the dates of the change are not constant either: until
2018 they are American, from March 2019 on European. The two differ by one hour for three weeks in
March and one in autumn. `resolve_clock` decides from the data, because a wrong hour would move
every session and every news release of those weeks.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path

import polars as pl

from desk.data.barstore import BarStore
from desk.data.schema import BAR_SCHEMA, UTC_TIME

_NEW_YORK = "America/New_York"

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


def _is_closed(utc: str) -> pl.Expr:
    """Hours in which these markets do not trade, or hardly: 17:00-18:00 New York and weekends."""
    local = pl.col(utc).dt.convert_time_zone(_NEW_YORK)
    hour, weekday = local.dt.hour(), local.dt.weekday()  # Monday is 1
    weekend = (weekday == 6) | ((weekday == 5) & (hour >= 17)) | ((weekday == 7) & (hour < 17))
    return weekend | (hour == 17)


def resolve_clock(naive: pl.Series) -> pl.Series:
    """Convert file times to UTC, choosing between the American and the European clock change.

    Each stretch of days on which the two disagree is decided on its own: the right clock is the
    one that leaves fewer minutes in hours when the market is closed.
    """
    frame = pl.DataFrame({"naive": naive.cast(pl.Datetime("us"))}).with_columns(
        _localise(pl.col("naive"), _NEW_YORK).alias("us"),
        _localise(pl.col("naive").dt.offset_by("7h"), "Europe/Athens").alias("eu"),
        (pl.col("naive").dt.year() * 2 + (pl.col("naive").dt.month() > 6).cast(pl.Int32)).alias("window"),
    )
    disputed = frame.filter(pl.col("us") != pl.col("eu"))
    if disputed.is_empty():
        return frame["us"].alias("t")
    votes = (
        disputed.with_columns(pl.col("naive").dt.truncate("1m"))
        .unique("naive")
        .group_by("window")
        .agg(_is_closed("us").sum().alias("us_bad"), _is_closed("eu").sum().alias("eu_bad"))
    )
    european = votes.filter(pl.col("eu_bad") < pl.col("us_bad"))["window"].implode()
    return frame.select(pl.when(pl.col("window").is_in(european)).then("eu").otherwise("us").alias("t"))["t"]


def _parse_time(frame: pl.DataFrame, fmt: str) -> pl.DataFrame:
    naive = frame["ts"].str.to_datetime(fmt, strict=False, time_unit="us")
    return frame.with_columns(resolve_clock(naive).alias("t"))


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
    frame = _parse_time(frame, "%Y%m%d %H%M%S%3f").select("t", "bid", "ask")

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
    frame = _parse_time(frame, "%Y%m%d %H%M%S").select("t", "bo", "bh", "bl", "bc")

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


def _convert_ticks(path: Path) -> tuple[ImportResult, pl.DataFrame | None]:
    match = re.search(r"([A-Z]{6})_T_?\d{6}", path.name.upper())
    symbol = match.group(1) if match else ""
    try:
        if not symbol:
            raise ValueError("nie rozpoznano symbolu w nazwie pliku")
        ticks, dropped = parse_ticks(_read_archive(path))
        bars = ticks_to_m1(ticks)
    except (OSError, ValueError, zipfile.BadZipFile, pl.exceptions.PolarsError) as exc:
        return ImportResult(path.name, symbol, error=f"{type(exc).__name__}: {exc}"), None
    return ImportResult(path.name, symbol, ticks.height, bars.height, dropped), bars


def import_tick_archives(
    paths: Iterable[Path], store: BarStore, *, feed: str = "histdata", workers: int = 2
) -> list[ImportResult]:
    """Convert tick archives to minute bars. One bad file is reported and does not stop the rest.

    Workers only compute; this process alone writes. A New York month spills into the next UTC
    month, so neighbouring archives touch the same month file and parallel writers would corrupt it.
    """
    report: list[ImportResult] = []

    def store_all(converted: Iterable[tuple[ImportResult, pl.DataFrame | None]]) -> None:
        for result, bars in converted:
            if bars is not None:
                store.write(feed, result.symbol, bars)
            report.append(result)

    files = list(paths)
    if workers <= 1:
        store_all(map(_convert_ticks, files))
        return report
    # "spawn" because polars keeps threads that do not survive a fork, and Windows spawns anyway
    with ProcessPoolExecutor(workers, mp_context=get_context("spawn")) as pool:
        store_all(pool.map(_convert_ticks, files))
    return report
