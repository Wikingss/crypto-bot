"""Statistics against self-deception, checked against published examples and simulated truth."""

import numpy as np
import pytest

from desk.lab import stats


def test_deflated_sharpe_reproduces_the_example_of_its_authors():
    # Bailey & Lopez de Prado (2014): annual Sharpe 2.5 over 1250 days, skewness -3, kurtosis 10,
    # variance of the annual Sharpe ratios across trials 1/2
    per_day = 2.5 / np.sqrt(250)
    hurdle = stats.expected_max_sharpe(variance=0.5 / 250, trials=100)
    assert hurdle == pytest.approx(0.1132, abs=1e-4)
    assert stats.psr(per_day, 1250, skew=-3, kurtosis=10, benchmark=hurdle) == pytest.approx(0.9004, abs=1e-3)
    fewer = stats.expected_max_sharpe(variance=0.5 / 250, trials=46)
    assert stats.psr(per_day, 1250, skew=-3, kurtosis=10, benchmark=fewer) == pytest.approx(0.9505, abs=1e-3)


def test_one_trial_needs_no_deflation():
    assert stats.expected_max_sharpe(variance=0.01, trials=1) == 0.0


def test_track_record_needed_for_a_sharpe_of_one():
    # normal returns, 95 % confidence that the true Sharpe is above zero: about 680 days
    days = stats.min_track_record(1 / np.sqrt(252), skew=0, kurtosis=3)
    assert 675 <= days <= 690
    assert stats.min_track_record(-0.1, skew=0, kurtosis=3) == np.inf


def test_moments_of_a_sample():
    x = np.random.default_rng(1).normal(0.1, 1.0, 200_000)
    m = stats.moments(x)
    assert m.sharpe == pytest.approx(0.1, abs=0.01)
    assert m.skew == pytest.approx(0.0, abs=0.03)
    assert m.kurtosis == pytest.approx(3.0, abs=0.05)


def test_a_constant_series_has_no_sharpe():
    assert stats.moments(np.zeros(50)).sharpe == 0.0


def test_overfitting_probability_of_pure_noise_is_about_one_half():
    noise = [stats.pbo(np.random.default_rng(s).normal(size=(1600, 20)), blocks=10) for s in range(12)]
    assert np.mean(noise) == pytest.approx(0.5, abs=0.12)


def test_overfitting_probability_of_a_real_edge_is_near_zero():
    x = np.random.default_rng(5).normal(size=(1600, 20))
    x[:, 7] += 0.25
    assert stats.pbo(x, blocks=10) < 0.02


def test_idle_configurations_do_not_break_the_overfitting_test():
    x = np.random.default_rng(5).normal(size=(800, 5))
    x[:, 2] = 0.0
    assert 0.0 <= stats.pbo(x, blocks=8) <= 1.0


def test_bootstrap_interval_covers_the_true_mean_as_often_as_promised():
    rng = np.random.default_rng(11)
    hits = 0
    for i in range(150):
        shock = rng.normal(size=501)
        x = 0.05 + shock[1:] + 0.4 * shock[:-1]  # neighbouring days are correlated
        low, high, _ = stats.bootstrap_mean(x, block=10, draws=400, level=0.9, seed=i)
        hits += low <= 0.05 <= high
    assert 0.80 <= hits / 150 <= 0.97


def test_bootstrap_p_value_separates_edge_from_noise():
    rng = np.random.default_rng(2)
    assert stats.bootstrap_mean(rng.normal(0.2, 1, 1000), seed=1)[2] < 0.01
    assert stats.bootstrap_mean(rng.normal(0.0, 1, 1000), seed=1)[2] > 0.05


def test_drawdown_is_measured_from_the_running_peak_including_the_start():
    assert stats.max_drawdown(np.array([-1.0, 2.0, -1.5, -1.0, 3.0])) == pytest.approx(2.5)
    assert stats.max_drawdown(np.array([-1.0])) == pytest.approx(1.0)
    assert stats.max_drawdown(np.array([])) == 0.0


def test_profit_factor():
    assert stats.profit_factor(np.array([2.0, -1.0, 1.0])) == pytest.approx(3.0)
    assert stats.profit_factor(np.array([1.0])) == np.inf
    assert np.isnan(stats.profit_factor(np.array([])))


def test_daily_results_include_the_days_without_trades():
    days = np.array([10, 11, 12, 13])
    out = stats.by_day(np.array([1.0, 0.5, -1.0]), np.array([11, 11, 13]), days)
    assert out.tolist() == [0.0, 1.5, 0.0, -1.0]


def test_a_trade_on_an_unknown_day_is_an_error():
    with pytest.raises(ValueError, match="dni"):
        stats.by_day(np.array([1.0]), np.array([99]), np.array([10, 11]))
