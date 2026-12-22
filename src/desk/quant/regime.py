"""What kind of market is this? One label per bar, from the last day's path and volatility.

Disturbance by scheduled news is a matter of the calendar, not of prices, so it is handled by the
blackout windows of the trade gate and not here.
"""

from __future__ import annotations

from enum import IntEnum

import numpy as np

from desk.quant import indicators as ind
from desk.quant.bars import Bars, Floats, Ints

#: A random walk has an efficiency ratio of about 0.10 over a day of 15-minute bars; it exceeds 0.20
#: about one time in eight.
TREND = 0.20
RANGE = 0.12
VOLATILE = 1.5
QUIET = 0.6


class Regime(IntEnum):
    UNKNOWN = 0
    MIXED = 1
    RANGING = 2
    TREND_UP = 3
    TREND_DOWN = 4
    HIGH_VOLATILITY = 5
    LOW_VOLATILITY = 6


def _per_day(bars: Bars) -> int:
    return 23 * 60 // bars.minutes


def trend_strength(bars: Bars) -> Floats:
    """Efficiency ratio over the last trading day, signed by the direction of the move."""
    n = _per_day(bars)
    strength = ind.efficiency_ratio(bars.c, n)
    move = np.full(len(bars), np.nan)
    if len(bars) > n:
        move[n:] = bars.c[n:] - bars.c[:-n]
    return np.asarray(strength * np.sign(move), dtype=np.float64)


def volatility_ratio(bars: Bars) -> Floats:
    """True range of the last four hours against the last five days."""
    fast = ind.atr(bars.h, bars.l, bars.c, 240 // bars.minutes)
    slow = ind.atr(bars.h, bars.l, bars.c, 5 * _per_day(bars))
    ratio: Floats = np.divide(fast, slow, out=np.full(len(bars), np.nan), where=slow > 0)
    return ratio


def classify(bars: Bars) -> Ints:
    trend, volatility = trend_strength(bars), volatility_ratio(bars)
    label = np.full(len(bars), Regime.MIXED, dtype=np.int64)
    label[np.abs(trend) <= RANGE] = Regime.RANGING
    label[trend >= TREND] = Regime.TREND_UP
    label[trend <= -TREND] = Regime.TREND_DOWN
    label[(volatility <= QUIET) & (np.abs(trend) < TREND)] = Regime.LOW_VOLATILITY
    label[volatility >= VOLATILE] = Regime.HIGH_VOLATILITY
    label[np.isnan(trend) | np.isnan(volatility)] = Regime.UNKNOWN
    return label
