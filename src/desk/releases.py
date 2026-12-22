"""The scheduled US releases that move every market, and the windows in which the desk stays out.

`releases.csv` holds New York dates and times of the jobs report (NFP), consumer prices (CPI) and the
Fed's rate decision (FOMC). Sources, read on 2026-12-22: the BLS archives and schedules
(bls.gov/bls/news-release/empsit.htm, .../cpi.htm, bls.gov/schedule/news_release/) and the Fed's
calendars (federalreserve.gov/monetarypolicy/fomccalendars.htm, .../fomchistorical2009.htm to 2020).
Only meetings that were known in advance are listed. FOMC dates of 2027 are tentative until the
meeting before confirms them. The past dates were checked against the size of gold's minute moves.

The lab and the live desk call the same `avoid`, so both skip the same trades.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from importlib.resources import files

import numpy as np

from desk.clock import NEW_YORK
from desk.quant.bars import Bars, to_micros
from desk.quant.strategy import Plan

#: No entries from this long before a release ...
QUIET_BEFORE = timedelta(minutes=60)
#: ... and nothing is held through it: a stop does not hold when the price jumps over it.
FLAT_BEFORE = timedelta(minutes=10)
#: Trading resumes this long after; the Fed's press conference begins half an hour after the decision.
QUIET_AFTER = {"NFP": timedelta(minutes=30), "CPI": timedelta(minutes=30), "FOMC": timedelta(minutes=90)}
#: A calendar without a release this far ahead is incomplete. The Fed meets every six or seven weeks.
HORIZON = {"NFP": timedelta(days=40), "CPI": timedelta(days=40), "FOMC": timedelta(days=60)}


@dataclass(frozen=True, slots=True)
class Release:
    time: datetime
    kind: str


@dataclass(frozen=True, slots=True)
class Window:
    start: datetime
    flat: datetime
    """Positions opened before `start` are closed by then."""
    stop: datetime
    reason: str


@lru_cache(maxsize=1)
def official() -> tuple[Release, ...]:
    """Every listed release in UTC, oldest first."""
    rows = files("desk").joinpath("releases.csv").read_text("utf-8").split()[1:]
    found = []
    for row in rows:
        day, clock, kind = row.split(",")
        local = datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), NEW_YORK)
        found.append(Release(local.astimezone(UTC), kind))
    return tuple(sorted(found, key=lambda r: (r.time, r.kind)))


def windows(releases: Iterable[Release]) -> list[Window]:
    return [
        Window(r.time - QUIET_BEFORE, r.time - FLAT_BEFORE, r.time + QUIET_AFTER[r.kind], r.kind)
        for r in releases
    ]


def missing(releases: Iterable[Release], now: datetime) -> list[str]:
    """What an incomplete calendar lacks; without these dates nothing may be opened."""
    known = list(releases)
    return [
        f"{kind} w ciagu {ahead.days} dni"
        for kind, ahead in HORIZON.items()
        if not any(r.kind == kind and now <= r.time <= now + ahead for r in known)
    ]


def avoid(bars: Bars, plan: Plan, quiet: Sequence[Window]) -> Plan:
    """Remove entries inside the windows and close earlier positions before the release."""
    if not quiet or not len(bars):
        return plan
    ordered = sorted(quiet, key=lambda w: w.start)
    start, flat, stop = (
        np.array([to_micros(getattr(w, name)) for w in ordered], dtype=np.int64)
        for name in ("start", "flat", "stop")
    )
    now = bars.close_time
    # windows can overlap (a release on the day of a Fed decision), so the latest end so far decides
    begun = np.searchsorted(start, now, side="right")
    ends = np.concatenate(([np.iinfo(np.int64).min], np.maximum.accumulate(stop)))
    inside = now < ends[begun]
    following = np.append(flat, np.iinfo(np.int64).max)[begun]
    return Plan(
        side=np.where(inside, 0, plan.side),
        stop=plan.stop,
        target=plan.target,
        hold_until=np.minimum(plan.hold_until, following),
        exit_long=plan.exit_long,
        exit_short=plan.exit_short,
    )
