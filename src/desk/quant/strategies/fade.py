"""Mean reversion, allowed only while the market moves sideways."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import indicators as ind
from desk.quant.bars import MINUTE, Bars
from desk.quant.regime import Regime, classify
from desk.quant.strategies.common import DAY_END, calendar_days, make_plan, until
from desk.quant.strategy import Plan, Strategy

_MEAN = 40
_HOLD_MINUTES = 4 * 60
_STOP_DISTANCE = 1.25


@dataclass(frozen=True)
class RangeFade(Strategy):
    family: ClassVar[str] = "fade"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15

    z: float = 2.0
    """Distance from the 10-hour mean, in standard deviations, that counts as stretched."""
    hours: str = "ASIA"
    """ASIA trades 19:00-02:00 New York only, ALL from 19:00 until 15:00 the next day."""

    @property
    def history_days(self) -> int:
        return calendar_days(8)

    def decide(self, bars: Bars) -> Plan:
        mean = ind.sma(bars.c, _MEAN)
        z = ind.zscore(bars.c, _MEAN)
        distance = np.abs(bars.c - mean)
        sideways = np.isin(classify(bars), (Regime.RANGING, Regime.LOW_VOLATILITY))
        last = 2 * 60 if self.hours == "ASIA" else 15 * 60
        active = sideways & (bars.ny_minute >= -5 * 60) & (bars.ny_minute <= last)
        return make_plan(
            bars,
            long=active & (z <= -self.z),
            short=active & (z >= self.z),
            stop=_STOP_DISTANCE * distance,
            hold_until=np.minimum(bars.close_time + _HOLD_MINUTES * MINUTE, until(bars, DAY_END)),
            exit_long=bars.c >= mean,
            exit_short=bars.c <= mean,
        )
