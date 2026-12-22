"""Recorded prices served as if they were live, with a clock of their own.

Used to show the desk at work without a broker, and by the test that compares the desk with the lab.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import numpy as np
import polars as pl

from desk.broker.base import BrokerError
from desk.data.barstore import BarStore
from desk.domain import Quote, Side, SymbolSpec, Terminal
from desk.lab.accounts import spec_for
from desk.markets import MARKETS
from desk.quant.bars import from_micros, to_micros

#: Enough for the longest memory of any strategy.
HISTORY = timedelta(days=400)
_MINUTE = timedelta(minutes=1)
#: Margin of gold at a European broker; currencies need less.
_MARGIN = 0.05


class ReplayClock:
    """Time that passes only while somebody waits. `speed` 60 plays an hour in a minute, 0 does not wait."""

    def __init__(self, start: datetime, speed: float = 0.0) -> None:
        self._now, self._speed = start, speed

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
        if self._speed > 0:
            time.sleep(seconds / self._speed)


class ReplayMarket:
    """The lab's markets under the lab's names. Nothing later than the clock is ever shown."""

    def __init__(
        self, store: BarStore, clock: ReplayClock, symbols: Sequence[str], last: date, feed: str = ""
    ) -> None:
        """`feed` is where all prices come from; without it every market has those of the lab."""
        self._clock, self._symbols = clock, list(symbols)
        start = clock.now() - HISTORY
        end = datetime.combine(last, datetime.min.time(), UTC) + timedelta(days=2)
        # the value of a point in the yen crosses depends on the dollar's price in yen
        wanted = {*symbols, "USDJPY"} if any(s.endswith("JPY") for s in symbols) else set(symbols)
        self._bars = {s: store.load(feed or MARKETS[s].feed, s, start, end) for s in wanted}
        self._starts = {s: b["t"].cast(pl.Int64).to_numpy() for s, b in self._bars.items()}

    def connect(self) -> None:
        """There is nothing to connect to."""

    def close(self) -> None:
        """There is nothing to close."""

    def terminal(self) -> Terminal:
        return Terminal(connected=True, trade_allowed=True, build=0, ping_ms=0.0)

    def symbols(self) -> list[str]:
        return self._symbols

    def quote(self, symbol: str) -> Quote:
        """The opening price for as long as its minute lasts, afterwards the last price."""
        now, starts = self._clock.now(), self._starts.get(symbol, np.empty(0, dtype=np.int64))
        row = int(np.searchsorted(starts, to_micros(now), side="right")) - 1
        if row < 0:
            raise BrokerError(f"{symbol}: brak notowan w nagraniu")
        end = from_micros(int(starts[row])) + _MINUTE
        bid, ask, made = ("bo", "ao", now) if now < end else ("bc", "ac", end)
        bars = self._bars[symbol]
        return Quote(symbol, bars[bid][row], bars[ask][row], made)

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        finished = to_micros(self._clock.now() - _MINUTE)
        starts = self._starts[symbol]
        first = int(np.searchsorted(starts, to_micros(start)))
        after = min(
            int(np.searchsorted(starts, to_micros(end))),
            int(np.searchsorted(starts, finished, side="right")),
        )
        return self._bars[symbol].slice(first, max(0, after - first))

    def spec(self, symbol: str) -> SymbolSpec:
        """Contract terms of the lab, with the smallest gold contract found at a broker."""
        yen = self.quote("USDJPY").bid if symbol.endswith("JPY") else None
        return spec_for(symbol, self.quote(symbol).bid, "0.01 oz", yen=yen)

    def loss(self, symbol: str, side: Side, volume: float, entry: float, stop: float) -> float:
        if (entry - stop) * side <= 0:
            raise BrokerError(f"{symbol}: cena {stop} nie przynosi straty przy wejsciu po {entry}")
        return self.spec(symbol).loss_per_lot(abs(entry - stop)) * volume

    def margin(self, symbol: str, side: Side, volume: float, price: float) -> float:
        return self.spec(symbol).loss_per_lot(price) * volume * _MARGIN
