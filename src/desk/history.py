"""What the desk remembers of one market: its minutes, its usual spread and when its day ends."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import polars as pl

from desk.broker.base import Market
from desk.clock import NEW_YORK, flat_deadline, is_session, short_days, trading_day
from desk.data.schema import BAR_SCHEMA
from desk.quant.bars import Bars, resample

#: Read again with every look: the last minute was not over the time before, and after a break of the
#: connection the terminal can have the latest minutes before the missing ones.
_OVERLAP = timedelta(hours=26)
#: A history may begin this much later than asked for: a weekend, or a holiday next to one.
_EDGE = timedelta(days=4)
#: The terminal downloads what it lacks, which can take a minute for each such piece.
_PIECE = timedelta(days=28)

SPREAD_SPAN, SPREAD_NOW = timedelta(days=28), timedelta(minutes=15)
FEWEST_SPREAD_MINUTES = 300

#: Days from which the hour of the close is learned, and the fewest that say anything.
_DAYS, _FEWEST_DAYS = 10, 5
#: Positions are closed this long before the market itself closes.
_MARGIN = timedelta(minutes=5)
#: The hours of a market follow the clock of one of these cities ...
_CITIES = (NEW_YORK, ZoneInfo("Europe/Berlin"))
#: ... namely of the one by whose clock the days end alike. This much more disorder is no difference.
_ALIKE = timedelta(minutes=30)
#: A market is expected to have prices when it had some this long and this short before the same time of day.
_AWAKE = (timedelta(minutes=20), timedelta(minutes=5))


def reaches(first: datetime, days: int, now: datetime) -> bool:
    """Is a history from this first minute on long enough for one who looks back so many calendar days?"""
    return first <= now - timedelta(days=days) + _EDGE


class Tape:
    """Minutes of one symbol from the broker, always up to the last `refresh`."""

    def __init__(self, broker: Market, symbol: str, market: str, *, days: int) -> None:
        """`market` is the lab's name; `days` is the longest memory of a strategy in this market."""
        self.symbol, self.market = symbol, market
        self._broker, self._days = broker, timedelta(days=days)
        self.minutes = pl.DataFrame(schema=BAR_SCHEMA)
        """The last one may still be running."""
        self._bars: dict[int, Bars] = {}
        self._spreads: dict[int, float | None] = {}
        self._closes: dict[date, datetime] = {}

    def load(self, now: datetime) -> bool:
        """Read one more piece of the past, the newest first. True when there is nothing more to read."""
        goal = now - self._days
        end = self.minutes["t"][0] if self.minutes.height else now + timedelta(minutes=1)
        start = max(end - _PIECE, goal)
        if start < end:
            piece = self._broker.minutes(self.symbol, start, end)
            self._keep(piece, self.minutes)
            return start == goal or piece.is_empty()
        return True

    def refresh(self, now: datetime) -> None:
        """Read what has happened since the last look, and forget what is too old."""
        known, oldest = self.minutes, now - self._days
        start = known["t"][-1] - _OVERLAP if known.height else oldest
        fresh = self._broker.minutes(self.symbol, start, now + timedelta(minutes=1))
        kept = known.filter(pl.col("t") >= oldest - timedelta(days=1)).join(fresh, on="t", how="anti")
        self._keep(kept, fresh)

    def _keep(self, *parts: pl.DataFrame) -> None:
        self.minutes = pl.concat(parts, rechunk=True).sort("t")
        self._bars.clear()
        self._spreads.clear()
        self._closes.clear()

    def bars(self, minutes: int, now: datetime) -> Bars:
        """Finished signal bars, exactly as the lab makes them."""
        if minutes not in self._bars:
            self._bars[minutes] = resample(self.minutes, self.market, minutes, now=now)
        return self._bars[minutes]

    def complete(self, now: datetime) -> bool:
        """Has all that was asked for arrived? A new terminal first fetches the past from the broker."""
        return self.covers(self._days.days, now)

    def covers(self, days: int, now: datetime) -> bool:
        """Is there enough history for a strategy that looks back so many calendar days?"""
        return self.minutes.height > 0 and reaches(self.minutes["t"][0], days, now)

    def usual_spread(self, now: datetime) -> float | None:
        """Median of the same New York hour in the last four weeks, by the minutes read so far."""
        hour = now.astimezone(NEW_YORK).hour
        if hour not in self._spreads:
            past = self.minutes.filter(
                pl.col("t") >= now - SPREAD_SPAN,
                pl.col("t") < now - SPREAD_NOW,
                pl.col("t").dt.convert_time_zone(NEW_YORK.key).dt.hour() == hour,
            )["sp"]
            median = past.median() if len(past) >= FEWEST_SPREAD_MINUTES else None
            self._spreads[hour] = float(median) if isinstance(median, float) else None
        return self._spreads[hour]

    def awake(self, now: datetime) -> bool:
        """Has this market been open for a while at this time of day on each of the last ordinary days?

        By the clock of either city, so that nobody is missed in the weeks when they are apart.
        """
        day = trading_day(now)
        if not _ordinary(day) or now >= self.closes(day):
            return False
        for city in _CITIES:
            clock, days = now.astimezone(city), 0
            for back in range(1, 3 * _DAYS):
                then = clock - timedelta(days=back)  # the same time on the clock of that city
                if days < _FEWEST_DAYS and _ordinary(trading_day(then)):
                    days += 1
                    if not all(self._priced(then - ago, then - ago + _AWAKE[-1]) for ago in _AWAKE):
                        return False
        return True

    def _priced(self, start: datetime, stop: datetime) -> bool:
        times = self.minutes["t"]
        first = times.search_sorted(start.astimezone(UTC))
        return first < len(times) and times[first] < stop

    def closes(self, day: date) -> datetime:
        """When the positions of that trading day have to be gone.

        That is the desk's own deadline, or shortly before the market ends its day. Nobody publishes
        these hours, so they are read from the last ordinary days. A market can follow the clock of
        another city, and for a few weeks a year the distance between the clocks is different. As long
        as the days do not tell which city it is, the earlier answer counts.
        """
        if day not in self._closes:
            ends = self._ends(day)
            found = [flat_deadline(day)]
            if len(ends) >= _FEWEST_DAYS:
                clocks = {c: sorted(_since_midnight(end, of, c) for of, end in ends) for c in _CITIES}
                least = min(map(_disorder, clocks.values()))
                for city, hours in clocks.items():
                    if _disorder(hours) <= least + _ALIKE:
                        # the second earliest: a day torn by an outage is no example
                        end = datetime.combine(day, time()) + hours[1]
                        found.append((end.replace(tzinfo=city) - _MARGIN).astimezone(UTC))
            self._closes[day] = min(found)
        return self._closes[day]

    def _ends(self, day: date) -> list[tuple[date, datetime]]:
        """The end of each of the last ordinary days before `day`.

        A market can end its week earlier than its days. So the Fridays of the last weeks are always among
        them, even when the latest were holidays.
        """
        here = pl.col("t").dt.convert_time_zone(NEW_YORK.key).dt.replace_time_zone(None)
        of = here.dt.offset_by("7h").dt.date()  # the trading day begins at 17:00
        last = (
            self.minutes.filter(of < day, of >= day - timedelta(days=3 * _DAYS))
            .group_by(of.alias("day"))
            .agg(pl.col("t").max())
            .sort("day")
        )
        ends = [(d, t + timedelta(minutes=1)) for d, t in last.iter_rows() if _ordinary(d)]
        return [e for i, e in enumerate(ends, _DAYS - len(ends)) if i >= 0 or e[0].weekday() == 4]


def _ordinary(day: date) -> bool:
    return is_session(day) and day not in short_days(day.year)


def _disorder(hours: list[timedelta]) -> timedelta:
    """How far the days are from ending at the same time."""
    middle = hours[len(hours) // 2]
    return sum((abs(h - middle) for h in hours), timedelta())


def _since_midnight(moment: datetime, day: date, city: ZoneInfo) -> timedelta:
    return moment.astimezone(city).replace(tzinfo=None) - datetime.combine(day, time())
