"""A desk that waits for prices in vain, or gets them too late, has to say so."""

from datetime import UTC, datetime, timedelta

import pytest

from desk.domain import Quote
from desk.pulse import Pulse

NOW = datetime(2026, 11, 11, 15, tzinfo=UTC)


def awake(_: datetime) -> bool:
    return True


def asleep(_: datetime) -> bool:
    return False


def feel(pulse: Pulse, seconds: int, *, late: float = 0.0, every: int = 1, start: int = 0) -> None:
    """Look every second at a market with a new price every so many seconds, each `late` when it is new."""
    for second in range(start, start + seconds):
        came = NOW + timedelta(seconds=second - second % every - late)
        pulse.look(Quote("GOLD", 3600.0, 3600.2, came), NOW + timedelta(seconds=second), awake)


def test_fresh_prices_are_no_trouble():
    pulse = Pulse()
    feel(pulse, 60, late=0.5)
    assert pulse.trouble == ""


def test_a_slow_market_is_no_trouble():
    """A price may become old. It must only not be old when it comes."""
    pulse = Pulse()
    feel(pulse, 600, every=50)
    assert pulse.trouble == ""


@pytest.mark.parametrize(("late", "trouble"), [(9, False), (11, True), (900, True)])
def test_prices_that_are_old_when_they_come_mean_that_a_clock_is_wrong(late, trouble):
    pulse = Pulse()
    feel(pulse, 10, late=late)
    assert (f"{late} s" in pulse.trouble) == trouble
    assert ("zegar" in pulse.trouble) == trouble


def test_prices_that_became_old_while_the_desk_was_busy_say_nothing():
    pulse = Pulse()
    for start in range(0, 300, 30):
        feel(pulse, 1, start=start, late=15)
    assert pulse.trouble == ""


def test_the_first_price_after_a_lost_connection_may_be_old():
    pulse = Pulse()
    feel(pulse, 5)
    feel(pulse, 2, start=5, late=40, every=5)
    assert pulse.trouble == ""


def test_a_late_price_now_and_then_is_no_trouble():
    pulse = Pulse()
    for start in range(0, 60, 6):
        feel(pulse, 5, start=start)
        feel(pulse, 1, start=start + 5, late=15)
    assert pulse.trouble == ""


def test_the_trouble_ends_with_the_first_fresh_price():
    pulse = Pulse()
    feel(pulse, 100, late=20)
    assert pulse.lasts(NOW + timedelta(seconds=100)) > timedelta(seconds=90)
    feel(pulse, 1, start=100)
    assert (pulse.trouble, pulse.lasts(NOW + timedelta(seconds=101))) == ("", timedelta(0))


def test_silence_is_trouble_only_while_the_market_is_usually_awake():
    pulse = Pulse()
    feel(pulse, 1)
    old = Quote("GOLD", 3600.0, 3600.2, NOW)
    pulse.look(old, NOW + timedelta(minutes=4), awake)
    assert pulse.trouble == ""
    pulse.look(old, NOW + timedelta(minutes=6), awake)
    assert "od 6 min" in pulse.trouble
    pulse.look(None, NOW + timedelta(minutes=20), awake)
    assert "od 20 min" in pulse.trouble
    assert pulse.lasts(NOW + timedelta(minutes=20)) == timedelta(minutes=14)
    pulse.look(old, NOW + timedelta(minutes=21), asleep)
    assert (pulse.trouble, pulse.lasts(NOW + timedelta(minutes=21))) == ("", timedelta(0))


def test_a_market_without_a_single_price():
    pulse = Pulse()
    pulse.look(None, NOW, awake)
    assert pulse.trouble == ""
    pulse.look(None, NOW + timedelta(minutes=6), awake)
    assert "od 6 min" in pulse.trouble
