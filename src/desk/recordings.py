"""Recorded prices that can be played to the whole desk, and what has to be known about them beforehand.

There are two sources: the files of HistData, on which the study was made, and the broker's own bars, which
the collector stores. Their prices differ, so a replay takes all of its markets from one of them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from desk.broker.replay import ReplayClock, ReplayMarket
from desk.data.barstore import BROKER, BarStore
from desk.history import Tape
from desk.markets import MARKETS
from desk.performance import opening
from desk.registry import Entry

#: In the order in which they are tried. An empty feed stands for the lab's own one of every market.
_SOURCES = {"": "HistData", BROKER: "broker"}
_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Recording:
    feed: str
    """`BROKER`, or empty: every market from the feed of the lab."""
    sessions: tuple[date, ...]
    markets: tuple[str, ...]
    remarks: tuple[str, ...]
    """What it cannot show, in the words of the owner."""


def find(store: BarStore, entries: Sequence[Entry], sessions: Sequence[date]) -> Recording:
    """The first source that can show these sessions. A `ValueError` says what each of them lacks."""
    if not entries:
        raise ValueError("nie ma czego odtwarzac: brakuje wynikow badania albo zadna strategia nie przeszla")
    lacks = []
    for feed, source in _SOURCES.items():
        try:
            return _examine(store, feed, entries, sessions)
        except ValueError as exc:
            lacks.append(f"{source}: {exc}")
    raise ValueError(f"tych dni nie da sie odtworzyc. {'; '.join(lacks)}")


def describe(recording: Recording) -> str:
    """What will be played, for the owner. The first line says whose prices these are."""
    whose = "brokera, zapisane przez ten system" if recording.feed else "z HistData, jak w badaniu"
    first, last = recording.sessions[0], recording.sessions[-1]
    lines = [
        f"Odtwarzam notowania {whose}: sesje od {first:%d.%m.%Y} do {last:%d.%m.%Y},"
        f" rynki {', '.join(recording.markets)}.",
        "Warunki kontraktow sa z badania, a nie od brokera, wiec wielkosci pozycji moga byc inne.",
        *recording.remarks,
    ]
    return "\n".join(lines)


def _examine(store: BarStore, feed: str, entries: Sequence[Entry], sessions: Sequence[date]) -> Recording:
    feeds = {u.symbol: feed or MARKETS[u.symbol].feed for e in entries for u in e.trial.units}
    months = sorted(month for market, of in feeds.items() for month in store.months(of, market))
    if not months:
        raise ValueError("nie ma danych rynkow w data/bars")
    days = {market: _recorded(store, of, market, sessions) for market, of in feeds.items()}
    # a day without recorded prices would look like a day without a trade
    if gone := [day for day in sessions if not any(day in found for found in days.values())]:
        raise ValueError(f"brak notowan z {gone[0]}, sa miesiace od {months[0]} do {months[-1]}")
    markets = tuple(market for market, found in days.items() if found)
    past = ReplayMarket(store, ReplayClock(opening(sessions[0])), markets, sessions[-1], feed)
    remarks = _late(past, entries, sessions)
    if silent := [market for market in feeds if market not in markets]:
        remarks.append(f"Bez notowan w tych dniach, a wiec i bez transakcji: {', '.join(silent)}.")
    return Recording(feed, tuple(sessions), markets, tuple(remarks))


def _recorded(store: BarStore, feed: str, market: str, sessions: Sequence[date]) -> set[date]:
    """Those of the sessions in which this market has prices."""
    times = store.load(feed, market, opening(sessions[0]), opening(sessions[-1] + _DAY))["t"]
    return {d for d in sessions if times.is_between(opening(d), opening(d + _DAY), closed="left").any()}


def _late(past: ReplayMarket, entries: Sequence[Entry], sessions: Sequence[date]) -> list[str]:
    """Which strategies look back further than the recording goes. The trader will leave them unasked."""
    begin, idle = opening(sessions[0]), True
    late: dict[tuple[str, int, date | None], list[str]] = {}
    for name, unit in ((e.id, u) for e in entries for u in e.trial.units if u.symbol in past.symbols()):
        days = unit.strategy.history_days
        tape = Tape(past, unit.symbol, unit.symbol, days=days)
        tape.refresh(begin)
        since = next((d for d in sessions if tape.covers(days, opening(d + _DAY))), None)
        idle = idle and since is None
        if not tape.covers(days, begin):
            late.setdefault((name, days, since), []).append(unit.symbol)
    remarks = []
    for (name, days, since), markets in late.items():
        what = f"decyduje dopiero od sesji {since:%d.%m.%Y}" if since else "w tych dniach nie decyduje"
        where = ", ".join(markets)
        remarks.append(f"{name} potrzebuje {days} dni wczesniejszych notowan, wiec na {where} {what}.")
    if idle:
        raise ValueError(f"za malo wczesniejszych notowan. {' '.join(remarks)}")
    return remarks
