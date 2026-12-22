"""Properties every strategy must have. They run against the whole registry, new families included."""

import numpy as np
import polars as pl
import pytest

from desk.quant.bars import MINUTE, resample
from desk.quant.strategies import FAMILIES, build, catalogue
from tests.quant.market import random_market

ALL = catalogue()
IDS = [f"{s.family}-{'-'.join(str(v) for v in s.params().values())}" for s in ALL]


@pytest.fixture(scope="module")
def market() -> pl.DataFrame:
    return random_market(days=230, seed=7)


@pytest.fixture(scope="module")
def cache(market):
    return {m: resample(market, "XAUUSD", m) for m in {s.minutes for s in ALL}}


def _columns(plan):
    return {
        "side": plan.side,
        "stop": np.where(plan.side != 0, plan.stop, 0.0),
        "target": np.where(plan.side != 0, np.nan_to_num(plan.target), 0.0),
        "hold_until": np.where(plan.side != 0, plan.hold_until, 0),
        "exit_long": plan.exit_long,
        "exit_short": plan.exit_short,
    }


@pytest.mark.parametrize("strategy", ALL, ids=IDS)
def test_decisions_never_change_when_the_future_arrives(strategy, cache):
    """The strongest guard against look-ahead: cut the data anywhere and the past must stay the same."""
    bars = cache[strategy.minutes]
    full = _columns(strategy.decide(bars))
    wishes = np.flatnonzero(full["side"])
    cuts = {len(bars) // 2, len(bars) - 1, *(wishes[:: max(1, wishes.size // 8)] + 1).tolist()}
    for cut in sorted(cuts):
        past = _columns(strategy.decide(bars.prefix(cut)))
        for name, column in past.items():
            np.testing.assert_allclose(column, full[name][:cut], rtol=1e-9, err_msg=f"{name} at {cut}")


@pytest.mark.parametrize("strategy", ALL, ids=IDS)
def test_live_history_is_long_enough_to_reproduce_the_lab(strategy, market, cache):
    """The desk loads `history_days` of bars; the last decision must equal the one made on all data."""
    full = _columns(strategy.decide(cache[strategy.minutes]))
    end = market["t"][-1]
    recent = market.filter(pl.col("t") >= end - pl.duration(days=strategy.history_days))
    bars = resample(recent, "XAUUSD", strategy.minutes)
    tail = _columns(strategy.decide(bars))
    last_day = int(23 * 60 / strategy.minutes)
    for name, column in tail.items():
        np.testing.assert_allclose(column[-last_day:], full[name][-last_day:], rtol=1e-6, err_msg=name)


@pytest.mark.parametrize("strategy", ALL, ids=IDS)
def test_wishes_are_tradable(strategy, cache):
    bars = cache[strategy.minutes]
    plan = strategy.decide(bars)
    wanted = plan.side != 0
    assert wanted.any(), "ta konfiguracja nigdy nie handluje, nawet na szumie"
    assert (plan.stop[wanted] > 0).all()
    targets = plan.target[wanted]
    assert (targets[~np.isnan(targets)] > 0).all()
    # nobody wants to hold a position overnight or to open one that must be closed at once
    assert (plan.hold_until[wanted] >= bars.close_time[wanted] + 15 * MINUTE).all()
    assert (
        bars.ny_minute[wanted] + (plan.hold_until - bars.close_time)[wanted] / MINUTE <= 1005 + 1e-9
    ).all()


def test_the_catalogue_has_no_duplicates_and_can_be_rebuilt_from_its_parameters():
    assert len({s.id for s in ALL}) == len(ALL)
    for s in ALL:
        assert build(s.family, s.params()) == s


def test_unknown_family_or_parameter_is_refused():
    with pytest.raises(ValueError, match="rodzin"):
        build("magic", {})
    with pytest.raises(ValueError, match="parametr"):
        build(next(iter(FAMILIES)), {"nonsense": 1})


def test_too_little_history_gives_no_wishes_instead_of_an_error():
    short = random_market(days=3).head(600)  # ten hours
    for s in ALL:
        assert not s.decide(resample(short, "XAUUSD", s.minutes)).side.any(), s.id
        assert len(s.decide(resample(short.head(0), "XAUUSD", s.minutes)).side) == 0
