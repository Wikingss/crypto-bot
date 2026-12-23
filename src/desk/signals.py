"""What the strategies want, asked once after every finished signal bar.

The questions are the lab's: the same bars, the same `decide`, the same quiet windows around releases.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np

from desk.broker.base import BrokerError
from desk.domain import Quote, Side, Signal
from desk.gate import QUOTE_AGE, SIGNAL_AGE
from desk.history import Tape
from desk.lab.universe import Unit
from desk.quant.bars import Bars, Ints, from_micros, to_micros
from desk.quant.regime import Regime, classify
from desk.quant.strategy import Plan
from desk.registry import Entry
from desk.releases import Window, avoid

#: The terminal gets this long to finish the last minute of a bar.
_SETTLING = timedelta(seconds=1)
#: A quote after the end of a bar proves that nothing is missing in it. In a quiet market none may come
#: for a while, so after this time a recent quote from before the end is enough.
_PATIENCE = timedelta(seconds=5)


@dataclass(frozen=True, eq=False)
class Opinion:
    """What one strategy said about one market after its last bar."""

    entry: Entry
    market: str
    bar_close: datetime
    signal: Signal | None
    """Something to open. The bar can have been heard late, which is for the gate to judge."""
    error: str = ""
    """A mistake in the program. The strategy cannot be trusted until somebody has looked at it."""
    _exits: Mapping[Side, Ints] = field(default_factory=dict)
    """Ends of the bars that told positions on this side to close."""

    def leaves(self, side: Side, opened: datetime) -> bool:
        """Has a bar since the opening told positions on this side to close?"""
        return side in self._exits and bool((self._exits[side] > to_micros(opened)).any())


class Signals:
    def __init__(self, tapes: Mapping[str, Tape], quiet: Sequence[Window]) -> None:
        self._tapes, self._quiet = tapes, quiet
        self._heard: dict[tuple[str, str], datetime] = {}
        self.troubles: dict[str, str] = {}
        """Markets whose prices the broker did not give when somebody asked, and why."""
        self.unheard: set[tuple[str, str]] = set()
        """Strategies and markets whose bar has only just ended, so that it cannot be judged yet."""

    def listen(
        self, entries: Iterable[Entry], quotes: Mapping[str, Quote | None], now: datetime
    ) -> list[Opinion]:
        """Opinions about all bars that have ended since the last call."""
        found, fresh = [], set()
        self.unheard = set()
        for entry in entries:
            for unit in entry.trial.units:
                key, end = (entry.id, unit.symbol), _last_end(now, unit.strategy.minutes)
                tape = self._tapes.get(unit.symbol)
                if tape is None or self._heard.get(key) == end:
                    continue
                if now - end <= QUOTE_AGE:
                    self.unheard.add(key)
                if not _finished(end, quotes.get(unit.symbol), now):
                    continue
                if unit.symbol not in fresh:
                    try:
                        tape.refresh(now)
                    except BrokerError as exc:  # asked again in a second
                        self.troubles[unit.symbol] = str(exc)
                        continue
                    fresh.add(unit.symbol)
                    self.troubles.pop(unit.symbol, None)
                self._heard[key] = end
                self.unheard.discard(key)
                if tape.covers(unit.strategy.history_days, now):
                    found.append(self._ask(entry, unit, tape, end, now))
        return found

    def lacking(self, entries: Iterable[Entry], unread: Collection[str], now: datetime) -> dict[str, str]:
        """Markets in which one of these strategies cannot be asked for want of history, and why.

        `unread` are those whose history is still being loaded.
        """
        found, needed = dict[str, str](), dict[str, int]()
        for entry in entries:
            for unit in entry.trial.units:
                market, days = unit.symbol, unit.strategy.history_days
                tape = self._tapes.get(market)
                if tape is None and market in unread:
                    found[market] = self.troubles.get(market, "wczytywanie historii")
                elif tape is not None and not tape.covers(days, now) and days > needed.get(market, 0):
                    needed[market] = days
                    found[market] = f"za malo historii, {entry.id} potrzebuje {days} dni"
        return found

    def able(self, entries: Iterable[Entry], now: datetime) -> bool:
        """Is there a strategy among these that can be asked, in at least one of its markets?"""
        units = [unit for entry in entries for unit in entry.trial.units if unit.symbol in self._tapes]
        return any(self._tapes[u.symbol].covers(u.strategy.history_days, now) for u in units)

    def _ask(self, entry: Entry, unit: Unit, tape: Tape, end: datetime, now: datetime) -> Opinion:
        try:
            bars = tape.bars(unit.strategy.minutes, now)
            plan = avoid(bars, unit.strategy.decide(bars), self._quiet)
            current = len(bars) > 0 and int(bars.close_time[-1]) == to_micros(end)
            usable = current and entry.status != "SUSPENDED"
            signal = _signal(entry, tape, bars, plan, end) if usable and plan.side[-1] else None
        except Exception as exc:  # noqa: BLE001 - one broken strategy must not take the others with it
            return Opinion(entry, unit.symbol, end, None, f"{type(exc).__name__}: {exc}")
        exits = {Side.LONG: bars.close_time[plan.exit_long], Side.SHORT: bars.close_time[plan.exit_short]}
        return Opinion(entry, unit.symbol, end, signal, "", exits)


def _signal(entry: Entry, tape: Tape, bars: Bars, plan: Plan, end: datetime) -> Signal:
    target = float(plan.target[-1])
    return Signal(
        strategy_id=entry.id,
        fingerprint=entry.fingerprint,
        symbol=tape.symbol,
        side=Side(int(plan.side[-1])),
        bar_close=end,
        stop_distance=float(plan.stop[-1]),
        target_distance=None if np.isnan(target) else target,
        hold_until=from_micros(int(plan.hold_until[-1])),
        context={
            "close": float(bars.c[-1]),
            "spread": float(bars.spread[-1]),
            "regime": Regime(int(classify(bars)[-1])).name,
        },
    )


def _last_end(now: datetime, minutes: int) -> datetime:
    length = minutes * 60
    return datetime.fromtimestamp(now.timestamp() // length * length, UTC)


def _finished(end: datetime, quote: Quote | None, now: datetime) -> bool:
    """Is everything known that belongs to the bar? After a minute it no longer matters."""
    waited = now - end
    if waited > SIGNAL_AGE:
        return True
    if quote is None or waited < _SETTLING:
        return False
    return quote.time >= end or (waited >= _PATIENCE and quote.age(now) <= QUOTE_AGE)
