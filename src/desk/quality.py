"""Are the stored quotes of a session complete and believable?

The yardstick is each market itself: what its last ordinary sessions had. Days on which the markets close
early have none, so nothing is said about them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

import polars as pl

from desk.clock import short_days
from desk.data.barstore import BROKER, BarStore
from desk.markets import MARKETS
from desk.performance import opening, sessions

#: Below this share of the usual minutes something lacks. From 2024 to 2026 the quietest session without a
#: hole had 88.2%, and 28 of 29 holes of three hours or more left less than this.
SHORT = 0.88
#: Sessions that say what is usual, and the fewest of them that can.
_BEFORE, _FEWEST = 20, 10
#: A price is wrong when it lies so many usual minute ranges away from the minutes on both sides of it. From
#: 2024 to 2026 no real move that was back within a minute had more than 56, in the traded markets 29.
_WILD = 60
#: The minutes on both sides may be so far away. A quiet market has none for a while.
_BESIDE = timedelta(minutes=5)
_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Spike:
    """One minute whose prices are far from those before and after it."""

    market: str
    time: datetime
    size: float
    """How far, as a share of the price; negative when it lies below."""


def shares(store: BarStore, day: date, markets: Iterable[str] = MARKETS) -> dict[str, float]:
    """The broker's stored minutes of a session that is over, as a share of their usual number, by market.

    Without the markets that have too few sessions to compare with, and empty for a shortened session.
    """
    found = {}
    for market in markets:
        if known := _sessions(store, market, day):
            *before, now = (bars.height for bars in known)
            found[market] = now / median(before)
    return found


def holes(shares: Mapping[str, float]) -> str:
    """The markets that lack more minutes than a quiet day does, or nothing."""
    short = [f"{market} {share:.0%}" for market, share in shares.items() if share < SHORT]
    return f"{', '.join(short)} zwyklej liczby minut" if short else ""


def describe(store: BarStore, day: date) -> str:
    """One line about the stored quotes of a session that is over. Empty when nobody knows what is usual."""
    line = "Notowania z tej sesji"
    try:
        found = shares(store, day)
    except (OSError, pl.exceptions.PolarsError, pl.exceptions.PanicException):
        return f"{line}: nie moge ich odczytac"
    if not found:
        return ""
    if text := holes(found):
        return f"{line} NIEPELNE: {text}"
    least = min(found, key=lambda market: found[market])
    return f"{line}: komplet (najmniej ma {least}, {found[least]:.0%} zwyklej liczby minut)"


def spikes(store: BarStore, day: date, markets: Iterable[str] = MARKETS) -> list[Spike]:
    """Wrong prices in a session that is over: far away for one minute, and back in the next."""
    t, high, low, ask = (pl.col(name) for name in ("t", "bh", "bl", "al"))
    up = high - pl.max_horizontal(high.shift(1), high.shift(-1))
    # when the spread widens, the bid falls alone, and that is no wrong price
    down = pl.min_horizontal(ask.shift(1), ask.shift(-1)) - ask
    beside = (t.diff() <= _BESIDE) & (t.diff(-1) >= -_BESIDE)
    found = []
    for market in markets:
        if known := _sessions(store, market, day):
            *before, now = known
            limit = _WILD * pl.concat(before).select((high - low).median()).item()
            wild = now.select("t", beside=beside, up=up, down=down, price=pl.col("bc").shift(1)).filter(
                "beside", pl.max_horizontal("up", "down") > limit, limit > 0
            )
            for r in wild.iter_rows(named=True):
                size = r["up"] if r["up"] > r["down"] else -r["down"]
                found.append(Spike(market, r["t"], size / r["price"]))
    return found


def _sessions(store: BarStore, market: str, day: date) -> list[pl.DataFrame]:
    """The bars of the ordinary sessions before this one that have any, and then its own."""
    # so many days hold enough ordinary sessions, also those from Thanksgiving to New Year
    days = [d for d in sessions(day - 45 * _DAY, day) if d not in short_days(d.year)]
    if days[-1:] != [day]:
        return []
    days = days[-_BEFORE - 1 :]
    bars = store.load(BROKER, market, opening(days[0]), opening(day + _DAY))
    parts = [bars.filter(pl.col("t").is_between(opening(d), opening(d + _DAY), closed="left")) for d in days]
    known = [part for part in parts[:-1] if part.height]
    return [*known, parts[-1]] if len(known) >= _FEWEST else []
