"""Indicators use a fixed window of the past, so the lab and the live desk get equal numbers."""

import numpy as np
import pytest

from desk.quant import indicators as ind


def test_rolling_mean_and_its_warm_up():
    out = ind.sma(np.array([1.0, 2, 3, 4]), 3)
    assert np.isnan(out[:2]).all()
    assert out[2:].tolist() == [2.0, 3.0]


def test_true_range_includes_gaps():
    h, low, c = np.array([10.0, 15]), np.array([9.0, 14]), np.array([9.5, 14.5])
    tr = ind.true_range(h, low, c)
    assert tr.tolist() == [1.0, 5.5]


def test_efficiency_ratio_is_one_for_a_straight_line_and_low_for_noise():
    line = np.arange(50, dtype=float)
    zigzag = np.tile([0.0, 1.0], 25)
    assert ind.efficiency_ratio(line, 10)[-1] == pytest.approx(1.0)
    assert ind.efficiency_ratio(zigzag, 10)[-1] == pytest.approx(0.0)


def test_efficiency_ratio_of_a_flat_market_is_zero_not_nan():
    assert ind.efficiency_ratio(np.ones(30), 10)[-1] == 0.0


def test_channel_excludes_the_current_bar():
    high = np.array([1.0, 5, 2, 9])
    # a breakout means exceeding the previous bars, not itself
    assert ind.previous_high(high, 2)[3] == 5.0


def test_percent_rank_compares_with_the_past_window():
    x = np.array([1.0, 2, 3, 4, 0])
    rank = ind.percent_rank(x, 4)
    assert rank[3] == pytest.approx(1.0)
    assert rank[4] == pytest.approx(0.25)


def test_zscore_of_constant_input_is_zero():
    assert ind.zscore(np.ones(20), 5)[-1] == 0.0


def test_day_open_and_running_mean_restart_every_day():
    day = np.array([1, 1, 1, 2, 2])
    x = np.array([10.0, 20, 30, 100, 200])
    assert ind.first_of_group(x, day).tolist() == [10, 10, 10, 100, 100]
    assert ind.running_mean_of_group(x, day).tolist() == [10, 15, 20, 100, 150]


@pytest.mark.parametrize("n", [5, 20, 60])
def test_every_window_function_depends_only_on_its_window(n):
    rng = np.random.default_rng(3)
    x = np.cumsum(rng.normal(size=400)) + 100
    for f in (ind.sma, ind.rolling_std, ind.zscore, ind.efficiency_ratio, ind.percent_rank):
        full = f(x, n)
        tail = f(x[-(n + 1) :], n)
        assert tail[-1] == pytest.approx(full[-1], rel=1e-9, abs=1e-9), f.__name__
