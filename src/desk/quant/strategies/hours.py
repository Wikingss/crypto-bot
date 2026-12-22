"""Hour-of-day drift: trade the hour whose moves leaned one way on past days.

The hours are not chosen by hand. For every half hour the strategy looks at the same clock time on
previous days only, and acts when the average move is significant and larger than its cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import daily
from desk.quant.bars import MINUTE, Bars
from desk.quant.strategies.common import DAY_END, RANGE_DAYS, calendar_days, make_plan
from desk.quant.strategy import Plan, Strategy

_HOLD_MINUTES = 60
_STOP_ADR = 0.4


@dataclass(frozen=True)
class HourOfDay(Strategy):
    family: ClassVar[str] = "hours"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 30

    lookback: int = 120
    """Past days that are compared."""
    t_min: float = 3.0
    """Significance (t statistic) that the average move must have."""

    @property
    def history_days(self) -> int:
        return calendar_days(self.lookback + RANGE_DAYS + 1)

    def decide(self, bars: Bars) -> Plan:
        adr = daily.average_range(bars, RANGE_DAYS)
        ahead = _HOLD_MINUTES // self.minutes
        move = np.full(len(bars), np.nan)
        if len(bars) > ahead:
            on_time = bars.close_time[ahead:] - bars.close_time[:-ahead] == _HOLD_MINUTES * MINUTE
            same_day = bars.day[ahead:] == bars.day[:-ahead]
            move[:-ahead] = (
                np.where(on_time & same_day, bars.c[ahead:] - bars.c[:-ahead], np.nan) / adr[:-ahead]
            )
        # only finished days enter, so today's own future move is never used
        mean, t = daily.past_drift_at_same_time(move, bars.day, bars.ny_minute, days=self.lookback)
        worth = (np.abs(mean) * adr >= 2 * bars.spread) & (np.abs(t) >= self.t_min)
        active = worth & (bars.ny_minute + _HOLD_MINUTES <= DAY_END)
        return make_plan(
            bars,
            long=active & (mean > 0),
            short=active & (mean < 0),
            stop=_STOP_ADR * adr,
            hold_until=bars.close_time + _HOLD_MINUTES * MINUTE,
        )
