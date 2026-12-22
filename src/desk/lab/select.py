"""Which strategies would have been traded, quarter by quarter, by someone who only knew the past?

The rule was chosen on simulated results with a known truth (edges that last, edges that fade within
two or five years, no edge at all) and frozen before any real result was seen:

- results lose half of their weight every three years,
- of the variants of one idea only the best counts,
- up to four ideas with a yearly Sharpe ratio above 0.6 are traded with equal risk,
- an empty place stays in cash.

The whole procedure is one trial. Its result needs no correction for the choices made inside it,
because every quarter is traded before it is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from desk.lab.stats import TRADING_DAYS
from desk.quant.bars import Floats, Ints

HALF_LIFE = 3 * 365.25
SLOTS = 4
HURDLE = 0.6
FIRST_YEARS = 5
#: A Sharpe ratio built on fewer trades than this says nothing.
MIN_TRADES = 100


@dataclass(frozen=True)
class Choice:
    start: date
    trials: tuple[int, ...]
    """Columns of the result table, best first."""


@dataclass(frozen=True)
class Walk:
    days: Ints
    daily: Floats
    """Result per day in R per place, empty places included as zero."""
    choices: list[Choice]


def walk(daily: Floats, count: Ints, days: Ints, cells: Sequence[str]) -> Walk:
    """Replay the rule over a table of daily results (one row per day, one column per trial)."""
    first = date.fromordinal(int(days[0]))
    quarters = [
        date(year, month, 1)
        for year in range(first.year + FIRST_YEARS, date.fromordinal(int(days[-1])).year + 1)
        for month in (1, 4, 7, 10)
    ]
    quarters = [q for q in quarters if q.toordinal() <= days[-1]]
    if not quarters:
        raise ValueError(f"wybor strategii wymaga ponad {FIRST_YEARS} lat wynikow")
    edges = np.searchsorted(days, [q.toordinal() for q in quarters]).tolist()
    choices = [
        Choice(quarter, choose(daily[:begin], count[:begin], days[:begin], cells, quarter))
        for quarter, begin in zip(quarters, edges, strict=True)
    ]
    return Walk(days[edges[0] :], follow(choices, daily, days), choices)


def follow(choices: Sequence[Choice], daily: Floats, days: Ints) -> Floats:
    """Result per day of the given choices, from the first one on."""
    edges = np.searchsorted(days, [c.start.toordinal() for c in choices]).tolist()
    parts = [
        daily[begin:end][:, list(choice.trials)].sum(axis=1) / SLOTS
        for choice, begin, end in zip(choices, edges, [*edges[1:], days.size], strict=True)
    ]
    return np.asarray(np.concatenate(parts), dtype=np.float64)


def choose(
    daily: Floats, count: Ints, days: Ints, cells: Sequence[str], when: date, *, hurdle: float = HURDLE
) -> tuple[int, ...]:
    """The trials to trade from `when` on, given the results of the days before it."""
    sharpe = faded_sharpe(daily, days, when)
    sharpe[count.sum(axis=0) < MIN_TRADES] = -np.inf
    best: dict[str, int] = {}
    for k, cell in enumerate(cells):
        if cell not in best or sharpe[k] > sharpe[best[cell]]:
            best[cell] = k
    ranked = sorted(best.values(), key=lambda k: -sharpe[k])
    return tuple(k for k in ranked[:SLOTS] if sharpe[k] > hurdle)


def next_quarter(day: date) -> date:
    """First day of the quarter after the one that contains `day`."""
    month = (day.month - 1) // 3 * 3 + 4
    return date(day.year + month // 13, (month - 1) % 12 + 1, 1)


def faded_sharpe(daily: Floats, days: Ints, when: date) -> Floats:
    """Yearly Sharpe ratio of every column, in which old days count less."""
    weight = 0.5 ** ((when.toordinal() - days) / HALF_LIFE)
    weight = weight / weight.sum()
    mean = weight @ daily
    sd = np.sqrt(np.maximum(weight @ daily**2 - mean**2, 0.0))
    ratio = np.divide(mean, sd, out=np.zeros_like(mean), where=sd > 1e-12)
    return np.asarray(ratio * np.sqrt(TRADING_DAYS), dtype=np.float64)
