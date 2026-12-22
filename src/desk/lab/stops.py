"""What the study tells about brokers: `research/stops.json`, read by the doctor.

A signal can be followed when its stop is close enough for the smallest position of the broker. Stops grow
and shrink with the daily range of their market, so they are kept in units of it: times the range of today
they say which share of the signals fits now.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Annotated

import numpy as np
import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from desk.data.barstore import BarStore
from desk.data.histdata import measure_spread
from desk.lab.report import LabReport
from desk.lab.study import Period, Study, prices
from desk.quant.bars import resample
from desk.quant.daily import average_range
from desk.quant.strategies.common import RANGE_DAYS, calendar_days

#: So many numbers describe the stops of one strategy: every twentieth of them, from closest to widest.
STEPS = 21


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Signals(_Part):
    """One strategy on one market in the sealed period."""

    trial: str
    symbol: str
    monthly: float
    """Signals in an average month."""
    stops: list[float]
    """Quantiles of their stops, in average daily ranges. Empty when there was no signal."""

    def share(self, reach: float) -> float:
        """How many of the signals have their stop within so many average daily ranges."""
        if not self.stops:
            return 0.0
        return float(np.interp(reach, self.stops, np.linspace(0, 1, len(self.stops))))


class Stops(_Part):
    code: str
    """Fingerprint of the strategies, as in the study."""
    start: date
    end: date
    signals: list[Signals]
    spreads: dict[str, Annotated[list[float], Field(min_length=24, max_length=24)]]
    """Typical spread that the study paid in every market, in basis points of the price, for each hour of
    the day in New York (0-23)."""


def load(path: Path, study: LabReport) -> Stops | None:
    """The file that belongs to this study. None when it is missing, damaged or made for another one."""
    try:
        found = Stops.model_validate_json(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    admitted = set(_admitted(study))
    fits = (
        found.code == study.code
        and {(s.trial, s.symbol) for s in found.signals} == admitted
        and set(found.spreads) == {symbol for _, symbol in admitted}
    )
    return found if fits else None


def measure(store: BarStore, study: LabReport, sealed: Study) -> Stops:
    """Look up the stored trades of the sealed period. Nothing is tried and nothing is chosen here."""
    period = Period(*(date.fromordinal(int(sealed.days[i])) for i in (0, -1)))
    months = ((period.end - period.start).days + 1) / 365.25 * 12
    ranges, spreads = {}, {}
    for symbol in dict.fromkeys(symbol for _, symbol in _admitted(study)):
        ranges[symbol], spreads[symbol] = _market(store, symbol, period)
    signals = []
    for trial, symbol in _admitted(study):
        trades = sealed.trades.filter(pl.col("trial") == trial, pl.col("symbol") == symbol)
        far = trades["stop"].to_numpy() / np.array([ranges[symbol][day] for day in trades["day"]])
        steps = np.quantile(far, np.linspace(0, 1, STEPS)).round(4).tolist() if far.size else []
        found = Signals(trial=trial, symbol=symbol, monthly=round(far.size / months, 3), stops=steps)
        signals.append(found)
    return Stops(code=study.code, start=period.start, end=period.end, signals=signals, spreads=spreads)


def _admitted(study: LabReport) -> list[tuple[str, str]]:
    """Every strategy that may trade, with each of its markets."""
    return [(t.id, symbol) for t in study.trials if t.verdict != "REJECTED" for symbol in t.symbols]


def _market(store: BarStore, symbol: str, period: Period) -> tuple[dict[int, float], list[float]]:
    """The average daily range as it was known on every day, and the typical spread of every hour."""
    # today and the oldest day, of which the window may hold only a part, do not count for the average
    m1 = prices(store, symbol, period, warm_up=calendar_days(RANGE_DAYS + 2))
    bars = resample(m1, symbol, 60)
    ranges = dict(zip(bars.day.tolist(), average_range(bars, RANGE_DAYS).tolist(), strict=True))
    paid = m1.filter(pl.col("t") >= datetime.combine(period.start, time(), UTC))
    quotes = paid.select("t", pl.col("bo").alias("bid"), (pl.col("bo") + pl.col("sp")).alias("ask"))
    return ranges, [round(bp, 4) for bp in measure_spread([quotes]).bp]
