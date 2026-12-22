"""The desk's memory of a market: its minutes, its usual spread and the hour at which its day ends."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
import pytest

from desk.clock import NEW_YORK, flat_deadline
from desk.data.schema import BAR_SCHEMA
from desk.history import Tape
from desk.quant.bars import resample
from tests.quant.market import random_market

BERLIN = ZoneInfo("Europe/Berlin")
#: Wednesday 21 October 2026, 11:00 New York
NOW = datetime(2026, 10, 21, 15, tzinfo=UTC)


class Feed:
    """A broker that has nothing but minute bars. The last one is still running."""

    def __init__(self, bars: pl.DataFrame) -> None:
        self.bars, self.asked, self.now = bars, [], NOW

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        self.asked.append(start)
        seen = self.bars.filter(pl.col("t") >= start, pl.col("t") < end, pl.col("t") <= self.now)
        running = pl.col("t") == self.now.replace(second=0, microsecond=0)
        return seen.with_columns(pl.when(running).then(pl.col("bo")).otherwise(pl.col("bc")).alias("bc"))


@pytest.fixture(scope="module")
def market() -> pl.DataFrame:
    """Fifty days up to a little after `NOW`."""
    return random_market(days=51, start=datetime(2026, 9, 2, tzinfo=UTC))


def opened(
    start: date, end: date, zone: ZoneInfo, first: str, last: str, spread: float = 0.3
) -> pl.DataFrame:
    """A market that trades on weekdays between two hours of one city."""
    t = pl.datetime_range(
        datetime.combine(start, datetime.min.time(), UTC),
        datetime.combine(end, datetime.min.time(), UTC),
        "1m",
        eager=True,
        time_unit="us",
    )
    local = pl.col("t").dt.convert_time_zone(zone.key)
    hours = local.dt.strftime("%H:%M").is_between(pl.lit(first), pl.lit(last), closed="left")
    prices = {name: pl.lit(100.0) for name in ("bo", "bh", "bl", "bc")}
    asks = {name: pl.lit(100.0 + spread) for name in ("ao", "ah", "al", "ac")}
    return (
        pl.DataFrame({"t": t})
        .filter(hours, local.dt.weekday() <= 5)
        .with_columns(**prices, **asks, sp=pl.lit(spread), n=pl.lit(1, dtype=pl.UInt32))
        .select(list(BAR_SCHEMA))
    )


def tape(bars: pl.DataFrame, now: datetime = NOW, days: int = 45) -> Tape:
    feed = Feed(bars)
    feed.now = now
    made = Tape(feed, "GOLD.x", "XAUUSD", days=days)  # type: ignore[arg-type]
    made.refresh(now)
    return made


# -- minutes ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("away", [timedelta(minutes=40), timedelta(hours=20)])
def test_minutes_that_arrive_after_newer_ones_find_their_place(market, away):
    """After a break of the connection the terminal can have the latest minutes before the missing ones."""
    feed = Feed(market)
    feed.now = NOW - away
    made = Tape(feed, "GOLD.x", "XAUUSD", days=30)  # type: ignore[arg-type]
    made.refresh(feed.now)
    known, feed.now = made.minutes.height, NOW
    feed.bars = market.filter(pl.col("t") >= NOW - timedelta(minutes=2))
    made.refresh(NOW)
    assert made.minutes.height == known + 3  # nothing is forgotten because it is not shown for a moment
    feed.bars, feed.now = market, NOW + timedelta(minutes=15)
    made.refresh(feed.now)
    there = market.filter(pl.col("t") >= NOW - timedelta(days=2), pl.col("t") <= feed.now)
    assert made.minutes.filter(pl.col("t") >= NOW - timedelta(days=2))["t"].to_list() == there["t"].to_list()


def test_nothing_is_forgotten_because_the_terminal_shows_less_for_a_moment(market):
    made = tape(market)
    before = made.minutes
    made._broker.bars = market.filter(pl.col("t") < NOW - timedelta(hours=1))
    made.refresh(NOW)
    assert made.minutes.equals(before)


def test_after_the_first_look_only_the_last_day_is_asked_for(market):
    feed = Feed(market)
    feed.now = NOW - timedelta(minutes=90, seconds=-20)
    made = Tape(feed, "GOLD.x", "XAUUSD", days=30)  # type: ignore[arg-type]
    made.refresh(feed.now)
    assert feed.asked == [feed.now - timedelta(days=30)]
    feed.now = NOW + timedelta(seconds=2)
    made.refresh(feed.now)
    assert timedelta(days=1) <= feed.now - feed.asked[1] <= timedelta(days=1, hours=4)
    # the minute that was still running at the first look has its final price now
    finished = made.minutes.filter(pl.col("t") < NOW)
    whole = market.filter(pl.col("t") >= finished["t"][0], pl.col("t") < NOW)
    assert finished.equals(whole)


def test_a_long_history_is_read_in_pieces_the_newest_first(market):
    """The terminal may have to download it for minutes, and open positions cannot wait that long."""
    feed = Feed(market)
    made = Tape(feed, "GOLD.x", "XAUUSD", days=45)  # type: ignore[arg-type]
    assert not made.load(NOW)
    assert (made.covers(20, NOW), made.covers(45, NOW)) == (True, False)
    while not made.load(NOW):
        pass
    assert len(feed.asked) == 2
    assert made.covers(45, NOW)
    assert made.minutes.equals(tape(market).minutes)


def test_a_history_that_begins_late_is_loaded_all_the_same(market):
    young = market.filter(pl.col("t") >= NOW - timedelta(days=15))
    made = Tape(Feed(young), "GOLD.x", "XAUUSD", days=200)  # type: ignore[arg-type]
    pieces = 1
    while not made.load(NOW):
        pieces += 1
    assert pieces == 2  # the second one is empty, and nothing older is asked for
    assert made.minutes.height
    assert not made.covers(200, NOW)


def test_time_goes_on_while_the_history_is_being_read(market):
    feed = Feed(market)
    feed.now = NOW - timedelta(minutes=30)
    made = Tape(feed, "GOLD.x", "XAUUSD", days=45)  # type: ignore[arg-type]
    made.load(feed.now)
    feed.now = NOW
    made.load(NOW)
    made.refresh(NOW)
    whole = market.filter(pl.col("t") >= made.minutes["t"][0], pl.col("t") < NOW)
    assert made.minutes.filter(pl.col("t") < NOW).equals(whole)


def test_old_minutes_are_forgotten(market):
    feed = Feed(market)
    feed.now = NOW - timedelta(days=10)
    made = Tape(feed, "GOLD.x", "XAUUSD", days=20)  # type: ignore[arg-type]
    made.refresh(feed.now)
    feed.now = NOW
    made.refresh(NOW)
    assert NOW - timedelta(days=22) <= made.minutes["t"][0] <= NOW - timedelta(days=20)


def test_a_market_without_any_bars_is_no_error():
    made = tape(pl.DataFrame(schema=BAR_SCHEMA))
    assert made.minutes.is_empty()
    assert len(made.bars(15, NOW)) == 0
    assert not made.covers(1, NOW)
    assert made.usual_spread(NOW) is None
    assert made.closes(date(2026, 10, 21)) == flat_deadline(date(2026, 10, 21))


def test_signal_bars_are_those_of_the_lab_and_only_finished_ones(market):
    now = NOW + timedelta(minutes=16)
    made = tape(market, now)
    bars = made.bars(15, now)
    expected = resample(made.minutes, "XAUUSD", 15, now=now)
    assert bars.symbol == "XAUUSD"
    assert datetime.fromtimestamp(bars.close_time[-1] / 1e6, UTC) == NOW + timedelta(minutes=15)
    assert np.array_equal(bars.c, expected.c)
    assert made.bars(15, now) is bars  # several strategies share the same bars


def test_new_minutes_make_new_signal_bars(market):
    feed = Feed(market)
    feed.now = NOW + timedelta(seconds=2)
    made = Tape(feed, "GOLD.x", "XAUUSD", days=30)  # type: ignore[arg-type]
    made.refresh(feed.now)
    before = made.bars(30, feed.now)
    feed.now += timedelta(minutes=30)
    made.refresh(feed.now)
    assert len(made.bars(30, feed.now)) == len(before) + 1


def test_a_strategy_needs_its_whole_memory(market):
    made = tape(market)
    assert made.covers(40, NOW)
    assert made.covers(47, NOW)  # a weekend at the edge is no gap
    assert not made.covers(60, NOW)


# -- spread ----------------------------------------------------------------------------------------


def test_the_usual_spread_is_that_of_the_same_hour(market):
    hour = market["t"].dt.convert_time_zone("America/New_York").dt.hour()
    wide = market.with_columns(sp=pl.when(hour == 11).then(0.9).otherwise(0.3))
    made = tape(wide)
    assert made.usual_spread(NOW) == 0.9
    assert made.usual_spread(NOW + timedelta(hours=1)) == 0.3
    assert made.usual_spread(NOW) == 0.9


def test_the_last_minutes_do_not_shift_the_usual_spread(market):
    since = NOW - timedelta(minutes=15)
    wild = market.with_columns(sp=pl.when(pl.col("t") >= since).then(50.0).otherwise(0.3))
    few = wild.filter(pl.col("t") >= NOW - timedelta(days=8))
    assert tape(few).usual_spread(NOW) == 0.3


def test_the_usual_spread_of_a_few_minutes_is_unknown(market):
    assert tape(market.filter(pl.col("t") >= NOW - timedelta(days=2))).usual_spread(NOW) is None


# -- end of the day --------------------------------------------------------------------------------


def test_gold_is_closed_at_the_general_deadline(market):
    day = date(2026, 10, 21)
    assert tape(market).closes(day) == flat_deadline(day)


def test_a_market_that_ends_earlier_is_left_five_minutes_before_its_end():
    dax = opened(date(2026, 9, 1), date(2026, 10, 21), BERLIN, "01:15", "22:00")
    closes = tape(dax).closes(date(2026, 10, 21))
    assert closes.astimezone(BERLIN).strftime("%H:%M") == "21:55"


def test_a_market_that_keeps_the_hours_of_another_city_is_never_left_too_late():
    """Between 25 October and 1 November, Berlin is five hours ahead of New York instead of six."""
    dax = opened(date(2026, 9, 20), date(2026, 11, 12), BERLIN, "01:15", "22:00")
    in_between, after = date(2026, 10, 28), date(2026, 11, 3)
    noon = [datetime(2026, 10, 28, 12, tzinfo=UTC), datetime(2026, 11, 3, 12, tzinfo=UTC)]
    for day, now in zip((in_between, after), noon, strict=True):
        end = datetime(day.year, day.month, day.day, 21, 55, tzinfo=BERLIN)
        closes = tape(dax, now).closes(day)
        assert end - timedelta(hours=1) <= closes <= end


def test_the_weeks_after_a_change_of_clocks_are_as_long_as_all_others():
    """The last days include some in which the other city was an hour closer. They must not count twice."""
    gold = opened(date(2026, 9, 20), date(2026, 11, 13), NEW_YORK, "01:00", "17:00")
    dax = opened(date(2026, 9, 20), date(2026, 11, 13), BERLIN, "01:15", "22:00")
    for day in (date(2026, 11, 2), date(2026, 11, 4), date(2026, 11, 12)):
        now = datetime(2026, 11, day.day, 12, tzinfo=UTC)
        assert tape(gold, now).closes(day) == flat_deadline(day)
        assert tape(dax, now).closes(day) == datetime(2026, 11, day.day, 21, 55, tzinfo=BERLIN)


def test_one_broken_day_does_not_move_the_end():
    dax = opened(date(2026, 9, 1), date(2026, 10, 21), BERLIN, "01:15", "22:00")
    torn = dax.filter(
        ~pl.col("t").is_between(datetime(2026, 10, 14, 9, tzinfo=UTC), datetime(2026, 10, 14, 23, tzinfo=UTC))
    )
    assert tape(torn).closes(date(2026, 10, 21)) == tape(dax).closes(date(2026, 10, 21))


@pytest.mark.parametrize("day", [date(2026, 12, 18), date(2027, 1, 8), date(2027, 1, 15)], ids=str)
def test_a_market_that_ends_its_week_early_is_left_in_time_after_the_holidays(day):
    """The DAX ends a quarter of an hour earlier on Fridays, and this winter two Fridays are holidays."""
    local = pl.col("t").dt.convert_time_zone(BERLIN.key)
    weekend = (local.dt.weekday() == 5) & (local.dt.hour() >= 22)
    holiday = local.dt.date().is_in([date(2026, 12, 25), date(2027, 1, 1)])
    dax = opened(date(2026, 11, 25), date(2027, 1, 29), BERLIN, "01:15", "22:15").filter(~weekend, ~holiday)
    closes = tape(dax, datetime(day.year, day.month, day.day, 12, tzinfo=UTC)).closes(day)
    assert closes.astimezone(BERLIN).strftime("%H:%M") == "21:55"


def test_a_half_day_is_no_example_for_the_other_days():
    """The markets close early on Labor Day, 7 September."""
    short = datetime(2026, 9, 7, 13, tzinfo=NEW_YORK).astimezone(UTC)
    index = opened(date(2026, 8, 20), date(2026, 9, 11), NEW_YORK, "01:00", "17:00")
    early = index.filter(~pl.col("t").is_between(short, short + timedelta(hours=11)))
    now = datetime(2026, 9, 10, 15, tzinfo=UTC)
    assert tape(early, now).closes(date(2026, 9, 10)) == flat_deadline(date(2026, 9, 10))
    assert tape(early, now).closes(date(2026, 9, 7)) == flat_deadline(date(2026, 9, 7))


@pytest.mark.parametrize(
    ("moment", "awake"),
    [
        ("2026-10-21 03:00", True),
        ("2026-10-21 21:50", True),
        ("2026-10-21 21:56", False),  # the desk has left the market
        ("2026-10-22 00:30", False),
        ("2026-10-22 01:20", False),  # it has just begun
        ("2026-10-22 01:31", True),
        ("2026-10-24 12:00", False),  # Saturday
    ],
)
def test_a_market_is_awake_when_it_usually_is(moment, awake):
    dax = opened(date(2026, 9, 20), date(2026, 11, 13), BERLIN, "01:15", "22:00")
    now = datetime.fromisoformat(moment).replace(tzinfo=BERLIN).astimezone(UTC)
    assert tape(dax, now).awake(now) == awake


def test_no_market_is_awake_on_a_holiday():
    gold = opened(date(2026, 11, 20), date(2026, 12, 24), NEW_YORK, "00:00", "17:00")
    now = datetime(2026, 12, 25, 15, tzinfo=UTC)
    assert not tape(gold, now).awake(now)


@pytest.fixture(scope="module")
def dax() -> pl.DataFrame:
    return opened(date(2026, 9, 20), date(2026, 11, 13), BERLIN, "01:15", "22:00")


@pytest.fixture(scope="module")
def gold() -> pl.DataFrame:
    return random_market(days=75, start=datetime(2026, 9, 2, tzinfo=UTC))


@pytest.mark.parametrize("name", ["dax", "gold"])
def test_after_a_change_of_clocks_nobody_is_expected_in_vain(name, request):
    """Berlin changes on 25 October and New York a week later, so one of the two clocks is wrong for each."""
    minutes = request.getfixturevalue(name)
    history, open_now = tape(minutes, datetime(2026, 11, 4, tzinfo=UTC)), set(minutes["t"])
    times = [datetime(2026, 10, 25, 20, tzinfo=UTC) + timedelta(minutes=10 * i) for i in range(6 * 24 * 9)]
    awake = [t for t in times if history.awake(t)]
    assert len(awake) > 0.7 * len(open_now.intersection(times))
    assert [t for t in awake if t not in open_now] == []


def test_a_history_is_complete_when_its_beginning_has_arrived(gold):
    now = datetime(2026, 11, 11, 15, tzinfo=UTC)
    feed = Feed(gold.filter(pl.col("t") > now - timedelta(days=10)))
    feed.now = now
    known = Tape(feed, "GOLD", "XAUUSD", days=40)
    while not known.load(now):
        pass
    assert not known.complete(now)
    feed.bars = gold
    while not known.load(now):
        pass
    assert known.complete(now)


def test_with_too_few_days_only_the_general_deadline_is_known():
    dax = opened(date(2026, 10, 19), date(2026, 10, 21), BERLIN, "01:15", "22:00")
    assert tape(dax).closes(date(2026, 10, 21)) == flat_deadline(date(2026, 10, 21))
