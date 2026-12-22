"""Pieces shared by the strategy families."""

from __future__ import annotations

import numpy as np

from desk.quant.bars import MINUTE, Bars, Floats, Ints
from desk.quant.strategy import Bools, Plan

#: Minutes since midnight, in the city named.
LONDON_OPEN = 8 * 60
LONDON_FIX = 16 * 60
NEW_YORK_OPEN = 9 * 60 + 30
#: Every strategy is out by 16:00 New York, an hour before the rollover with its spreads and swaps.
DAY_END = 16 * 60

#: Days behind the average daily range, the common yardstick for stops.
RANGE_DAYS = 14


def until(bars: Bars, minute: int) -> Ints:
    """The moment when New York shows `minute` on the bar's own trading day."""
    return np.asarray(bars.close_time + (minute - bars.ny_minute) * MINUTE, dtype=np.int64)


def calendar_days(trading_days: int) -> int:
    """Calendar days that surely contain so many trading days, holidays included."""
    return trading_days * 7 // 5 + 14


def make_plan(
    bars: Bars,
    long: Bools,
    short: Bools,
    stop: Floats,
    hold_until: Ints,
    *,
    target: Floats | None = None,
    exit_long: Bools | None = None,
    exit_short: Bools | None = None,
) -> Plan:
    """Assemble a plan, dropping wishes whose stop is not a usable distance."""
    usable = np.isfinite(stop) & (stop > 0)
    side = np.where(long & usable, 1, 0) - np.where(short & usable, 1, 0)
    never = np.zeros(len(bars), dtype=bool)
    return Plan(
        side=np.asarray(side, dtype=np.int64),
        stop=stop,
        target=np.full(len(bars), np.nan) if target is None else target,
        hold_until=hold_until,
        exit_long=never if exit_long is None else exit_long,
        exit_short=never.copy() if exit_short is None else exit_short,
    )
