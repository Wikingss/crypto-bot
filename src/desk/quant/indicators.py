"""Causal indicators over a fixed number of past bars.

Recursive averages (EMA, Wilder's ATR) are avoided on purpose: their value depends on where the
history starts, so a live desk with a few weeks of data would disagree with a backtest over years.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

Floats = npt.NDArray[np.float64]


def _windows(x: Floats, n: int) -> Floats:
    return sliding_window_view(x, n)


def _aligned(values: Floats, size: int) -> Floats:
    """Put window results at the window's last bar; earlier bars have no value yet."""
    out = np.full(size, np.nan)
    if values.size:
        out[size - values.size :] = values
    return out


def _roll(x: Floats, n: int, reduce: str) -> Floats:
    if x.size < n:
        return np.full(x.size, np.nan)
    w = _windows(x, n)
    return _aligned(np.asarray(getattr(w, reduce)(axis=1), dtype=np.float64), x.size)


def sma(x: Floats, n: int) -> Floats:
    return _roll(x, n, "mean")


def rolling_std(x: Floats, n: int) -> Floats:
    return _roll(x, n, "std")


def rolling_max(x: Floats, n: int) -> Floats:
    return _roll(x, n, "max")


def rolling_min(x: Floats, n: int) -> Floats:
    return _roll(x, n, "min")


def _shift(x: Floats) -> Floats:
    return np.concatenate(([np.nan], x[:-1])) if x.size else x


def previous_high(high: Floats, n: int) -> Floats:
    """Highest high of the n bars before the current one."""
    return _shift(rolling_max(high, n))


def previous_low(low: Floats, n: int) -> Floats:
    return _shift(rolling_min(low, n))


def true_range(h: Floats, low: Floats, c: Floats) -> Floats:
    prev = np.concatenate((c[:1], c[:-1]))
    tr = np.maximum(h - low, np.maximum(np.abs(h - prev), np.abs(low - prev)))
    if tr.size:
        tr[0] = h[0] - low[0]
    return np.asarray(tr, dtype=np.float64)


def atr(h: Floats, low: Floats, c: Floats, n: int) -> Floats:
    return sma(true_range(h, low, c), n)


def zscore(x: Floats, n: int) -> Floats:
    spread = rolling_std(x, n)
    flat = spread < 1e-12 * np.maximum(1.0, np.abs(x))
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (x - sma(x, n)) / np.where(flat, 1.0, spread)
    return np.where(flat, 0.0, z)


def efficiency_ratio(x: Floats, n: int) -> Floats:
    """Net move over n bars divided by the path walked: 1 is a straight trend, 0 is pure chop."""
    if x.size <= n:
        return np.full(x.size, np.nan)
    net = np.abs(x[n:] - x[:-n])
    path = _windows(np.abs(np.diff(x)), n).sum(axis=1)
    ratio = np.divide(net, path, out=np.zeros_like(net), where=path > 1e-12 * np.maximum(1.0, np.abs(x[n:])))
    return _aligned(ratio, x.size)


def percent_rank(x: Floats, n: int) -> Floats:
    """Share of the last n values, the current one included, that are not above the current one."""
    if x.size < n:
        return np.full(x.size, np.nan)
    w = _windows(x, n)
    rank = np.asarray((w <= w[:, -1:]).mean(axis=1), dtype=np.float64)
    rank[np.isnan(w).any(axis=1)] = np.nan
    return _aligned(rank, x.size)


def _group_starts(group: npt.NDArray[np.int64]) -> npt.NDArray[np.int64]:
    """For every row, the index at which its group began. Groups are consecutive runs."""
    new = np.ones(group.size, dtype=bool)
    new[1:] = group[1:] != group[:-1]
    return np.asarray(np.maximum.accumulate(np.where(new, np.arange(group.size), 0)), dtype=np.int64)


def first_of_group(x: Floats, group: npt.NDArray[np.int64]) -> Floats:
    return np.asarray(x[_group_starts(group)], dtype=np.float64)


def running_mean_of_group(x: Floats, group: npt.NDArray[np.int64]) -> Floats:
    start = _group_starts(group)
    total = np.cumsum(x)
    before = np.where(start > 0, total[start - 1], 0.0)
    return np.asarray((total - before) / (np.arange(x.size) - start + 1), dtype=np.float64)


def running_max_of_group(x: Floats, group: npt.NDArray[np.int64]) -> Floats:
    out = x.copy()
    for i in range(1, x.size):
        if group[i] == group[i - 1] and out[i - 1] > out[i]:
            out[i] = out[i - 1]
    return out


def running_min_of_group(x: Floats, group: npt.NDArray[np.int64]) -> Floats:
    return -running_max_of_group(-x, group)
