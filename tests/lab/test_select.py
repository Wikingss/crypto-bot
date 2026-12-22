"""The selection rule, tested on results whose truth is known."""

from datetime import date

import numpy as np
import pytest

from desk.lab.select import HURDLE, SLOTS, next_quarter, walk
from desk.lab.study import Period

PERIOD = Period(date(2010, 1, 4), date(2019, 12, 31))
DAYS = PERIOD.days()
CELLS = [f"cell{i // 2}" for i in range(16)]  # eight ideas with two variants each


def _results(means: dict[int, float], seed: int = 0) -> np.ndarray:
    x = np.random.default_rng(seed).normal(size=(DAYS.size, 16))
    for column, mean in means.items():
        x[:, column] += mean
    return x


def _count(x: np.ndarray) -> np.ndarray:
    return np.ones(x.shape, dtype=np.int64)


def _year(day: int) -> int:
    return date.fromordinal(int(day)).year


def test_the_first_choice_waits_for_five_years_and_is_renewed_every_quarter():
    x = _results({0: 0.1})
    result = walk(x, _count(x), DAYS, CELLS)
    assert _year(result.days[0]) == 2015
    assert _year(result.days[-1]) == 2019
    assert [c.start for c in result.choices][:3] == [date(2015, 1, 1), date(2015, 4, 1), date(2015, 7, 1)]
    assert len(result.choices) == 20


def test_a_real_edge_is_found_and_used():
    x = _results({5: 0.12})
    result = walk(x, _count(x), DAYS, CELLS)
    assert np.mean([5 in c.trials for c in result.choices]) > 0.9
    assert result.daily.mean() > 0


def test_variants_of_one_idea_never_take_two_places():
    x = _results(dict.fromkeys(range(16), 0.12))
    for choice in walk(x, _count(x), DAYS, CELLS).choices:
        assert len(choice.trials) == SLOTS
        assert len({CELLS[k] for k in choice.trials}) == SLOTS


def test_nothing_is_traded_when_nothing_earns():
    x = _results(dict.fromkeys(range(16), -0.1))
    result = walk(x, _count(x), DAYS, CELLS)
    assert all(c.trials == () for c in result.choices)
    assert (result.daily == 0).all()


def test_an_empty_place_stays_in_cash():
    x = _results({3: 0.2} | {k: -0.2 for k in range(16) if k != 3})
    result = walk(x, _count(x), DAYS, CELLS)
    later = np.isin(DAYS, result.days)
    np.testing.assert_allclose(result.daily, x[later, 3] / SLOTS)


def test_the_choice_never_uses_its_own_quarter_or_the_future():
    x = _results({1: 0.1})
    result = walk(x, _count(x), DAYS, CELLS)
    cut = int(np.searchsorted(DAYS, date(2017, 4, 1).toordinal()))
    other = x.copy()
    other[cut:] = np.random.default_rng(9).normal(1.0, 1.0, size=other[cut:].shape)
    changed = walk(other, _count(x), DAYS, CELLS)
    known = [c for c in result.choices if c.start <= date(2017, 4, 1)]
    assert changed.choices[: len(known)] == known
    assert changed.choices != result.choices


def test_recent_results_weigh_more():
    x = np.random.default_rng(1).normal(size=(DAYS.size, 2)) * 0.5
    half = DAYS.size // 2
    x[:half, 0] += 0.10
    x[half:, 1] += 0.10
    last = walk(x, _count(x), DAYS, ["a", "a"]).choices[-1]
    assert last.trials == (1,)


def test_a_trial_with_few_trades_is_not_chosen():
    x = _results({5: 0.2})
    count = _count(x)
    count[:, 5] = 0
    count[::60, 5] = 1
    assert not any(5 in c.trials for c in walk(x, count, DAYS, CELLS).choices)


def test_the_hurdle_is_a_yearly_sharpe_ratio():
    x = np.zeros((DAYS.size, 1))
    x[::2, 0], x[1::2, 0] = 1.0, -1.0
    for sharpe, chosen in ((HURDLE * 0.9, False), (HURDLE * 1.1, True)):
        shifted = x + sharpe / np.sqrt(252)
        assert bool(walk(shifted, _count(x), DAYS, ["a"]).choices[-1].trials) == chosen


def test_too_little_history_is_an_error():
    few = DAYS[:600]
    with pytest.raises(ValueError, match="lat"):
        walk(np.zeros((600, 1)), np.zeros((600, 1), dtype=np.int64), few, ["a"])


def test_the_next_quarter():
    assert next_quarter(date(2026, 11, 13)) == date(2027, 1, 1)
    assert next_quarter(date(2026, 1, 1)) == date(2026, 4, 1)
    assert next_quarter(date(2026, 9, 30)) == date(2026, 10, 1)
