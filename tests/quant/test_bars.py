"""Signal bars: identical in the lab and live, stamped with the moment they become known."""

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from desk.data.schema import BAR_SCHEMA
from desk.quant.bars import resample, to_micros


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def m1(start: datetime, closes: list[float], *, skip: tuple[int, ...] = ()) -> pl.DataFrame:
    rows = [
        {
            "t": start + timedelta(minutes=i),
            **{"bo": c, "bh": c + 0.5, "bl": c - 0.5, "bc": c},
            **{"ao": c + 0.2, "ah": c + 0.7, "al": c - 0.3, "ac": c + 0.2, "sp": 0.2, "n": 10},
        }
        for i, c in enumerate(closes)
        if i not in skip
    ]
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


def test_bars_aggregate_bid_prices():
    bars = resample(m1(utc(2026, 1, 14, 10, 0), [1, 2, 3, 4, 5] * 3), "XAUUSD", 15)
    assert len(bars) == 1
    assert (bars.o[0], bars.h[0], bars.l[0], bars.c[0]) == (1, 5.5, 0.5, 5)
    assert bars.spread[0] == pytest.approx(0.2)


def test_a_bar_is_known_only_at_its_close():
    bars = resample(m1(utc(2026, 1, 14, 10, 0), [1.0] * 30), "XAUUSD", 15)
    assert bars.close_time.tolist() == [
        to_micros(utc(2026, 1, 14, 10, 15)),
        to_micros(utc(2026, 1, 14, 10, 30)),
    ]


def test_the_unfinished_last_bar_is_not_shown_to_strategies():
    minutes = m1(utc(2026, 1, 14, 10, 0), [1.0] * 20)
    assert len(resample(minutes, "XAUUSD", 15, now=utc(2026, 1, 14, 10, 20))) == 1
    assert len(resample(minutes, "XAUUSD", 15, now=utc(2026, 1, 14, 10, 30))) == 2


def test_missing_minutes_do_not_shift_the_grid():
    bars = resample(m1(utc(2026, 1, 14, 10, 0), [float(i) for i in range(30)], skip=(0, 1, 14)), "X", 15)
    assert bars.close_time[0] == to_micros(utc(2026, 1, 14, 10, 15))
    assert (bars.o[0], bars.c[0]) == (2.0, 13.0)


def test_calendar_columns_describe_the_decision_moment_in_new_york():
    # 21:45-22:00 UTC in winter is the last quarter before the 17:00 rollover
    bars = resample(m1(utc(2026, 1, 14, 21, 45), [1.0] * 15), "X", 15)
    assert bars.ny_minute[0] == 17 * 60
    # the bar itself still belongs to the day in which it traded
    assert bars.day[0] == datetime(2026, 1, 14).toordinal()  # noqa: DTZ001


def test_evening_bars_belong_to_the_next_trading_day():
    bars = resample(m1(utc(2026, 1, 14, 23, 0), [1.0] * 15), "X", 15)
    assert bars.day[0] == datetime(2026, 1, 15).toordinal()  # noqa: DTZ001


def test_minutes_count_from_midnight_of_the_trading_day_and_are_negative_the_evening_before():
    # 18:15 in New York on the 14th opens the session of the 15th: 5 h 45 min before its midnight
    bars = resample(m1(utc(2026, 1, 14, 23, 0), [1.0] * 15), "X", 15)
    assert bars.ny_minute[0] == -(5 * 60 + 45)
    assert bars.ldn_minute[0] == -45


def test_london_minutes_shift_when_only_america_has_changed_its_clock():
    bars = resample(m1(utc(2026, 3, 18, 7, 45), [1.0] * 15), "X", 15)
    assert (bars.ldn_minute[0], bars.ny_minute[0]) == (8 * 60, 4 * 60)


def test_prefix_returns_the_past_only():
    bars = resample(m1(utc(2026, 1, 14, 10, 0), [float(i) for i in range(60)]), "X", 15)
    head = bars.prefix(2)
    assert len(head) == 2
    np.testing.assert_array_equal(head.c, bars.c[:2])
