"""Session breakout: the first close outside the range that preceded the session.

London and New York are separate: London breaks the Asian night, New York its own first half hour.
A narrow range before the session is a sign of compressed volatility and can be demanded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import daily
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

_ENTRY_MINUTES = 180
_SQUEEZE_DAYS = 60


@dataclass(frozen=True)
class SessionBreakout(Strategy):
    family: ClassVar[str] = "breakout"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15

    session: str = "LDN"
    squeeze: float = 1.0
    """Trade only when the range ranks among this share of the narrowest in 60 days; 1.0 is always."""
    pad_adr: float = 0.05

    @property
    def history_days(self) -> int:
        return calendar_days(_SQUEEZE_DAYS + RANGE_DAYS + 1)

    def decide(self, bars: Bars) -> Plan:
        if self.session == "LDN":
            clock, start, end, expected = bars.ldn_minute, 0, LONDON_OPEN, 28
        else:
            clock, start, end, expected = bars.ny_minute, NEW_YORK_OPEN, NEW_YORK_OPEN + 30, 2
        ends = clock == end
        high, low = daily.window_range(
            bars, (clock > start) & (clock <= end), end=ends, bars_expected=expected
        )
        adr = daily.average_range(bars, RANGE_DAYS)

        open_now = (clock > end) & (clock <= end + _ENTRY_MINUTES)
        if self.squeeze < 1:
            open_now &= (
                daily.rank_in_past((high - low) / adr, ends, bars.day, days=_SQUEEZE_DAYS) <= self.squeeze
            )
        up = daily.first_of_day(open_now & (bars.c > high + self.pad_adr * adr), bars.day)
        down = daily.first_of_day(open_now & (bars.c < low - self.pad_adr * adr), bars.day)
        beyond_middle = np.abs(bars.c - (high + low) / 2)
        return make_plan(
            bars,
            long=up,
            short=down,
            stop=np.clip(beyond_middle, 0.2 * adr, 0.5 * adr),
            hold_until=until(bars, DAY_END),
        )
