"""Trading calendar and the broker's server clock.

Two facts drive this module. The market day of gold, FX and index CFDs rolls at 17:00 New York,
which moves between 21:00 and 22:00 UTC with daylight saving. And MetaTrader reports times as if
the broker's local time were UTC, so every timestamp must be converted before it is stored.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from types import MappingProxyType
from typing import Protocol
from zoneinfo import ZoneInfo

import numpy as np
import numpy.typing as npt
import polars as pl

NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")

ROLLOVER = time(17, 0)
REOPEN = time(18, 0)
#: Every position is closed by then: spreads widen and swaps are charged at the rollover.
FLAT_BY = time(16, 45)
#: On US holidays and half days the markets stop between 13:00 and 14:45, index CFDs first.
EARLY_FLAT_BY = time(12, 45)

MAX_CALIBRATION_ERROR = timedelta(seconds=120)

Seconds = npt.NDArray[np.float64]


class ClockError(RuntimeError):
    """The relation between broker time and UTC is unknown, so nothing may be traded on it."""


class Clock(Protocol):
    def now(self) -> datetime: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        import time as _time

        _time.sleep(seconds)


def trading_day(moment: datetime) -> date:
    """Market day of a moment; it starts at 17:00 New York on the previous evening."""
    return (moment.astimezone(NEW_YORK).replace(tzinfo=None) + timedelta(hours=7)).date()


def _monday(year: int, month: int, nth: int) -> date:
    """The nth Monday of a month; -1 is the last one."""
    if nth < 0:
        last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        return last - timedelta(days=last.weekday())
    first = date(year, month, 1)
    return first + timedelta(days=(7 - first.weekday()) % 7 + 7 * (nth - 1))


def _good_friday(year: int) -> date:
    """Two days before Easter Sunday (Gregorian computus, Meeus/Jones/Butcher)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    week = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * week) // 451
    month, day = divmod(h + week - 7 * m + 114, 31)
    return date(year, month, day + 1) - timedelta(days=2)


def _observed(day: date) -> date:
    return day + timedelta(days={5: -1, 6: 1}.get(day.weekday(), 0))


@lru_cache(maxsize=64)
def short_days(year: int) -> frozenset[date]:
    """US holidays and half days, on which futures and the CFDs that follow them end early or do not open."""
    thanksgiving = _monday(year, 11, 1) + timedelta(days=3)
    thanksgiving += timedelta(days=21 if thanksgiving.day <= 7 else 14)
    independence = date(year, 7, 4)
    days = {
        date(year, 1, 1),
        _monday(year, 1, 3),
        _monday(year, 2, 3),
        _good_friday(year),
        _monday(year, 5, -1),
        _observed(independence),
        _monday(year, 9, 1),
        thanksgiving,
        thanksgiving + timedelta(days=1),
        date(year, 12, 24),
        _observed(date(year, 12, 25)),
        date(year, 12, 31),
    }
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))
    if independence.weekday() in (1, 2, 3, 4):
        days.add(date(year, 7, 3))
    return frozenset(days)


def is_session(day: date) -> bool:
    """A weekday on which the markets open; on three holidays a year they stay shut."""
    shut = (day.month, day.day) in ((1, 1), (12, 25)) or day == _good_friday(day.year)
    return day.weekday() < 5 and not shut


def flat_deadline(day: date) -> datetime:
    """Moment by which every position of that trading day must be closed."""
    limit = EARLY_FLAT_BY if day in short_days(day.year) else FLAT_BY
    return datetime.combine(day, limit, NEW_YORK).astimezone(UTC)


def flat_deadlines(days: npt.NDArray[np.int64]) -> npt.NDArray[np.int64]:
    """`flat_deadline` for many day ordinals at once, in microseconds since 1970."""
    unique, where = np.unique(days, return_inverse=True)
    limits = [round(flat_deadline(date.fromordinal(int(d))).timestamp() * 1e6) for d in unique]
    return np.asarray(np.asarray(limits, dtype=np.int64)[where], dtype=np.int64)


