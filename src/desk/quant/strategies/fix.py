"""The dollar around the London fix: it tends to rise before 16:00 London and to fall afterwards.

After Krohn, Mueller & Whelan (2024), "Foreign Exchange Fixings and Returns Around the Clock".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import daily
from desk.quant.bars import MINUTE, Bars
from desk.quant.strategies.common import DAY_END, LONDON_FIX, RANGE_DAYS, calendar_days, make_plan, until
from desk.quant.strategy import Plan, Strategy

_BEFORE_MINUTES = 180
_STOP_ADR = 0.4


@dataclass(frozen=True)
class LondonFix(Strategy):
    family: ClassVar[str] = "fix"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 30

    phase: str = "before"
    usd: int = -1
    """1 when the price rises with the dollar (USDJPY), -1 when it falls (EURUSD, gold)."""

    @property
    def history_days(self) -> int:
        return calendar_days(RANGE_DAYS + 1)

    def decide(self, bars: Bars) -> Plan:
        before = self.phase == "before"
        now = bars.ldn_minute == (LONDON_FIX - _BEFORE_MINUTES if before else LONDON_FIX)
        side = self.usd if before else -self.usd
        ends = bars.close_time + _BEFORE_MINUTES * MINUTE if before else until(bars, DAY_END)
        return make_plan(
            bars,
            long=now & (side > 0),
            short=now & (side < 0),
            stop=_STOP_ADR * daily.average_range(bars, RANGE_DAYS),
            hold_until=np.asarray(ends, dtype=np.int64),
        )
