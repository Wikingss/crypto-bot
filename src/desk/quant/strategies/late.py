"""Momentum into the close: the day's direction tends to continue in the last half hour.

After Gao, Han, Li & Zhou (2018), "Market Intraday Momentum", and Baltussen, Da, Lammers & Martens
(2021), "Hedging Demand and Market Intraday Momentum". The closing time belongs to the market: index
futures 16:00, gold's settlement 13:30, currency futures 15:00, all New York.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import daily
from desk.quant.bars import Bars
from desk.quant.strategies.common import DAY_END, RANGE_DAYS, calendar_days, make_plan, until
from desk.quant.strategy import Plan, Strategy

_STOP_ADR = 0.25


@dataclass(frozen=True)
class LateMomentum(Strategy):
    family: ClassVar[str] = "late"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 30

    close: int = DAY_END
    """The market's closing time in New York minutes since midnight."""
    threshold: float = 0.0
    """Smallest move since yesterday's close, in average daily ranges."""

    @property
    def history_days(self) -> int:
        return calendar_days(RANGE_DAYS + 1)

    def decide(self, bars: Bars) -> Plan:
        adr = daily.average_range(bars, RANGE_DAYS)
        move = bars.c - daily.previous_day_mark(bars.c, bars.ny_minute == self.close, bars.day)
        now = (bars.ny_minute == self.close - self.minutes) & (np.abs(move) >= self.threshold * adr)
        return make_plan(
            bars,
            long=now & (move > 0),
            short=now & (move < 0),
            stop=_STOP_ADR * adr,
            hold_until=until(bars, self.close),
        )
