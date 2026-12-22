"""Intraday momentum outside the noise area.

Idea: every hour of the day has a typical distance from the opening price. A move beyond it is a
sign of imbalance and tends to go on until the close. After Zarattini, Aziz & Barbon (2024), "Beat
the Market: An Effective Intraday Momentum Strategy for S&P500 ETF (SPY)".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import daily
from desk.quant import indicators as ind
from desk.quant.bars import Bars
from desk.quant.strategies.common import (
    DAY_END,
    LONDON_OPEN,
    NEW_YORK_OPEN,
    RANGE_DAYS,
    calendar_days,
    make_plan,
    until,
)
from desk.quant.strategy import Plan, Strategy


@dataclass(frozen=True)
class NoiseMomentum(Strategy):
    family: ClassVar[str] = "noise"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 30

    anchor: str = "NY"
    """Which opening starts the day: LDN is 08:00 London, NY is 09:30 New York."""
    band: float = 1.0
    """Width of the noise area in units of the usual move."""
    lookback: int = 14
    stop_adr: float = 0.4

    @property
    def history_days(self) -> int:
        return calendar_days(max(self.lookback, RANGE_DAYS) + 1)

    def decide(self, bars: Bars) -> Plan:
        london = self.anchor == "LDN"
        since = bars.ldn_minute - LONDON_OPEN if london else bars.ny_minute - NEW_YORK_OPEN
        inside = (since > 0) & (bars.ny_minute <= DAY_END)
        opening = daily.since_mark(bars.o, since == self.minutes, bars.day)
        previous = daily.previous_day_mark(bars.c, bars.ny_minute == DAY_END, bars.day)

        move = np.where(inside, np.abs(bars.c / opening - 1), np.nan)
        usual = self.band * daily.past_mean_at_same_time(move, bars.day, since, days=self.lookback)
        average = ind.running_mean_of_group((bars.h + bars.l + bars.c) / 3, bars.day * 2 + (since > 0))
        # beyond the noise area, and on the right side of the session's average price
        top = np.fmax(np.fmax(opening, previous) * (1 + usual), average)
        bottom = np.fmin(np.fmin(opening, previous) * (1 - usual), average)

        ready = inside & np.isfinite(usual) & np.isfinite(opening)
        entry = ready & (bars.ny_minute < DAY_END)
        return make_plan(
            bars,
            long=entry & (bars.c > top),
            short=entry & (bars.c < bottom),
            stop=self.stop_adr * daily.average_range(bars, RANGE_DAYS),
            hold_until=until(bars, DAY_END),
            exit_long=ready & (bars.c < top),
            exit_short=ready & (bars.c > bottom),
        )
