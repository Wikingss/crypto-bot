"""The study turns trials into daily results, and cannot see beyond its period."""

from dataclasses import replace
from datetime import date, datetime

import numpy as np
import polars as pl
import pytest

from desk.data.barstore import BarStore
from desk.lab.study import OUTAGE, Period, run
from desk.lab.universe import trials
from tests.quant.market import random_market

PERIOD = Period(date(2025, 4, 1), date(2025, 6, 30))
CHOSEN = [
    replace(t, units=tuple(u for u in t.units if u.symbol != "GRXEUR"))
    for t in trials()
    if t.family in ("noise", "trend") and t.group in ("GOLD", "INDICES")
]


class WatchedStore(BarStore):
    latest: datetime | None = None

    def load(self, feed, symbol, start=None, end=None):
        frame = super().load(feed, symbol, start, end)
        if frame.height:
            self.latest = max(filter(None, (self.latest, frame["t"][-1])))
        return frame


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> WatchedStore:
    store = WatchedStore(tmp_path_factory.mktemp("bars"))
    store.write("histdata", "XAUUSD", random_market(days=230, seed=1))
    store.write("histdata-m1", "SPXUSD", random_market(days=230, seed=2))
    late = random_market(days=230, seed=3).filter(pl.col("t") >= pl.datetime(2025, 5, 12, time_zone="UTC"))
    store.write("histdata-m1", "NSXUSD", late)
    return store


@pytest.fixture(scope="module")
def study(store):
    return run(store, CHOSEN, PERIOD, workers=1)


def test_days_are_the_sessions_of_the_period_without_the_vendor_outage():
    days = Period(date(2022, 12, 20), date(2023, 8, 4)).days()
    shown = {date.fromordinal(int(d)) for d in days}
    assert date(2023, 1, 3) in shown
    assert date(2022, 12, 26) in shown
    assert not {date(2022, 12, 25), date(2023, 1, 1), date(2023, 1, 7), date(2023, 4, 7)} & shown
    assert not {d for d in shown if OUTAGE[0] <= d <= OUTAGE[1]}
    assert date(2023, 8, 1) in shown


def test_nothing_after_the_period_is_even_loaded(store, study):
    assert store.latest.date() <= date(2025, 6, 30)
    assert study.trades["day"].max() <= date(2025, 6, 30).toordinal()
    assert study.trades["day"].min() >= date(2025, 4, 1).toordinal()


def test_a_day_is_the_mean_over_the_markets_that_were_open_for_trading(study):
    trial = next(t for t in CHOSEN if t.id.startswith("noise") and t.group == "INDICES")
    k = study.ids.index(trial.id)
    mine = study.trades.filter(pl.col("trial") == trial.id)
    assert set(mine["symbol"].unique()) == {"SPXUSD", "NSXUSD"}
    for i, day in enumerate(study.days.tolist()):
        total = mine.filter(pl.col("day") == day)["r"].sum()
        markets = 2 if date.fromordinal(day) >= date(2025, 5, 12) else 1
        assert study.daily["base"][i, k] == pytest.approx(total / markets, abs=1e-12)
        assert study.count[i, k] == mine.filter(pl.col("day") == day).height


def test_higher_costs_never_help_on_average(study):
    base, stress, double = (study.daily[s].sum() for s in ("base", "stress", "double"))
    assert base > stress > double
    assert study.per_trade["base"].mean() > study.per_trade["double"].mean()


def test_the_average_trade_counts_every_trade_once(study):
    for k, trial in enumerate(study.ids):
        assert study.per_trade["base"][k] == pytest.approx(
            study.trades.filter(pl.col("trial") == trial)["r"].mean()
        )


def test_several_processes_give_the_same_result(store, study):
    again = run(BarStore(store.root), CHOSEN, PERIOD, workers=2)
    np.testing.assert_array_equal(again.daily["base"], study.daily["base"])
    assert again.trades.equals(study.trades)


def test_a_market_without_data_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="XAUUSD"):
        run(BarStore(tmp_path), CHOSEN[:1], PERIOD, workers=1)


def test_a_study_survives_the_disk(study, tmp_path):
    study.save(tmp_path / "x")
    again = type(study).load(tmp_path / "x")
    assert again.ids == study.ids
    np.testing.assert_array_equal(again.daily["stress"], study.daily["stress"])
    np.testing.assert_array_equal(again.per_trade["double"], study.per_trade["double"])
    assert again.trades.equals(study.trades)


def test_a_part_of_a_study_keeps_its_own_numbers(study):
    part = study.only([study.ids[3], study.ids[1]])
    np.testing.assert_array_equal(part.daily["base"][:, 0], study.daily["base"][:, 3])
    np.testing.assert_array_equal(part.per_trade["double"], study.per_trade["double"][[3, 1]])
    assert set(part.trades["trial"].unique()) == {study.ids[3], study.ids[1]}
