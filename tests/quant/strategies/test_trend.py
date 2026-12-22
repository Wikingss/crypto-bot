"""Hourly trend: in while the fast average is on the right side of the slow one, out by the evening."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from desk.quant.bars import MINUTE, Bars, resample, to_micros
from desk.quant.strategies.trend import HourlyTrend
from tests.quant.market import random_market


def _path(drift: float, days: int = 200) -> Bars:
    """Hourly bars that climb or fall steadily, with real trading hours."""
    bars = resample(random_market(days=days, seed=3), "XAUUSD", 60)
    return _with_closes(bars, 2000 + drift * np.arange(len(bars)))


def _with_closes(bars: Bars, c: np.ndarray) -> Bars:
    o = np.concatenate(([c[0]], c[:-1]))
    return replace(bars, o=o, h=np.maximum(o, c) + 1, l=np.minimum(o, c) - 1, c=c)


def test_a_steady_trend_is_entered_once_a_day_after_the_reopening_and_left_by_the_evening():
    bars = _path(+0.5)
    plan = HourlyTrend(allow="BOTH").decide(bars)
    late = bars.day > bars.day[0] + 40
    wanted = np.flatnonzero((plan.side != 0) & late)
    assert wanted.size > 50
    assert (plan.side[wanted] == 1).all()
    assert (bars.ny_minute[wanted] == -4 * 60).all()  # 20:00 New York, when the spread has calmed down
    assert np.unique(bars.day[wanted]).size == wanted.size
    end = bars.ny_minute[wanted] + (plan.hold_until - bars.close_time)[wanted] / MINUTE
    assert (end == 16 * 60).all()
    assert np.isnan(plan.target[wanted]).all()


def test_a_cross_during_the_day_turns_the_position():
    bars = _path(+0.5)
    turn = int(np.flatnonzero((bars.ny_minute == 5 * 60) & (bars.day > bars.day[0] + 60))[0])
    c = bars.c.copy()
    c[turn:] = c[turn] - 5.0 * np.arange(c.size - turn)
    bent = _with_closes(bars, c)
    plan = HourlyTrend(allow="BOTH").decide(bent)
    same_day = np.flatnonzero((bent.day == bent.day[turn]) & (plan.side == -1))
    assert same_day.size == 1
    k = int(same_day[0])
    assert turn < k <= turn + 9
    assert plan.exit_long[k - 1 : k + 1].tolist() == [False, True]
    assert plan.exit_short[k - 1 : k + 1].tolist() == [True, False]


@pytest.mark.parametrize(
    ("drift", "allow", "side"), [(-0.5, "LONG", 0), (-0.5, "DRIFT", -1), (0.5, "DRIFT", 1)]
)
def test_direction_can_be_limited(drift, allow, side):
    bars = _path(drift, days=260)
    plan = HourlyTrend(allow=allow).decide(bars)
    known = bars.day > bars.day[0] + 190
    assert set(plan.side[known].tolist()) == ({0} if side == 0 else {0, side})


def test_a_bounce_against_the_long_drift_is_not_traded():
    bars = _path(-0.5, days=260)
    c = bars.c.copy()
    c[-60:] = c[-61] + 2.0 * np.arange(1, 61)  # a few days up after months down
    bent = _with_closes(bars, c)
    assert (HourlyTrend(allow="BOTH").decide(bent).side[-40:] == 1).any()
    assert not (HourlyTrend(allow="DRIFT").decide(bent).side[-40:] == 1).any()


def test_an_unknown_direction_is_refused():
    with pytest.raises(ValueError, match="kierunek"):
        HourlyTrend(allow="SHORT")


def test_stop_is_one_and_a_half_average_ranges():
    bars = _path(+0.5)
    plan = HourlyTrend().decide(bars)
    k = int(np.flatnonzero(plan.side)[-1])
    # every bar is 0.5 from open to close plus one on both ends
    assert plan.stop[k] == pytest.approx(1.5 * 2.5)
    assert bars.close_time[k] > to_micros(datetime(2025, 1, 5, tzinfo=UTC) + timedelta(days=100))
