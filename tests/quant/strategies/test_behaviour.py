"""Each family trades the situation it was built for, shown on hand-made markets."""

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl

from desk.data.schema import BAR_SCHEMA
from desk.quant.bars import resample
from desk.quant.strategies import build
from tests.quant.market import random_market


def with_last_day(shape, *, before=None, quiet_days: int = 40, seed: int = 3) -> pl.DataFrame:
    """A random market whose last day follows `shape(minutes since New York midnight) -> price move`.

    `before` shapes the two days in front of it, for strategies that look at more than one day.
    """
    m1 = random_market(quiet_days, seed=seed)
    ny = m1["t"].dt.convert_time_zone("America/New_York").dt.replace_time_zone(None)
    day = (ny + timedelta(hours=7)).dt.date()
    last = [d for d in day.unique().sort() if d.weekday() < 5][-2]
    keep, day = m1.filter(day <= last), day.filter(day <= last)
    ny = ny.head(keep.height)
    shaped = [last] if before is None else day.unique().sort().to_list()[-3:]
    mask, today = day.is_in(shaped).to_numpy(), (day == last).to_numpy()
    minute = (ny - day.cast(pl.Datetime("us"))).dt.total_minutes().to_numpy()
    base = float(keep["bc"].to_numpy()[~mask][-1])
    price = base + np.array(
        [(shape if now else before)(int(x)) for x, now in zip(minute[mask], today[mask], strict=True)]
    )
    out = {c: keep[c].to_numpy().copy() for c in ("bo", "bh", "bl", "bc")}
    opens = np.concatenate(([base], price[:-1]))
    out["bo"][mask], out["bc"][mask] = opens, price
    out["bh"][mask], out["bl"][mask] = np.maximum(opens, price) + 0.05, np.minimum(opens, price) - 0.05
    spread = 0.1
    return keep.with_columns(
        *(pl.Series(c, v) for c, v in out.items()),
        *(pl.Series("a" + c[1], v + spread) for c, v in out.items()),
        pl.lit(spread).alias("sp"),
    ).select(list(BAR_SCHEMA))


def wishes(strategy, m1):
    """New York minute and side of every wish on the last day."""
    bars = resample(m1, "XAUUSD", strategy.minutes)
    plan = strategy.decide(bars)
    on = (bars.day == bars.day[-1]) & (plan.side != 0)
    return list(zip(bars.ny_minute[on].tolist(), plan.side[on].tolist(), strict=True)), bars, plan


def ramp(start: int, size: float, length: int = 120):
    return lambda m: size * min(max(m - start, 0) / length, 1.0)


def test_noise_follows_a_move_that_is_large_for_its_hour():
    found, bars, plan = wishes(build("noise", {"anchor": "NY"}), with_last_day(ramp(570, 60)))
    assert found
    assert {side for _, side in found} == {1}
    assert found[0][0] <= 660
    assert not plan.exit_long[
        (bars.day == bars.day[-1]) & (bars.ny_minute > 600) & (bars.ny_minute < 690)
    ].any()


def test_noise_leaves_when_the_move_collapses():
    strategy = build("noise", {"anchor": "NY"})
    collapse = with_last_day(lambda m: ramp(570, 60)(m) - ramp(750, 60, 30)(m))
    _, bars, plan = wishes(strategy, collapse)
    after = (bars.day == bars.day[-1]) & (bars.ny_minute == 780)
    assert plan.exit_long[after].all()


def test_noise_ignores_an_ordinary_day():
    found, _, _ = wishes(build("noise", {"anchor": "NY"}), with_last_day(lambda m: 0.5 * np.sin(m / 40)))
    assert found == []


def test_breakout_buys_the_first_close_above_the_asian_range():
    found, _, _ = wishes(build("breakout", {"session": "LDN"}), with_last_day(ramp(200, 30, 60)))
    assert [side for _, side in found] == [1]
    assert 195 <= found[0][0] <= 260


def test_breakout_sells_below_the_opening_range_in_new_york():
    found, _, _ = wishes(build("breakout", {"session": "NY"}), with_last_day(ramp(610, -30, 60)))
    assert [side for _, side in found] == [-1]


