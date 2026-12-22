"""Trading calendar and broker server clock."""

from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pytest

from desk.clock import (
    FLAT_BY,
    NEW_YORK,
    SERVER_ZONES,
    ClockError,
    detect_server_zone,
    flat_deadline,
    flat_deadlines,
    is_market_open,
    is_session,
    server_offset,
    trading_day,
)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (utc(2026, 1, 14, 21, 59), date(2026, 1, 14)),  # 16:59 in New York, winter
        (utc(2026, 1, 14, 22, 0), date(2026, 1, 15)),  # 17:00 rolls the day
        (utc(2026, 7, 14, 20, 59), date(2026, 7, 14)),  # summer: one hour earlier in UTC
        (utc(2026, 7, 14, 21, 0), date(2026, 7, 15)),
        (utc(2026, 1, 11, 23, 30), date(2026, 1, 12)),  # Sunday evening belongs to Monday
    ],
)
def test_trading_day_rolls_at_five_pm_new_york(moment, expected):
    assert trading_day(moment) == expected


def test_everything_must_be_flat_before_the_rollover_in_both_seasons():
    assert flat_deadline(date(2026, 1, 14)) == utc(2026, 1, 14, 21, 45)
    assert flat_deadline(date(2026, 7, 14)) == utc(2026, 7, 14, 20, 45)


@pytest.mark.parametrize(
    ("moment", "is_open"),
    [
        (utc(2026, 1, 14, 15, 0), True),  # Wednesday
        (utc(2026, 1, 14, 22, 30), False),  # daily pause 17:00-18:00 New York
        (utc(2026, 1, 14, 23, 0), True),
        (utc(2026, 1, 16, 21, 59), True),  # Friday, last minute
        (utc(2026, 1, 16, 23, 30), False),  # Friday evening
        (utc(2026, 1, 17, 12, 0), False),  # Saturday
        (utc(2026, 1, 18, 22, 59), False),  # Sunday 17:59
        (utc(2026, 1, 18, 23, 0), True),  # Sunday 18:00
    ],
)
def test_market_hours(moment, is_open):
    assert is_market_open(moment) is is_open


def test_server_offset_is_rounded_to_a_real_timezone_step():
    now = utc(2026, 1, 14, 15, 0, 10)
    tick = now.timestamp() + 2 * 3600 - 3  # GMT+2 server, quote three seconds old
    assert server_offset(tick, now) == timedelta(hours=2)


def test_stale_quote_cannot_calibrate_the_clock():
    now = utc(2026, 1, 14, 15, 0)
    with pytest.raises(ClockError, match="nieaktualn"):
        server_offset(now.timestamp() + 2 * 3600 - 400, now)


def _gold_minutes(year: int) -> np.ndarray:
    """UTC epoch of every fifth minute in which gold trades during one year."""
    t = np.arange(utc(year, 1, 1).timestamp(), utc(year + 1, 1, 1).timestamp(), 300)
    return np.array([x for x in t if is_market_open(datetime.fromtimestamp(x, UTC))])


@pytest.fixture(scope="module")
def gold_year() -> np.ndarray:
    return _gold_minutes(2025)


@pytest.mark.parametrize("name", ["NY+7", "Europe/Athens", "UTC", "UTC+3"])
def test_server_timezone_rule_is_recognised_from_the_daily_pause(name, gold_year):
    zone = SERVER_ZONES[name]
    server_times = zone.from_utc(gold_year)
    found = detect_server_zone(server_times)
    # a full year contains the weeks when US and EU clocks disagree, so the rule is unambiguous
    assert found.name == name
    np.testing.assert_array_equal(found.to_utc(server_times), gold_year)


def test_unknown_server_clock_is_an_error_not_a_guess(gold_year):
    with pytest.raises(ClockError, match="strefy"):
        detect_server_zone(gold_year + 1234 * 60)


@pytest.mark.parametrize(
    ("day", "name"),
    [
        (date(2024, 1, 15), "Martin Luther King"),
        (date(2024, 2, 19), "Presidents"),
        (date(2024, 3, 29), "Good Friday"),
        (date(2024, 5, 27), "Memorial"),
        (date(2024, 6, 19), "Juneteenth"),
        (date(2020, 7, 3), "Independence Day observed on Friday"),
        (date(2021, 7, 5), "Independence Day observed on Monday"),
        (date(2024, 7, 3), "eve of Independence Day"),
        (date(2024, 9, 2), "Labor"),
        (date(2024, 11, 28), "Thanksgiving"),
        (date(2024, 11, 29), "day after Thanksgiving"),
        (date(2024, 12, 24), "Christmas Eve"),
        (date(2024, 12, 31), "New Year's Eve"),
    ],
)
def test_on_us_holidays_positions_are_closed_before_the_early_end(day, name):
    assert flat_deadline(day) == datetime.combine(day, time(12, 45), NEW_YORK).astimezone(UTC), name


@pytest.mark.parametrize(
    "day", [date(2019, 6, 19), date(2024, 1, 16), date(2024, 7, 5), date(2024, 11, 27), date(2025, 4, 17)]
)
def test_ordinary_days_run_until_the_usual_deadline(day):
    assert flat_deadline(day) == datetime.combine(day, FLAT_BY, NEW_YORK).astimezone(UTC)


def test_deadlines_for_many_days_match_the_single_day_function():
    days = np.array(
        [date(2024, 7, 3).toordinal(), date(2024, 7, 5).toordinal(), date(2024, 1, 5).toordinal()]
    )
    expected = [round(flat_deadline(date.fromordinal(int(d))).timestamp() * 1e6) for d in days]
    assert flat_deadlines(days).tolist() == expected


def test_sessions_leave_out_weekends_and_the_days_on_which_markets_stay_shut():
    closed = {date(2026, 12, 25), date(2027, 1, 1), date(2027, 3, 26), date(2026, 12, 26), date(2026, 12, 27)}
    assert not any(is_session(d) for d in closed)
    assert is_session(date(2026, 12, 24))  # short, but it is a session
    assert is_session(date(2027, 1, 18))
