"""How complete the stored quotes of a session are, and which of its prices are none."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from desk.data.barstore import BROKER, BarStore
from desk.performance import opening
from desk.quality import SHORT, Spike, shares, spikes
from tests.quant.market import random_market

#: A Monday. Among the 24 weekdays before it are Thanksgiving and the shortened Friday after it.
DAY = date(2026, 12, 21)
NOON = datetime(2026, 12, 21, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
#: A price every five minutes, 276 in a session.
PRICES = random_market(38, start=opening(date(2026, 11, 16)), every="5m")
USUAL = PRICES.select((pl.col("bh") - pl.col("bl")).median()).item()
ALL = ("bo", "bh", "bl", "bc", "ao", "ah", "al", "ac")


def kept(folder, bars, market="XAUUSD") -> BarStore:
    store = BarStore(folder)
    store.write(BROKER, market, bars)
    return store


def without(first, last) -> pl.DataFrame:
    return PRICES.filter(~pl.col("t").is_between(first, last, closed="left"))


def moved(by, *columns, since=NOON, until=None) -> pl.DataFrame:
    """These prices are higher by so many usual minute ranges, in one bar unless a later end is given."""
    inside = pl.col("t").is_between(since, until or since + timedelta(minutes=5), closed="left")
    return PRICES.with_columns(pl.when(inside).then(pl.col(c) + by * USUAL).otherwise(c) for c in columns)


def running(by) -> pl.DataFrame:
    """For an hour every bar lies so many usual minute ranges further on than the one before."""
    bars = (pl.col("t") - NOON).dt.total_minutes().clip(0, 60) // 5
    return PRICES.with_columns(pl.col(c) + by * USUAL * bars for c in ALL)


# -- minutes ---------------------------------------------------------------------------------------


def test_a_session_is_measured_by_the_sessions_before_it(tmp_path):
    store = kept(tmp_path, PRICES)
    store.write(BROKER, "GRXEUR", without(NOON, NOON + 3 * HOUR))
    store.write(BROKER, "SPXUSD", without(NOON, NOON + 2.5 * HOUR))
    found = shares(store, DAY)
    assert found == {
        "XAUUSD": 1.0,
        "GRXEUR": pytest.approx(20 / 23),
        "SPXUSD": pytest.approx(20.5 / 23),
    }
    assert found["GRXEUR"] < SHORT < found["SPXUSD"]  # three hours are a hole; quiet days lack nearly as much
    assert shares(store, DAY, ["XAUUSD", "EURUSD"]) == {"XAUUSD": 1.0}


def test_the_evening_before_belongs_to_the_session(tmp_path):
    evening = opening(DAY) + HOUR
    store = kept(tmp_path, without(evening, evening + 23 * HOUR))
    assert shares(store, DAY) == {"XAUUSD": 0.0}
    assert shares(store, date(2026, 12, 22)) == {"XAUUSD": 1.0}  # and what lacks is not the usual number


def test_twenty_sessions_say_what_is_usual(tmp_path):
    """The first ten of them had only half of the minutes."""
    thin = pl.col("t").is_between(opening(date(2026, 11, 19)), opening(date(2026, 12, 5)), closed="left")
    store = kept(tmp_path, PRICES.filter(~thin | (pl.col("t").dt.minute() < 30)))
    assert shares(store, DAY) == {"XAUUSD": pytest.approx(1 / 0.75)}


def test_earlier_holes_do_not_lower_what_is_usual(tmp_path):
    """One session broke off after two hours, and of the six after it nothing is left."""
    store = kept(tmp_path, without(opening(date(2026, 12, 9)) + 3 * HOUR, opening(date(2026, 12, 18))))
    assert shares(store, DAY) == {"XAUUSD": 1.0}


@pytest.mark.parametrize(("first", "judged"), [(date(2026, 12, 7), True), (date(2026, 12, 8), False)])
def test_nothing_is_said_without_ten_sessions_to_compare_with(tmp_path, first, judged):
    store = kept(tmp_path, PRICES.filter(pl.col("t") >= opening(first)))
    assert (shares(store, DAY) != {}) == judged


def test_shortened_sessions_are_neither_judged_nor_counted(tmp_path):
    store = kept(tmp_path, random_market(60, start=opening(date(2026, 11, 23)), every="5m"))
    for day in ("2026-12-24", "2026-12-25", "2026-12-27", "2026-12-31", "2027-01-01"):
        assert shares(store, date.fromisoformat(day)) == {}
    # nine ordinary sessions, and two shortened ones between them
    store = kept(tmp_path / "neu", PRICES.filter(pl.col("t") >= opening(date(2026, 11, 24))))
    assert shares(store, date(2026, 12, 9)) == {}
    assert shares(store, date(2026, 12, 10)) == {"XAUUSD": 1.0}


# -- prices ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("by", [70, -70])
def test_a_price_that_goes_far_away_for_one_minute_is_none(tmp_path, by):
    columns = ("bh", "ah") if by > 0 else ("bl", "al")
    [found] = spikes(kept(tmp_path, moved(by, *columns)), DAY)
    assert (found.market, found.time) == ("XAUUSD", NOON)
    assert found.size == pytest.approx(by * USUAL / 2000, rel=0.1)


@pytest.mark.parametrize(
    "bars",
    [
        PRICES,
        moved(50, "bh", "ah"),  # as far as news drive a market now and then
        moved(70, *ALL, until=NOON + HOUR),  # it stays there
        running(70),
        running(-70),
        moved(70, "ah", "ac"),  # the broker takes a wider spread, both ways
        moved(-70, "bl", "bc"),
        moved(70, "bh", "ah", since=opening(DAY) + HOUR),  # nobody knows what happened in the pause before
        moved(70, "bh", "ah").filter(~pl.col("t").is_between(NOON - HOUR, NOON, closed="left")),
        moved(70, "bh", "ah").filter(~pl.col("t").is_between(NOON, NOON + HOUR, closed="right")),
        moved(70, "bh", "ah", since=opening(DAY) - 2 * HOUR),  # on another day
    ],
)
def test_what_a_market_does_by_itself_is_no_wrong_price(tmp_path, bars):
    assert spikes(kept(tmp_path, bars), DAY) == []


def test_wrong_prices_of_several_markets_are_found_in_the_given_ones(tmp_path):
    store = kept(tmp_path, moved(70, "bh", "ah"))
    store.write(BROKER, "GRXEUR", moved(80, "bh", "ah", since=NOON + HOUR))
    assert [(s.market, s.time) for s in spikes(store, DAY)] == [("XAUUSD", NOON), ("GRXEUR", NOON + HOUR)]
    assert [s.market for s in spikes(store, DAY, ["GRXEUR"])] == ["GRXEUR"]
    assert isinstance(spikes(store, DAY)[0], Spike)


def test_a_market_without_a_usual_range_has_no_wrong_price(tmp_path):
    """Its first days, or a feed that stands still."""
    young = moved(70, "bh", "ah").filter(pl.col("t") >= opening(date(2026, 12, 8)))
    assert spikes(kept(tmp_path / "young", young), DAY) == []
    still = PRICES.with_columns(
        pl.when(pl.col("t") == NOON).then(2000.1).otherwise(2000.0).alias(column) for column in ALL
    )
    assert spikes(kept(tmp_path / "still", still), DAY) == []
