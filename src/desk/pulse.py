"""Do the prices of a market still come, and are they fresh when they come?

Without fresh prices the gate refuses every order. That is right, but the owner has to hear of it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from desk.domain import Quote
from desk.gate import QUOTE_AGE

#: No new price for so long is unusual while a market is awake.
_SILENCE = timedelta(minutes=5)
#: When the desk has not looked for longer than this, a price may have become old in the meantime.
_GLANCE = timedelta(seconds=5)
#: So many late prices one after another are no chance, as the first after a lost connection may be.
_ENOUGH = 3


class Pulse:
    """What the prices of one market are like, from one look to the next."""

    def __init__(self) -> None:
        self.trouble = ""
        self._price: datetime | None = None
        """The broker's time of the last price."""
        self._came: datetime | None = None
        """When it was seen for the first time."""
        self._looked: datetime | None = None
        self._late = 0
        self._since: datetime | None = None

    def look(self, quote: Quote | None, now: datetime, awake: Callable[[datetime], bool]) -> None:
        """`awake`: has this market usually been open for a while at that time? Asked only in silence."""
        self._came = self._came or now
        if quote is not None and quote.time != self._price:
            self._price, self._came, age = quote.time, now, quote.age(now)
            if age <= QUOTE_AGE:
                self._late = 0
            elif self._looked is not None and now - self._looked <= _GLANCE:
                self._late += 1
        self._looked, silence = now, now - self._came
        self.trouble = ""
        if silence > _SILENCE and awake(now):
            self.trouble = f"brak nowych notowan od {silence.total_seconds() / 60:.0f} min"
        elif quote is not None and self._late >= _ENOUGH:
            late = (self._came - quote.time).total_seconds()
            self.trouble = f"notowania przychodza juz stare, sprzed {late:.0f} s: zegar tego komputera sie"
            self.trouble += " spieszy albo zegar brokera spoznia"
        self._since = (self._since or now) if self.trouble else None

    def lasts(self, now: datetime) -> timedelta:
        """How long has it been like that?"""
        return now - self._since if self._since else timedelta(0)
