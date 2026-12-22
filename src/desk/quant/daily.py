"""Features built from whole trading days. A row never sees its own day beyond its own bar."""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from desk.quant.bars import Bars, Floats, Ints
from desk.quant.strategy import Bools


def _rows(day: Ints) -> tuple[Ints, int]:
    """Consecutive number of each bar's trading day."""
    unique, row = np.unique(day, return_inverse=True)
    return np.asarray(row, dtype=np.int64), unique.size


def _past_mean(table: Floats, days: int, minimum: int) -> Floats:
    """For each row the mean over the previous `days` rows, column by column, skipping gaps."""
    out = np.full(table.shape, np.nan)
    if table.shape[0] <= minimum:
        return out
    padded = np.concatenate((np.full((days, *table.shape[1:]), np.nan), table[:-1]))
    windows = sliding_window_view(padded, days, axis=0)
    known = ~np.isnan(windows)
    count = known.sum(axis=-1)
    total = np.where(known, windows, 0.0).sum(axis=-1)
    enough = count >= minimum
    out[enough] = total[enough] / count[enough]
    return out


def average_range(bars: Bars, days: int) -> Floats:
    """Mean high-low range of the last `days` finished trading days."""
    row, n = _rows(bars.day)
    high, low = np.full(n, -np.inf), np.full(n, np.inf)
    np.maximum.at(high, row, bars.h)
    np.minimum.at(low, row, bars.l)
    return np.asarray(_past_mean(high - low, days, days)[row], dtype=np.float64)


def past_mean_at_same_time(x: Floats, day: Ints, minute: Ints, *, days: int) -> Floats:
    """Mean of `x` over the previous `days` days at the same time of day; needs half of them."""
    row, n = _rows(day)
    times, column = np.unique(minute, return_inverse=True)
    table = np.full((n, times.size), np.nan)
    table[row, column] = x
    return np.asarray(_past_mean(table, days, max(1, days // 2))[row, column], dtype=np.float64)


def past_drift_at_same_time(x: Floats, day: Ints, minute: Ints, *, days: int) -> tuple[Floats, Floats]:
    """Mean of `x` at the same time on the previous `days` days, and its t statistic."""
    mean = past_mean_at_same_time(x, day, minute, days=days)
    square = past_mean_at_same_time(x**2, day, minute, days=days)
    error = np.sqrt(np.maximum(square - mean**2, 0.0) / days)
    return mean, np.divide(mean, error, out=np.zeros(x.size), where=error > 1e-12)


def _marks(x: Floats, marked: Bools, day: Ints) -> tuple[Floats, Ints, Ints]:
    row, n = _rows(day)
    value, position = np.full(n, np.nan), np.full(n, day.size, dtype=np.int64)
    index = np.flatnonzero(marked)
    value[row[index]], position[row[index]] = x[index], index
    return value, position, row


def since_mark(x: Floats, marked: Bools, day: Ints) -> Floats:
    """Value of `x` at the day's marked bar, from that bar until the end of the day."""
    value, position, row = _marks(x, marked, day)
    return np.where(np.arange(day.size) >= position[row], value[row], np.nan)


def previous_day_mark(x: Floats, marked: Bools, day: Ints) -> Floats:
    """Value of `x` at the marked bar of the previous trading day."""
    value, _, row = _marks(x, marked, day)
    return np.asarray(np.concatenate(([np.nan], value[:-1]))[row], dtype=np.float64)


def rank_in_past(x: Floats, marked: Bools, day: Ints, *, days: int) -> Floats:
    """Share of the previous `days` days whose value at the mark was not above today's, from the mark on."""
    value, position, row = _marks(x, marked, day)
    out = np.full(value.size, np.nan)
    if value.size > days:
        past = sliding_window_view(value[:-1], days)
        today = value[days:]
        known = ~np.isnan(past)
        enough = known.sum(axis=1) >= days // 2
        lower = (past <= today[:, None]).sum(axis=1)
        good = enough & ~np.isnan(today)
        out[days:][good] = lower[good] / known.sum(axis=1)[good]
    return np.where(np.arange(day.size) >= position[row], out[row], np.nan)


def window_range(
    bars: Bars, window: Bools, *, end: Bools, bars_expected: int | None = None
) -> tuple[Floats, Floats]:
    """High and low of a time window of the day, visible from the window's last bar on.

    With `bars_expected`, a window that misses any bar has no range at all.
    """
    row, n = _rows(bars.day)
    high, low, count = np.full(n, -np.inf), np.full(n, np.inf), np.zeros(n, dtype=np.int64)
    np.maximum.at(high, row[window], bars.h[window])
    np.minimum.at(low, row[window], bars.l[window])
    np.add.at(count, row[window], 1)
    missing = count < (bars_expected or 1)
    high[missing], low[missing] = np.nan, np.nan
    _, position, _ = _marks(bars.c, end, bars.day)
    visible = np.arange(len(bars)) >= position[row]
    return np.where(visible, high[row], np.nan), np.where(visible, low[row], np.nan)


def first_of_day(event: Bools, day: Ints) -> Bools:
    """Only the first event of every trading day."""
    index = np.flatnonzero(event)
    keep = np.zeros(event.size, dtype=bool)
    if index.size:
        fresh = np.concatenate(([True], day[index][1:] != day[index][:-1]))
        keep[index[fresh]] = True
    return keep