def test_pullback_waits_for_the_dip_in_a_trend():
    # a steady climb for a day and a half, a dip at 09:00, then a recovery
    m1 = with_last_day(lambda m: 0.06 * (m + 420) - ramp(520, 14, 40)(m) + ramp(575, 14, 60)(m))
    found, _, _ = wishes(build("pullback", {"strength": 0.2}), m1)
    assert found
    assert {side for _, side in found} == {1}
    assert all(570 <= minute <= 700 for minute, _ in found)


def test_fade_sells_a_spike_only_in_a_sideways_market():
    def calm(m):
        return 0.3 * np.sin(m / 9)

    def spike(m):
        return ramp(-120, 4, 10)(m)

    sideways = with_last_day(lambda m: calm(m) + spike(m), before=calm)
    found, _, _ = wishes(build("fade", {"z": 2.0, "hours": "ASIA"}), sideways)
    assert found
    assert found[0][1] == -1
    assert -120 <= found[0][0] <= -90
    rising = with_last_day(lambda m: 0.05 * (m + 420) + spike(m), before=lambda m: 0.05 * (m + 420) - 70)
    assert wishes(build("fade", {"z": 2.0, "hours": "ASIA"}), rising)[0] == []


def test_hour_of_day_learns_a_repeating_drift():
    m1 = random_market(200, seed=9)
    ny = m1["t"].dt.convert_time_zone("America/New_York")
    in_hour = (ny.dt.hour() == 10).to_numpy()
    push = np.cumsum(np.where(in_hour, 0.12, 0.0)) - np.cumsum(
        np.where((ny.dt.hour() == 2).to_numpy(), 0.12, 0.0)
    )
    m1 = m1.with_columns(*(pl.col(c) + push for c in ("bo", "bh", "bl", "bc", "ao", "ah", "al", "ac")))
    strategy = build("hours", {"lookback": 120, "t_min": 3.0})
    bars = resample(m1, "XAUUSD", strategy.minutes)
    plan = strategy.decide(bars)
    recent = bars.day > bars.day[-1] - 40
    at_ten = plan.side[recent & (bars.ny_minute == 600)]
    at_two = plan.side[recent & (bars.ny_minute == 120)]
    assert (at_ten == 1).mean() > 0.8
    assert (at_two == -1).mean() > 0.8


def test_late_momentum_follows_the_day_into_the_close():
    up, _, _ = wishes(build("late", {"close": 960, "threshold": 0.3}), with_last_day(ramp(600, 40, 200)))
    assert up == [(930, 1)]
    down, _, _ = wishes(build("late", {"close": 810, "threshold": 0.3}), with_last_day(ramp(500, -40, 200)))
    assert down == [(780, -1)]
    assert wishes(build("late", {"close": 960, "threshold": 0.3}), with_last_day(lambda m: 0.0))[0] == []


def test_fix_buys_the_dollar_before_and_sells_it_after():
    m1 = with_last_day(lambda m: 0.0)
    # gold is quoted in dollars, so a stronger dollar means a lower price
    before, _, _ = wishes(build("fix", {"phase": "before", "usd": -1}), m1)
    after, _, _ = wishes(build("fix", {"phase": "after", "usd": -1}), m1)
    assert before == [(8 * 60, -1)]  # 13:00 London
    assert after == [(11 * 60, 1)]  # 16:00 London
    yen, _, _ = wishes(build("fix", {"phase": "before", "usd": 1}), m1)
    assert yen == [(8 * 60, 1)]


def test_wishes_expire_with_their_session():
    _, bars, plan = wishes(build("noise", {"anchor": "NY"}), with_last_day(ramp(570, 60)))
    i = int(np.flatnonzero((bars.day == bars.day[-1]) & (plan.side != 0))[0])
    until = datetime.fromtimestamp(plan.hold_until[i] / 1e6, UTC).astimezone()
    assert (
        until - datetime.fromtimestamp(bars.close_time[i] / 1e6, UTC)
    ).total_seconds() / 60 == 960 - bars.ny_minute[i]
