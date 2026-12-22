"""Day-level features: always about finished days, whatever is known of the current one."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from desk.quant import daily
from desk.quant.bars import resample
from tests.quant.market import random_market


@pytest.fixture(scope="module")
def bars():
    return resample(random_market(40), "X", 30)


def test_average_daily_range_ignores_the_running_day(bars):
    adr = daily.average_range(bars, 5)
    day = bars.day[-1]
    earlier = [d for d in np.unique(bars.day) if d < day][-5:]
    expected = np.mean([bars.h[bars.day == d].max() - bars.l[bars.day == d].min() for d in earlier])
    assert adr[-1] == pytest.approx(expected)
    # constant within a day, unknown until enough days have passed
    assert np.unique(adr[bars.day == day]).size == 1
    assert np.isnan(adr[bars.day == np.unique(bars.day)[3]]).all()


def test_mean_of_past_days_at_the_same_time_excludes_today(bars):
    x = np.arange(len(bars), dtype=float)
    out = daily.past_mean_at_same_time(x, bars.day, bars.ny_minute, days=3)
    at = bars.ny_minute == 600
    values, today = x[at], np.flatnonzero(at)[-1]
    assert out[today] == pytest.approx(values[-4:-1].mean())


def test_value_marked_during_a_day_is_carried_to_its_later_bars(bars):
    marked = bars.ny_minute == 600
    out = daily.since_mark(bars.c, marked, bars.day)
    last = bars.day == bars.day[at_day(bars)]
    before, after = last & (bars.ny_minute < 600), last & (bars.ny_minute >= 600)
    assert np.isnan(out[before]).all()
    assert np.unique(out[after]).tolist() == [bars.c[last & marked][0]]


def at_day(bars):
    """Index of some bar in the middle of the sample, on a full day."""
    return int(np.flatnonzero(bars.ny_minute == 600)[10])


def test_value_of_the_previous_day(bars):
    closes = bars.ny_minute == 960
    out = daily.previous_day_mark(bars.c, closes, bars.day)
    i = at_day(bars)
    previous = np.unique(bars.day[bars.day < bars.day[i]])[-1]
    assert out[i] == bars.c[(bars.day == previous) & closes][0]


def test_range_of_a_window_is_known_only_after_it_ends(bars):
    window = (bars.ny_minute > 180) & (bars.ny_minute <= 300)
    high, low = daily.window_range(bars, window, end=bars.ny_minute == 300)
    i = at_day(bars)
    same = bars.day == bars.day[i]
    assert np.isnan(high[same & (bars.ny_minute < 300)]).all()
    assert high[i] == bars.h[same & window].max()
    assert low[i] == bars.l[same & window].min()


def test_a_window_with_missing_data_has_no_range():
    m1 = random_market(10)
    hole = datetime(2025, 1, 8, 9, 0, tzinfo=UTC)
    m1 = m1.filter(~m1["t"].is_between(hole, hole + timedelta(minutes=59)))
    bars = resample(m1, "X", 30)
    window = (bars.ny_minute > 180) & (bars.ny_minute <= 300)  # 03:00-05:00 New York is 08:00-10:00 UTC
    high, _ = daily.window_range(bars, window, end=bars.ny_minute == 300, bars_expected=4)
    broken = bars.day == datetime(2025, 1, 8).toordinal()  # noqa: DTZ001
    assert np.isnan(high[broken]).all()
    assert not np.isnan(high[(bars.day == datetime(2025, 1, 9).toordinal()) & (bars.ny_minute > 300)]).any()  # noqa: DTZ001
