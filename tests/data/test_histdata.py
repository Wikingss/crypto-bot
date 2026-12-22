"""HistData import: file clock, bid/ask minute bars, rejection of unusable rows."""

import zipfile
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from desk.data.barstore import BarStore
from desk.data.histdata import (
    SpreadProfile,
    import_minute_archives,
    measure_spread,
    parse_m1,
    parse_ticks,
    ticks_to_m1,
)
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


# For three weeks in March and one in autumn America and Europe are not on the same season. Until 2018
# the vendor changed the clock on the American dates, from 2019 on the European ones. Each release below
# came out at 08:30 New York, and its price spike sits at the given minute of the file.
@pytest.mark.parametrize(
    ("file_minute", "release"),
    [
        (b"20120316 083000", (2012, 3, 16, 12, 30)),  # US CPI
        (b"20181102 083000", (2018, 11, 2, 12, 30)),  # US payrolls
        (b"20191101 073000", (2019, 11, 1, 12, 30)),  # US payrolls
        (b"20240312 073000", (2024, 3, 12, 12, 30)),  # US CPI
        (b"20241101 073000", (2024, 11, 1, 12, 30)),  # US payrolls
        (b"20241213 083000", (2024, 12, 13, 13, 30)),  # both sides of the ocean on winter time
    ],
)
def test_the_seasonal_change_of_the_file_clock_is_followed(file_minute, release):
    bars, _ = parse_m1(file_minute + b";1.1;1.2;1.0;1.1;0\n")
    ticks, _ = parse_ticks(file_minute + b"000,1.1,1.2,0\n")
    assert bars["t"][0] == ticks["t"][0] == _utc(*release)


def test_spread_profile_is_the_worst_sample_of_each_new_york_hour():
    calm = parse_ticks(b"20180501 100000000,100.0,100.01,0\n20180501 110000000,100.0,100.02,0\n")[0]
    wild = parse_ticks(b"20251001 100000000,200.0,200.04,0\n20251001 110000000,200.0,200.02,0\n")[0]
    profile = measure_spread([calm, wild])
    # in basis points of the price, so a doubled price level does not distort the comparison
    assert profile.bp[10] == pytest.approx(2.0)
    assert profile.bp[11] == pytest.approx(2.0)
    # an hour without quotes takes the widest known spread instead of pretending to be free
    assert profile.bp[3] == pytest.approx(2.0)


def test_minute_archives_get_a_modelled_ask_side(tmp_path: Path):
    archive = tmp_path / "EURUSD_M1_2019.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("DAT_ASCII_EURUSD_M1_2019.csv", "20190705 083000;1.0;1.2;0.9;1.1;0\n")
        z.writestr("readme.txt", "x")
    profile = SpreadProfile(tuple(100.0 if h == 8 else 0.0 for h in range(24)))
    store = BarStore(tmp_path / "bars")
    (result,) = import_minute_archives([archive], store, {"EURUSD": profile}, workers=1)
    assert (result.symbol, result.bars, result.error) == ("EURUSD", 1, "")
    row = store.load("histdata-m1", "EURUSD").row(0, named=True)
    assert row["sp"] == pytest.approx(0.01)  # 100 bp of the minute's opening price
    assert (row["ao"], row["ah"], row["al"], row["ac"]) == pytest.approx((1.01, 1.21, 0.91, 1.11))


def test_minute_archive_without_a_spread_profile_is_refused(tmp_path: Path):
    archive = tmp_path / "GBPUSD_M1_2019.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("a.csv", "20190705 083000;1.0;1.2;0.9;1.1;0\n")
    (result,) = import_minute_archives([archive], BarStore(tmp_path / "b"), {}, workers=1)
    assert "spread" in result.error
