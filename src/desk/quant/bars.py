"""Signal bars as plain arrays. The lab and the live desk build them with this same function."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import UTC, datetime

import numpy as np
import numpy.typing as npt
import polars as pl

Floats = npt.NDArray[np.float64]
Ints = npt.NDArray[np.int64]

MINUTE = 60_000_000  # microseconds


def to_micros(moment: datetime) -> int:
    return round(moment.timestamp() * 1e6)


def from_micros(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1e6, UTC)


@dataclass(frozen=True)
class Bars:
    """Bid bars of one instrument. Row i may be used from `close_time[i]` on, never earlier."""

    symbol: str
    minutes: int
    close_time: Ints
    o: Floats
    h: Floats
    l: Floats  # noqa: E741
    c: Floats
    spread: Floats
    ny_minute: Ints
    """Bar's close in New York, in minutes since midnight of the trading day; negative the evening before."""
    ldn_minute: Ints
    day: Ints
    """Ordinal of the trading day, which starts at 17:00 New York on the previous evening."""
    weekday: Ints
    """Weekday of the trading day, Monday is 0."""

    def __len__(self) -> int:
        return self.close_time.size

    def prefix(self, n: int) -> Bars:
        """The first n bars: what was known at that point."""
        return Bars(
            self.symbol,
            self.minutes,
            *(getattr(self, f.name)[:n] for f in fields(self)[2:]),
        )


def resample(m1: pl.DataFrame, symbol: str, minutes: int, *, now: datetime | None = None) -> Bars:
    """Aggregate minute bars. With `now` given, bars that are not finished yet are left out."""
    if minutes <= 0 or 1440 % minutes:
        raise ValueError(f"interwal musi dzielic dobe: {minutes}")
    frame = (
        m1.group_by_dynamic("t", every=f"{minutes}m")
        .agg(
            pl.col("bo").first(),
            pl.col("bh").max(),
            pl.col("bl").min(),
            pl.col("bc").last(),
            pl.col("sp").median(),
        )
        .with_columns(pl.col("t").dt.offset_by(f"{minutes}m").alias("close"))
    )
    if now is not None:
        frame = frame.filter(pl.col("close") <= now)
    opened = pl.col("t").dt.convert_time_zone("America/New_York").dt.replace_time_zone(None)
    day = opened.dt.offset_by("7h").dt.date()

    def since_midnight(zone: str) -> pl.Expr:
        wall = pl.col("close").dt.convert_time_zone(zone).dt.replace_time_zone(None)
        return (wall - day.cast(pl.Datetime("us"))).dt.total_minutes()

    frame = frame.with_columns(
        since_midnight("America/New_York").alias("ny_minute"),
        since_midnight("Europe/London").alias("ldn_minute"),
        (day.cast(pl.Int32).cast(pl.Int64) + 719_163).alias("day"),  # to Python's date ordinal
        (day.dt.weekday().cast(pl.Int64) - 1).alias("weekday"),
    )
    return Bars(
        symbol,
        minutes,
        frame["close"].cast(pl.Int64).to_numpy(),
        *(frame[c].to_numpy() for c in ("bo", "bh", "bl", "bc", "sp")),
        *(frame[c].to_numpy() for c in ("ny_minute", "ldn_minute", "day", "weekday")),
    )
