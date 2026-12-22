"""Synthetic minute bars with real trading hours, for tests only."""

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl

from desk.data.schema import BAR_SCHEMA


def random_market(
    days: int = 60, seed: int = 1, start: datetime = datetime(2025, 1, 5, tzinfo=UTC), every: str = "1m"
) -> pl.DataFrame:
    """A random walk with a daily volatility pattern, a pause at 17:00-18:00 New York and weekends."""
    rng = np.random.default_rng(seed)
    t = pl.datetime_range(
        start, start + timedelta(days=days), every, eager=True, time_unit="us", closed="left"
    )
    frame = pl.DataFrame({"t": t}).with_columns(
        pl.col("t").dt.convert_time_zone("America/New_York").alias("ny")
    )
    hour, weekday = pl.col("ny").dt.hour(), pl.col("ny").dt.weekday()
    closed = (hour == 17) | (weekday == 6) | ((weekday == 5) & (hour >= 17)) | ((weekday == 7) & (hour < 18))
    frame = frame.filter(~closed)
    active = np.where(
        (frame["ny"].dt.hour().to_numpy() >= 3) & (frame["ny"].dt.hour().to_numpy() < 16), 1.0, 0.4
    )
    n = frame.height
    path = 2000 + np.cumsum(rng.normal(size=n) * 0.5 * active + rng.normal(size=n) * 0.0)
    opens = np.concatenate(([2000.0], path[:-1]))
    wick = np.abs(rng.normal(size=(2, n))) * 0.2 * active
    high, low = np.maximum(opens, path) + wick[0], np.minimum(opens, path) - wick[1]
    spread = np.full(n, 0.3)
    return (
        frame.select("t")
        .with_columns(
            *(pl.Series(k, v) for k, v in {"bo": opens, "bh": high, "bl": low, "bc": path}.items()),
            *(pl.Series(k, v + spread) for k, v in {"ao": opens, "ah": high, "al": low, "ac": path}.items()),
            pl.Series("sp", spread),
            pl.Series("n", np.ones(n, dtype=np.uint32)),
        )
        .select(list(BAR_SCHEMA))
    )
