"""Strategy families. Each is one module, independent of the others, with few parameters.

`catalogue` lists every configuration the lab is allowed to test. It was fixed before any result was
seen; adding to it raises the number of trials and with it the bar that all of them must clear. Which
market gets which configuration is written down in `desk.lab.universe`.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import product
from typing import Any

from desk.quant.strategies.breakout import SessionBreakout
from desk.quant.strategies.fade import RangeFade
from desk.quant.strategies.fix import LondonFix
from desk.quant.strategies.hours import HourOfDay
from desk.quant.strategies.late import LateMomentum
from desk.quant.strategies.noise import NoiseMomentum
from desk.quant.strategies.pullback import TrendPullback
from desk.quant.strategies.trend import HourlyTrend
from desk.quant.strategy import Strategy

FAMILIES: dict[str, type[Strategy]] = {
    c.family: c
    for c in (
        NoiseMomentum,
        SessionBreakout,
        TrendPullback,
        RangeFade,
        HourOfDay,
        LateMomentum,
        LondonFix,
        HourlyTrend,
    )
}


def build(family: str, params: Mapping[str, Any]) -> Strategy:
    if family not in FAMILIES:
        raise ValueError(f"nieznana rodzina strategii: {family}")
    try:
        return FAMILIES[family](**params)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"niepoprawny parametr strategii {family}: {exc}") from exc


def catalogue() -> list[Strategy]:
    return [
        *(NoiseMomentum(anchor=a, band=b) for a, b in product(("LDN", "NY"), (1.0, 1.5))),
        *(SessionBreakout(session=s, squeeze=q) for s, q in product(("LDN", "NY"), (1.0, 0.5))),
        *(TrendPullback(strength=s, reward=r) for s, r in product((0.2, 0.3), (0.0, 2.0))),
        *(RangeFade(z=z, hours=h) for z, h in product((2.0, 2.5), ("ASIA", "ALL"))),
        *(HourOfDay(lookback=n, t_min=t) for n, t in product((60, 120), (2.0, 3.0))),
        *(LateMomentum(close=c, threshold=t) for c, t in product((690, 810, 900, 960), (0.0, 0.3))),
        *(LondonFix(phase=p, usd=u) for p, u in product(("before", "after"), (1, -1))),
        *(HourlyTrend(allow=a) for a in ("BOTH", "LONG", "DRIFT")),
    ]
