"""Statistics that keep the lab honest.

The unit of evidence is the trading day, never the trade: trades of one day share the same market,
so counting them separately would overstate what is known. Formulas: Bailey & Lopez de Prado,
"The Sharpe Ratio Efficient Frontier" (2012) and "The Deflated Sharpe Ratio" (2014); Bailey, Borwein,
Lopez de Prado & Zhu, "The Probability of Backtest Overfitting" (2015).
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


def dsr(x: Floats, trial_sharpes: Floats) -> float:
    """Deflated Sharpe ratio: `psr` against the best result that luck alone would have produced."""
    m = moments(x)
    hurdle = expected_max_sharpe(float(np.var(trial_sharpes, ddof=1)), trial_sharpes.size)
    return psr(m.sharpe, m.n, skew=m.skew, kurtosis=m.kurtosis, benchmark=hurdle)


def min_track_record(
    sharpe: float, *, skew: float, kurtosis: float, benchmark: float = 0.0, confidence: float = 0.95
) -> float:
    """Observations needed before a Sharpe ratio of this size proves anything."""
    if sharpe <= benchmark:
        return float("inf")
    z = _NORMAL.inv_cdf(confidence)
    return 1 + (_uncertainty(sharpe, skew, kurtosis) * z / (sharpe - benchmark)) ** 2


def pbo(results: Floats, *, blocks: int = 16) -> float:
    """Probability of backtest overfitting by combinatorially symmetric cross-validation.

    `results` holds one row per day and one column per configuration. For every way to split the
    blocks in halves, the winner of one half is ranked in the other; the answer is how often it
    ends in the lower half there.
    """
    days, configurations = results.shape
    if configurations < 2 or blocks % 2 or days < 2 * blocks:
        raise ValueError("CSCV wymaga co najmniej 2 konfiguracji, parzystej liczby blokow i dosc dni")
    size = days // blocks
    cut = results[: size * blocks].reshape(blocks, size, configurations)
    total, square = cut.sum(axis=1), (cut**2).sum(axis=1)
    half, below = size * blocks // 2, 0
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
    return below / len(splits)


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