def is_market_open(moment: datetime) -> bool:
    """Generic hours of spot gold: Sunday 18:00 to Friday 17:00 New York with a daily pause.

    The broker's own schedule can be narrower (holidays); quote freshness covers that.
    """
    local = moment.astimezone(NEW_YORK)
    weekday, now = local.weekday(), local.time()
    if weekday == 5:
        return False
    if weekday == 6:
        return now >= REOPEN
    if weekday == 4 and now >= ROLLOVER:
        return False
    return not ROLLOVER <= now < REOPEN


def server_offset(tick_epoch: float, now: datetime) -> timedelta:
    """How far the broker clock runs ahead of UTC, taken from a fresh quote."""
    raw = tick_epoch - now.timestamp()
    rounded = round(raw / 900) * 900
    if abs(raw - rounded) > MAX_CALIBRATION_ERROR.total_seconds():
        raise ClockError(
            f"nieaktualne notowanie, nie da sie ustalic czasu serwera (reszta {raw - rounded:.0f}s)"
        )
    return timedelta(seconds=rounded)


@dataclass(frozen=True)
class ServerZone:
    """A broker clock: wall time of `zone` moved by a constant number of hours."""

    name: str
    zone: str
    shift_hours: float = 0.0

    def to_utc(self, server: npt.ArrayLike) -> Seconds:
        wall = np.asarray(server, dtype=np.float64) - self.shift_hours * 3600
        return self._convert(wall, source=self.zone, target="UTC")

    def from_utc(self, utc: npt.ArrayLike) -> Seconds:
        wall = self._convert(np.asarray(utc, dtype=np.float64), source="UTC", target=self.zone)
        return wall + self.shift_hours * 3600

    @staticmethod
    def _convert(epoch: Seconds, *, source: str, target: str) -> Seconds:
        """Re-express wall-clock seconds of one zone as wall-clock seconds of another."""
        stamps = pl.Series((epoch * 1e6).round().astype(np.int64)).cast(pl.Datetime("us"))
        moved = (
            stamps.dt.replace_time_zone(source, ambiguous="earliest", non_existent="null")
            .dt.convert_time_zone(target)
            .dt.replace_time_zone(None)
        )
        seconds: Seconds = moved.cast(pl.Float64).to_numpy() / 1e6
        return seconds


def _zones() -> Mapping[str, ServerZone]:
    zones = [
        ServerZone("NY+7", "America/New_York", 7),  # by far the most common retail convention
        ServerZone("Europe/Athens", "Europe/Athens"),
        ServerZone("Europe/London", "Europe/London"),
        ServerZone("America/New_York", "America/New_York"),
        ServerZone("UTC", "UTC"),
        *(ServerZone(f"UTC{h:+d}", "UTC", h) for h in range(-12, 15) if h != 0),
    ]
    return MappingProxyType({z.name: z for z in zones})


SERVER_ZONES = _zones()


def detect_server_zone(server_times: npt.ArrayLike, *, tolerance: float = 0.002) -> ServerZone:
    """Find the clock rule that keeps gold silent during its 17:00-18:00 New York pause.

    Needs bar times of an instrument with a daily pause, ideally covering a whole year: during a
    few weeks in March and autumn US and European clocks disagree, which tells the rules apart.
    """
    server = np.asarray(server_times, dtype=np.float64)
    if server.size == 0:
        raise ClockError("brak notowan do rozpoznania strefy czasowej serwera")
    scores: list[tuple[float, ServerZone]] = []
    for zone in SERVER_ZONES.values():
        local = ServerZone._convert(zone.to_utc(server), source="UTC", target="America/New_York")
        valid = local[~np.isnan(local)]
        minute = (valid // 60) % 1440
        weekday = (valid // 86400 + 3) % 7  # 1970-01-01 was a Thursday; Monday is 0
        closed = (
            ((minute >= 17 * 60) & (minute < 18 * 60))
            | (weekday == 5)
            | ((weekday == 6) & (minute < 18 * 60))
            | ((weekday == 4) & (minute >= 17 * 60))
        )
        scores.append((float(closed.mean()) + (1 - valid.size / server.size), zone))
    scores.sort(key=lambda s: s[0])
    best, runner_up = scores[0], scores[1]
    if best[0] > tolerance or runner_up[0] <= best[0]:
        raise ClockError(
            f"nie rozpoznano strefy czasowej serwera (najlepsza {best[1].name}: {best[0]:.2%} poza sesja)"
        )
    return best[1]
