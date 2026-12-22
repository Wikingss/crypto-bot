"""Trend following on a pullback: join a strong day-long move after it paused at its average."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import indicators as ind
from desk.quant.bars import MINUTE, Bars
from desk.quant.regime import trend_strength
from desk.quant.strategies.common import DAY_END, LONDON_OPEN, calendar_days, make_plan, until
from desk.quant.strategy import Plan, Strategy

_MEAN = 20
_ATR = 56
_STOP_ATR = 2.0
_HOLD_MINUTES = 8 * 60


@dataclass(frozen=True)
class TrendPullback(Strategy):
    family: ClassVar[str] = "pullback"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15

    strength: float = 0.2
    """Efficiency ratio of the last day that counts as a trend."""
    reward: float = 0.0
    """Profit target in multiples of the stop; 0 is none, the position then runs until its time limit."""

    @property
    def history_days(self) -> int:
        return calendar_days(3)

    def decide(self, bars: Bars) -> Plan:
        trend = trend_strength(bars)
        mean = ind.sma(bars.c, _MEAN)
        dipped = ind.rolling_min(bars.l, 3) <= mean
        spiked = ind.rolling_max(bars.h, 3) >= mean
        up = (bars.c > mean) & (bars.c > ind.previous_high(bars.h, 1))
        down = (bars.c < mean) & (bars.c < ind.previous_low(bars.l, 1))
        active = (bars.ldn_minute > LONDON_OPEN) & (bars.ny_minute <= 14 * 60)
        stop = _STOP_ATR * ind.atr(bars.h, bars.l, bars.c, _ATR)
        return make_plan(
            bars,
            long=active & (trend >= self.strength) & dipped & up,
            short=active & (trend <= -self.strength) & spiked & down,
            stop=stop,
            hold_until=np.minimum(bars.close_time + _HOLD_MINUTES * MINUTE, until(bars, DAY_END)),
            target=self.reward * stop if self.reward > 0 else None,
        )
