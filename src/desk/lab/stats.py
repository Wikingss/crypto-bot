"""Statistics that keep the lab honest.

The unit of evidence is the trading day, never the trade: trades of one day share the same market,
so counting them separately would overstate what is known.

The question "did anything in the whole registry earn, or was it luck?" is answered by `multiplicity`
(Hansen's test for superior predictive ability, 2005, and the step-down p-values of Romano & Wolf,
2016), because it learns the dependence between trials from the data. The deflated Sharpe ratio
(Bailey & Lopez de Prado, 2014) and the probability of backtest overfitting (Bailey, Borwein, Lopez de
Prado & Zhu, 2015) are reported beside it: the second one alone would pass a worthless grid as long
as it is padded with configurations that costs have killed.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from statistics import NormalDist

import numpy as np

from desk.quant.bars import Floats, Ints

TRADING_DAYS = 252
_NORMAL = NormalDist()
_EULER = 0.5772156649015329


@dataclass(frozen=True)
class Moments:
    n: int
    mean: float
    sharpe: float
    """Per observation, not annualised."""
    skew: float
    kurtosis: float
    """Plain kurtosis: 3 for the normal distribution."""


def moments(x: Floats) -> Moments:
    if x.size < 2:
        return Moments(x.size, float(x.mean()) if x.size else 0.0, 0.0, 0.0, 3.0)
    mean, sd = float(x.mean()), float(x.std(ddof=1))
    if sd < 1e-12:
        return Moments(x.size, mean, 0.0, 0.0, 3.0)
    z = (x - mean) / x.std()
    return Moments(x.size, mean, mean / sd, float((z**3).mean()), float((z**4).mean()))


def _uncertainty(sharpe: float, skew: float, kurtosis: float) -> float:
    return float(np.sqrt(max(1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2, 1e-12)))


def psr(sharpe: float, n: int, *, skew: float, kurtosis: float, benchmark: float = 0.0) -> float:
    """Probability that the true Sharpe ratio exceeds the benchmark. All ratios per observation."""
    if n < 2:
        return 0.0
    return _NORMAL.cdf((sharpe - benchmark) * np.sqrt(n - 1) / _uncertainty(sharpe, skew, kurtosis))


def expected_max_sharpe(variance: float, trials: int) -> float:
    """Sharpe ratio that the luckiest of `trials` worthless strategies is expected to show."""
    if trials < 2:
        return 0.0
    a = _NORMAL.inv_cdf(1 - 1 / trials)
    b = _NORMAL.inv_cdf(1 - 1 / (trials * np.e))
    return float(np.sqrt(variance) * ((1 - _EULER) * a + _EULER * b))


def dsr(x: Floats, trials: int) -> float:
    """Deflated Sharpe ratio: `psr` against the best result that luck alone would have produced.

    The spread of the trials' Sharpe ratios is taken as 1/n, its value when none of them has an edge.
    Measuring it on the trials, as the original paper does, lets hopeless trials raise the bar until
    even an excellent strategy fails.
    """
    m = moments(x)
    hurdle = expected_max_sharpe(1 / max(m.n, 1), trials)
    return psr(m.sharpe, m.n, skew=m.skew, kurtosis=m.kurtosis, benchmark=hurdle)


def min_track_record(
    sharpe: float, *, skew: float, kurtosis: float, benchmark: float = 0.0, confidence: float = 0.95
) -> float:
    """Observations needed before a Sharpe ratio of this size proves anything."""
    if sharpe <= benchmark:
        return float("inf")
    z = _NORMAL.inv_cdf(confidence)
    return 1 + (_uncertainty(sharpe, skew, kurtosis) * z / (sharpe - benchmark)) ** 2


@dataclass(frozen=True)
class Overfitting:
    probability: float
    """How often the winner of one half of the days ends in the lower half of the field in the other."""
    loss: float
    """How often that winner loses money in the other half."""


def pbo(results: Floats, *, blocks: int = 16) -> Overfitting:
    """Probability of backtest overfitting by combinatorially symmetric cross-validation.

    `results` holds one row per day and one column per configuration. Every way to split the blocks
    in halves is tried.
    """
    days, configurations = results.shape
    if configurations < 2 or blocks % 2 or days < 2 * blocks:
        raise ValueError("CSCV wymaga co najmniej 2 konfiguracji, parzystej liczby blokow i dosc dni")
    size = days // blocks
    cut = results[: size * blocks].reshape(blocks, size, configurations)
    total, square = cut.sum(axis=1), (cut**2).sum(axis=1)
    half, below, lost = size * blocks // 2, 0, 0
    splits = list(combinations(range(blocks), blocks // 2))

    def sharpes(index: list[int]) -> Floats:
        mean = total[index].sum(axis=0) / half
        spread = np.sqrt(np.maximum(square[index].sum(axis=0) / half - mean**2, 0.0))
        ratio: Floats = np.divide(mean, spread, out=np.zeros_like(mean), where=spread > 1e-12)
        return ratio

    for chosen in splits:
        rest = [b for b in range(blocks) if b not in chosen]
        winner = int(np.argmax(sharpes(list(chosen))))
        outside = sharpes(rest)
        rank = (np.sum(outside < outside[winner]) + 0.5 * np.sum(outside == outside[winner]) + 0.5) / (
            configurations + 1
        )
        below += rank <= 0.5
        lost += outside[winner] < 0
    return Overfitting(below / len(splits), lost / len(splits))


def best_block(x: Floats) -> float:
    """Mean block length for the stationary bootstrap (Politis & White 2004, corrected 2009)."""
    n = x.size
    e = x - x.mean()
    if n < 20 or float(e @ e) / n < 1e-24:
        return 1.0
    quiet = max(5, int(np.sqrt(np.log10(n))))
    longest = int(np.ceil(np.sqrt(n))) + quiet
    covariance = np.array([e[k:] @ e[: n - k] / n for k in range(longest + 1)])
    small = np.abs(covariance[1:] / covariance[0]) < 2 * np.sqrt(np.log10(n) / n)
    # the last lag that matters is the one before the first long run of small correlations
    last = next((j for j in range(longest - quiet + 1) if small[j : j + quiet].all()), None)
    if last is None:
        last = int(np.flatnonzero(~small).max()) + 1
    reach = min(2 * max(last, 1), longest)
    lag = np.arange(-reach, reach + 1)
    weight = np.where(np.abs(lag) <= reach / 2, 1.0, 2 * (1 - np.abs(lag) / reach))
    near = covariance[np.abs(lag)]
    slope, level = float((weight * np.abs(lag) * near).sum()), float((weight * near).sum())
    best = (slope**2 / level**2 * n) ** (1 / 3)
    return float(np.clip(best, 1.0, np.ceil(min(3 * np.sqrt(n), n / 3))))


def long_run_sd(x: Floats, block: float) -> Floats:
    """Deviation of the mean times sqrt(n), column by column, as the stationary bootstrap sees it."""
    n = x.shape[0]
    e = x - x.mean(axis=0)
    total = (e**2).mean(axis=0)
    stay = 1 - 1 / block
    for lag in range(1, n):
        weight = (n - lag) / n * stay**lag + lag / n * stay ** (n - lag)
        if weight >= 1e-7:
            total = total + 2 * weight * (e[lag:] * e[:-lag]).sum(axis=0) / n
    return np.asarray(np.sqrt(np.maximum(total, 0.0)), dtype=np.float64)


@dataclass(frozen=True)
class Multiplicity:
    spa: float
    """p-value of "no trial in the registry earns anything"."""
    t: Floats
    """Mean of every trial over its error; neighbouring days are allowed to be correlated."""
    adjusted: Floats
    """p-value of "this trial earns nothing", corrected for all other trials."""
    block: float


def multiplicity(x: Floats, *, block: float | None = None, draws: int = 5000, seed: int = 0) -> Multiplicity:
    """Test all trials at once. `x` holds net daily results: one row per day, one column per trial."""
    n, trials = x.shape
    if block is None:
        block = max(5.0, *(best_block(x[:, k]) for k in range(trials)))
    mean, sd = x.mean(axis=0), long_run_sd(x, block)
    active = sd > 1e-12
    scale = np.where(active, np.sqrt(n) / np.where(active, sd, 1.0), 0.0)
    t = mean * scale
    # trials far below zero cannot be the best one, so they do not raise the bar for the others
    centre = np.where(t >= -np.sqrt(2 * np.log(np.log(n))), mean, 0.0)
    best = max(0.0, float(t.max()))
    order = np.argsort(-t, kind="stable")
    rng = np.random.default_rng(seed)
    beaten, exceed = 0, np.zeros(trials)
    for start in range(0, draws, 250):
        means = _resampled_means(x, block, min(250, draws - start), rng)
        beaten += int((np.maximum(((means - centre) * scale).max(axis=1), 0.0) >= best).sum())
        z = np.where(active, (means - mean) * scale, -np.inf)[:, order]
        # the largest value among this trial and all weaker ones
        rest = np.maximum.accumulate(z[:, ::-1], axis=1)[:, ::-1]
        exceed += (rest >= t[order]).sum(axis=0)
    adjusted = np.empty(trials)
    adjusted[order] = np.maximum.accumulate((1 + exceed) / (draws + 1))
    adjusted[~active] = 1.0
    return Multiplicity((1 + beaten) / (draws + 1), t, adjusted, block)


def _resampled_means(x: Floats, block: float, draws: int, rng: np.random.Generator) -> Floats:
    """Column means of stationary bootstrap samples: runs of days whose length is random."""
    n = x.shape[0]
    jump = rng.random((draws, n)) < 1 / block
    jump[:, 0] = True
    day = np.arange(n)
    last = np.maximum.accumulate(np.where(jump, day, 0), axis=1)
    index = (np.take_along_axis(rng.integers(0, n, (draws, n)), last, axis=1) + day - last) % n
    flat = (index + np.arange(draws)[:, None] * n).ravel()
    count = np.bincount(flat, minlength=draws * n).reshape(draws, n)
    return np.asarray(count @ x / n, dtype=np.float64)


def bootstrap_mean(
    x: Floats, *, block: int = 10, draws: int = 5000, level: float = 0.95, seed: int = 0
) -> tuple[float, float, float]:
    """Interval for the mean and the one-sided p-value of "the mean is not above zero".

    Whole blocks of neighbouring days are drawn (circular block bootstrap), so clusters of good
    and bad days stay together.
    """
    n = x.size
    if n < 2 * block:
        return float("-inf"), float("inf"), 1.0
    rng = np.random.default_rng(seed)
    count = -(-n // block)
    # sum of every block starting at i, wrapping around the end of the sample
    running = np.concatenate(([0.0], np.cumsum(np.concatenate((x, x[:block])))))
    sums = running[block : block + n] - running[:n]
    means = np.empty(draws)
    for start in range(0, draws, 500):
        size = min(500, draws - start)
        means[start : start + size] = sums[rng.integers(0, n, (size, count))].sum(axis=1) / (count * block)
    low, high = np.quantile(means, [(1 - level) / 2, (1 + level) / 2])
    p = (1 + np.sum(means - x.mean() >= x.mean())) / (draws + 1)
    return float(low), float(high), float(p)


def max_drawdown(results: Floats) -> float:
    """Deepest fall of the running sum from its peak; the start counts as a peak."""
    if not results.size:
        return 0.0
    curve = np.concatenate(([0.0], np.cumsum(results)))
    return float((np.maximum.accumulate(curve) - curve).max())


def profit_factor(results: Floats) -> float:
    if not results.size:
        return float("nan")
    lost = -float(results[results < 0].sum())
    won = float(results[results > 0].sum())
    return won / lost if lost > 0 else float("inf")


def by_day(results: Floats, day: Ints, days: Ints) -> Floats:
    """Sum of results for each trading day in `days` (sorted). Days without trades count as zero."""
    where = np.searchsorted(days, day)
    if day.size and (where.max() >= days.size or (days[np.minimum(where, days.size - 1)] != day).any()):
        raise ValueError("transakcja spoza kalendarza dni")
    return np.asarray(np.bincount(where, weights=results, minlength=days.size), dtype=np.float64)
