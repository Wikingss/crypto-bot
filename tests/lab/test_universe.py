"""The closed list of trials: its size is part of every correction for luck."""

from collections import Counter

from desk.lab.universe import trials
from desk.markets import MARKETS, Group
from desk.quant.strategies import catalogue


def test_the_registry_is_closed_and_every_trial_is_distinct():
    listed = trials()
    assert len(listed) == 78
    assert len({t.id for t in listed}) == 78
    assert Counter(t.family for t in listed) == {
        "noise": 12, "breakout": 12, "pullback": 12, "fade": 12, "hours": 12, "late": 6, "fix": 4, "trend": 8,
    }  # fmt: skip


def test_only_listed_configurations_are_used():
    known = {s.id for s in catalogue()}
    used = {u.strategy.id for t in trials() for u in t.units}
    assert used == known


def test_every_market_closes_at_its_own_time():
    late = [t for t in trials() if t.family == "late"]
    assert all("close" not in t.params for t in late)
    for unit in (u for t in late for u in t.units):
        assert unit.strategy.params()["close"] == MARKETS[unit.symbol].close


def test_the_dollar_fix_skips_markets_without_a_dollar_and_knows_its_side():
    fix = [t for t in trials() if t.family == "fix"]
    assert {t.group for t in fix} == {Group.GOLD, Group.FX}
    for unit in (u for t in fix for u in t.units):
        assert unit.strategy.params()["usd"] == MARKETS[unit.symbol].usd != 0


def test_silver_is_kept_out_as_a_check():
    assert "XAGUSD" not in {u.symbol for t in trials() for u in t.units}


def test_long_only_trend_is_tested_only_where_prices_have_a_reason_to_rise():
    groups = {t.group for t in trials() if t.family == "trend" and t.params["allow"] == "LONG"}
    assert groups == {Group.GOLD, Group.INDICES}
