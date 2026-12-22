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
    noise = [
        stats.pbo(np.random.default_rng(s).normal(size=(1600, 20)), blocks=10).probability for s in range(12)
    ]
    assert np.mean(noise) == pytest.approx(0.5, abs=0.12)


def test_overfitting_probability_of_a_real_edge_is_near_zero():
    x = np.random.default_rng(5).normal(size=(1600, 20))
    x[:, 7] += 0.25
    result = stats.pbo(x, blocks=10)
    assert result.probability < 0.02
    assert result.loss < 0.02


def test_idle_configurations_do_not_break_the_overfitting_test():
    x = np.random.default_rng(5).normal(size=(800, 5))
    x[:, 2] = 0.0
    assert 0.0 <= stats.pbo(x, blocks=8).probability <= 1.0


# 16 days, 4 configurations, the last of which never trades. Solved by hand and by two other programs.
_SMALL = np.array(
    [
        [3, -1, 1, 0], [-1, 2, 0, 0], [2, -2, 1, 0], [1, 1, -1, 0],
        [-2, 3, 1, 0], [1, -1, 2, 0], [-3, 2, -1, 0], [1, 1, 1, 0],
        [4, -2, 0, 0], [-1, 1, -2, 0], [2, -3, 1, 0], [0, 2, 1, 0],
        [-1, 4, -1, 0], [-2, -1, 2, 0], [1, 2, 1, 0], [-2, 1, 0, 0],
    ],
    dtype=np.float64,
)  # fmt: skip


@pytest.mark.parametrize(("columns", "probability"), [(4, 1 / 3), (3, 1.0)])
def test_overfitting_probability_of_a_small_table(columns, probability):
    result = stats.pbo(_SMALL[:, :columns], blocks=4)
    assert result.probability == pytest.approx(probability)
    assert result.loss == pytest.approx(1 / 3)


def _lcg(n: int, seed: int) -> np.ndarray:
    """Park & Miller's generator: the same numbers in every language and library version."""
    out = np.empty(n)
    for i in range(n):
        seed = 16807 * seed % 2147483647
        out[i] = seed / 2147483647
    return out


def test_block_length_and_long_run_variance_of_a_correlated_series():
    shock = _lcg(500, 12345) - 0.5
    x = shock.copy()
    for i in range(1, 500):
        x[i] += 0.5 * x[i - 1]
    # the authors' definition taken literally; the package arch counts one lag more and says 9.07
    assert stats.best_block(x) == pytest.approx(7.552042, abs=1e-5)
    assert stats.best_block(shock) == 1.0  # white noise needs no blocks
    assert stats.long_run_sd(x[:, None], block=10)[0] ** 2 == pytest.approx(0.3158085, abs=1e-6)


def test_multiple_testing_reproduces_an_independent_implementation():
    noise = _lcg(2500, 777).reshape(500, 5) - 0.5
    x = noise + 0.5 * (_lcg(500, 4242)[:, None] - 0.5) + np.array([0.05, 0.02, 0.0, -0.03, -0.10])
    result = stats.multiplicity(x, block=10, draws=20_000)
    np.testing.assert_allclose(result.t, [3.628847, 0.392645, 0.715889, -1.257030, -5.668115], atol=1e-5)
    assert result.spa == pytest.approx(0.0003, abs=0.002)
    np.testing.assert_allclose(result.adjusted, [0.0004, 0.692, 0.602, 0.985, 1.0], atol=0.015)


def test_the_best_of_many_worthless_trials_is_not_significant():
    p = [
        stats.multiplicity(np.random.default_rng(i).normal(size=(750, 30)), draws=400, seed=i).spa
        for i in range(60)
    ]
    assert np.mean(np.array(p) <= 0.1) <= 0.2


def test_hopeless_trials_do_not_hide_a_good_one():
    x = np.random.default_rng(3).normal(size=(1250, 40))
    x[:, 1:] -= 0.15
    x[:, 0] += 0.12
    result = stats.multiplicity(x, draws=2000)
    assert result.spa < 0.02
    assert result.adjusted[0] < 0.02
    assert (result.adjusted[1:] > 0.5).all()


def test_a_trial_without_trades_counts_but_proves_nothing():
    x = np.random.default_rng(3).normal(size=(500, 3))
    x[:, 1] = 0.0
    result = stats.multiplicity(x, draws=300)
    assert result.t[1] == 0.0
    assert result.adjusted[1] == 1.0


def test_deflation_does_not_depend_on_how_bad_the_other_trials_were():
    x = np.random.default_rng(8).normal(0.08, 1, 1250)
    one, many = stats.dsr(x, trials=1), stats.dsr(x, trials=80)
    m = stats.moments(x)
    assert one == pytest.approx(stats.psr(m.sharpe, m.n, skew=m.skew, kurtosis=m.kurtosis))
    assert many < one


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
