"""Hourly trend without a profit target, cut to one day.

The rule comes from a public comparison of 24 popular gold rules over 22 years (ripbacktest.com, 2026),
in which hourly trend following was the family that lasted longest and every fixed target made it worse.
The original holds for about a day and also overnight. Here the position is closed before the rollover
and taken again in the evening while the averages still agree, so no swap is paid.

`DRIFT` allows only the direction of the last 120 trading days, after Moskowitz, Ooi & Pedersen (2012),
"Time Series Momentum".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from desk.quant import indicators as ind
from desk.quant.bars import Bars, Ints
from desk.quant.strategies.common import DAY_END, calendar_days, make_plan, until
from desk.quant.strategy import Plan, Strategy

_FAST, _SLOW, _ATR, _STOP_ATR = 9, 20, 14, 1.5
_DRIFT_DAYS = 120
#: Entries begin at 20:00 New York, two hours after the reopening, when the spread has calmed down.
_FROM = -4 * 60
_TO = 14 * 60


@dataclass(frozen=True)
class HourlyTrend(Strategy):
    family: ClassVar[str] = "trend"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 60

    allow: str = "BOTH"
    """BOTH, LONG, or DRIFT: only with the move of the last 120 trading days."""

    def __post_init__(self) -> None:
        if self.allow not in ("BOTH", "LONG", "DRIFT"):
            raise ValueError(f"nieznany kierunek: {self.allow}")

    @property
    def history_days(self) -> int:
        return calendar_days(_DRIFT_DAYS + 2)

    def decide(self, bars: Bars) -> Plan:
        gap = ind.sma(bars.c, _FAST) - ind.sma(bars.c, _SLOW)
        state = np.where(gap > 0, 1, 0) - np.where(gap < 0, 1, 0)
        entries = (bars.ny_minute >= _FROM) & (bars.ny_minute <= _TO)
        # one entry per direction and run: a stopped trade is not repeated before the averages cross
        # again or the next day begins
        fresh = np.ones(len(bars), dtype=bool)
        if len(bars) > 1:
            fresh[1:] = (state[1:] != state[:-1]) | ~entries[:-1] | (bars.day[1:] != bars.day[:-1])
        long, short = entries & fresh & (state == 1), entries & fresh & (state == -1)
        if self.allow == "LONG":
            short = np.zeros(len(bars), dtype=bool)
        elif self.allow == "DRIFT":
            drift = _drift(bars)
            long, short = long & (drift > 0), short & (drift < 0)
        return make_plan(
            bars,
            long=long,
            short=short,
            stop=_STOP_ATR * ind.atr(bars.h, bars.l, bars.c, _ATR),
            hold_until=until(bars, DAY_END),
            exit_long=state < 0,
            exit_short=state > 0,
        )


def _drift(bars: Bars) -> Ints:
    """Sign of the move from the last close of the day 120 trading days before yesterday to yesterday's."""
    last = np.ones(len(bars), dtype=bool)
    last[:-1] = bars.day[1:] != bars.day[:-1]
    closes = bars.c[last]
    move = np.full(closes.size, np.nan)
    if closes.size > _DRIFT_DAYS + 1:
        move[_DRIFT_DAYS + 1 :] = closes[_DRIFT_DAYS:-1] - closes[: -_DRIFT_DAYS - 1]
    _, row = np.unique(bars.day, return_inverse=True)
    sign = np.nan_to_num(np.sign(move[row]))
    return np.asarray(sign, dtype=np.int64)
