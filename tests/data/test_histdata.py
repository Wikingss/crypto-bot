"""HistData import: file clock, bid/ask minute bars, rejection of unusable rows."""

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from desk.data.histdata import parse_m1, parse_ticks, resolve_clock, ticks_to_m1
from desk.data.schema import BAR_SCHEMA


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_winter_ticks_are_read_as_new_york_standard_time():
    ticks, _ = parse_ticks(b"20240201 000000099,2045.605000,2045.985000,0\n")
    assert ticks["t"][0] == _utc(2024, 2, 1, 5, 0, 0, 99_000)
    assert ticks["bid"][0] == pytest.approx(2045.605)
    assert ticks["ask"][0] == pytest.approx(2045.985)


def test_summer_ticks_follow_new_york_daylight_saving_despite_vendor_docs():
    # Payrolls 5 July 2019 came out at 08:30 New York = 12:30 UTC. The vendor documents
    # "EST without DST" (which would give 13:30), but the files disagree with that.
    ticks, _ = parse_ticks(b"20190705 083000000,1415.100000,1415.400000,0\n")
    assert ticks["t"][0] == _utc(2019, 7, 5, 12, 30)


def test_unusable_quotes_are_dropped_and_counted():
    raw = (
        b"20240201 000000000,2045.0,2045.3,0\n"
        b"20240201 000001000,2045.4,2045.1,0\n"  # crossed
        b"20240201 000002000,0.0,2045.1,0\n"  # non-positive
        b"20240201 000003000,2045.1,2045.4,0\n"
    )
    ticks, dropped = parse_ticks(raw)
    assert ticks.height == 2
    assert dropped == {"crossed": 1, "non_positive": 1, "bad_time": 0}


def test_ticks_are_sorted_even_when_the_file_is_not():
    ticks, _ = parse_ticks(b"20240201 000005000,2.0,2.1,0\n20240201 000001000,1.0,1.1,0\n")
    assert ticks["bid"].to_list() == [1.0, 2.0]


def test_minute_bars_carry_separate_bid_and_ask_extremes():
    raw = (
        b"20240201 100000000,10.0,10.3,0\n"
        b"20240201 100020000,10.5,10.6,0\n"
        b"20240201 100040000,9.8,10.4,0\n"
        b"20240201 100059999,10.1,10.3,0\n"
    )
    bars = ticks_to_m1(parse_ticks(raw)[0])
    assert dict(bars.schema) == BAR_SCHEMA
    row = bars.row(0, named=True)
    assert row["t"] == _utc(2024, 2, 1, 15, 0)
    assert (row["bo"], row["bh"], row["bl"], row["bc"]) == pytest.approx((10.0, 10.5, 9.8, 10.1))
    assert (row["ao"], row["ah"], row["al"], row["ac"]) == pytest.approx((10.3, 10.6, 10.3, 10.3))
    assert row["n"] == 4


def test_bar_timestamp_is_the_minute_open_and_empty_minutes_are_absent():
    raw = b"20240201 100059999,10.0,10.3,0\n20240201 100300000,11.0,11.3,0\n"
    bars = ticks_to_m1(parse_ticks(raw)[0])
    assert bars["t"].to_list() == [_utc(2024, 2, 1, 15, 0), _utc(2024, 2, 1, 15, 3)]


def test_vendor_minute_file_uses_the_same_new_york_clock():
    raw = b"20190705 083000;1.1286;1.1290;1.1230;1.1235;0\n"
    bars, dropped = parse_m1(raw)
    row = bars.row(0, named=True)
    assert row["t"] == _utc(2019, 7, 5, 12, 30)
    assert (row["bo"], row["bh"], row["bl"], row["bc"]) == pytest.approx((1.1286, 1.1290, 1.1230, 1.1235))
    assert dropped["bad_ohlc"] == 0


def test_minute_rows_with_impossible_ohlc_are_dropped():
    good = b"20190705 083000;1.1;1.2;1.0;1.1;0\n"
    high_below_close = b"20190705 083100;1.1;1.15;1.0;1.2;0\n"
    bars, dropped = parse_m1(good + high_below_close)
    assert bars.height == 1
    assert dropped["bad_ohlc"] == 1


def test_empty_input_gives_an_empty_typed_frame():
    ticks, _ = parse_ticks(b"")
    assert ticks.is_empty()
    assert ticks_to_m1(ticks).schema == pl.Schema(BAR_SCHEMA)


def _week(friday_last: datetime, sunday_first: datetime, pause: tuple[int, int] | None) -> pl.Series:
    """Minutes of one trading week in the clock of the file, with an optional daily pause (hours)."""
    minutes, t = [], friday_last - timedelta(days=4)
    while t <= sunday_first + timedelta(days=1):
        weekend = friday_last < t < sunday_first
        if not weekend and not (pause and pause[0] <= t.hour < pause[1]):
            minutes.append(t)
        t += timedelta(minutes=1)
    return pl.Series(minutes, dtype=pl.Datetime("us"))


# Between the American and the European clock change the two candidate clocks differ by one hour.
# Until 2018 the files follow New York, from 2019 on they follow the European dates.
@pytest.mark.parametrize(
    ("market", "friday_last", "sunday_first", "pause", "friday_last_utc"),
    [
        ("gold", (2012, 3, 16, 16, 59), (2012, 3, 18, 18, 0), (17, 18), (2012, 3, 16, 20, 59)),
        ("gold", (2024, 3, 15, 15, 59), (2024, 3, 17, 17, 0), (16, 17), (2024, 3, 15, 20, 59)),
        ("euro", (2012, 3, 16, 16, 59), (2012, 3, 18, 17, 0), None, (2012, 3, 16, 20, 59)),
        ("euro", (2024, 3, 15, 15, 59), (2024, 3, 17, 16, 0), None, (2024, 3, 15, 20, 59)),
        ("gold", (2024, 11, 1, 15, 59), (2024, 11, 3, 18, 0), (16, 17), (2024, 11, 1, 20, 59)),
    ],
)
def test_clock_of_the_file_is_recognised_in_the_weeks_when_it_matters(
    market, friday_last, sunday_first, pause, friday_last_utc
):
    last = datetime(*friday_last)  # noqa: DTZ001
    series = _week(last, datetime(*sunday_first), pause)  # noqa: DTZ001
    utc = resolve_clock(series)
    assert utc[series.index_of(last)] == _utc(*friday_last_utc)


def test_outside_those_weeks_both_clocks_agree_and_no_decision_is_needed():
    series = pl.Series([datetime(2024, 1, 10, 9, 30), datetime(2024, 7, 10, 9, 30)])  # noqa: DTZ001
    assert resolve_clock(series).to_list() == [_utc(2024, 1, 10, 14, 30), _utc(2024, 7, 10, 13, 30)]
