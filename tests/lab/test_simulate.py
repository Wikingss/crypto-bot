"""Fills in the lab are pessimistic: every ambiguity is resolved against the strategy."""

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from desk.data.schema import BAR_SCHEMA
from desk.domain import ExitReason
from desk.lab.simulate import FillModel, Minutes, simulate
from desk.quant.bars import from_micros, resample, to_micros
from desk.quant.strategy import Plan

T0 = datetime(2026, 1, 14, 15, 0, tzinfo=UTC)  # 10:00 in New York
SPREAD = 0.2
FREE = FillModel(entry_slippage=0.0, stop_slippage=0.0)


def minutes(rows: list[tuple[float, float, float, float]], start: datetime = T0, skip: tuple[int, ...] = ()):
    """Bid OHLC rows, one per minute, with a constant spread."""
    return pl.DataFrame(
        [
            {
                "t": start + timedelta(minutes=i),
                **dict(zip(("bo", "bh", "bl", "bc"), row, strict=True)),
                **dict(zip(("ao", "ah", "al", "ac"), (x + SPREAD for x in row), strict=True)),
                "sp": SPREAD,
                "n": 1,
            }
            for i, row in enumerate(rows)
            if i not in skip
        ],
        schema=BAR_SCHEMA,
    )


FLAT = (100.0, 100.0, 100.0, 100.0)


def run(m1, *, side=1, at=0, stop=1.0, target=np.nan, hold=600, exits=(), fills=FREE, more=()):
    """Trade a 5-minute strategy that wishes `side` at the close of bar `at`."""
    bars = resample(m1, "X", 5)
    plan = Plan.idle(len(bars))
    sides, stops = plan.side.copy(), plan.stop.copy()
    targets, until = plan.target.copy(), plan.hold_until.copy()
    flags = np.zeros(len(bars), dtype=bool)
    for index in (at, *more):
        sides[index], stops[index], targets[index] = side, stop, target
        until[index] = bars.close_time[index] + hold * 60_000_000
    for index in exits:
        flags[index] = True
    return simulate(Minutes.of(m1), bars, Plan(sides, stops, targets, until, flags, flags), fills)


def test_entry_is_the_first_price_after_the_signal_bar_closed():
    rows = [FLAT] * 5 + [(101.0, 101.5, 100.9, 101.2)] + [(101.2,) * 4] * 30
    trades = run(minutes(rows), hold=10)
    assert from_micros(trades.entry_time[0]) == T0 + timedelta(minutes=5)
    assert trades.entry[0] == pytest.approx(101.0 + SPREAD)  # a buyer pays the ask


def test_time_exit_pays_the_other_side_of_the_spread():
    trades = run(minutes([FLAT] * 60), hold=10)
    assert trades.reason[0] == ExitReason.TIME
    assert from_micros(trades.exit_time[0]) == T0 + timedelta(minutes=15)
    assert trades.exit[0] == pytest.approx(100.0)
    assert trades.r[0] == pytest.approx(-SPREAD / 1.0)
    assert trades.cost_r[0] == pytest.approx(SPREAD / 1.0)


def test_long_is_stopped_by_the_bid_and_short_by_the_ask():
    dip = [FLAT] * 7 + [(100.0, 100.0, 99.0, 99.5)] + [FLAT] * 30
    long = run(minutes(dip), stop=1.2)
    assert long.reason[0] == ExitReason.STOP
    assert long.exit[0] == pytest.approx(100.2 - 1.2)
    # the same bar turned upside down: bid high 100.85, ask high 101.05 reaches a short's stop at 101
    spike = [FLAT] * 7 + [(100.0, 100.85, 100.0, 100.5)] + [FLAT] * 30
    short = run(minutes(spike), side=-1, stop=1.0)
    assert short.reason[0] == ExitReason.STOP
    assert short.exit[0] == pytest.approx(101.0)
    assert short.r[0] == pytest.approx(-1.0)


def test_when_a_minute_touches_both_levels_the_stop_counts():
    wild = [FLAT] * 7 + [(100.0, 105.0, 95.0, 100.0)] + [FLAT] * 30
    trades = run(minutes(wild), stop=1.0, target=1.0)
    assert trades.reason[0] == ExitReason.STOP


def test_the_entry_minute_itself_can_stop_the_trade():
    rows = [FLAT] * 5 + [(100.0, 100.0, 98.0, 99.0)] + [FLAT] * 30
    trades = run(minutes(rows), stop=1.0)
    assert trades.reason[0] == ExitReason.STOP
    assert trades.exit_time[0] == trades.entry_time[0]


def test_a_gap_through_the_stop_fills_at_the_worse_price():
    rows = [FLAT] * 8 + [(97.0, 97.5, 96.0, 97.0)] + [(97.0,) * 4] * 30
    trades = run(minutes(rows), stop=1.0)
    assert trades.exit[0] == pytest.approx(97.0)
    assert trades.r[0] == pytest.approx(-3.2)


def test_a_gap_through_the_target_gives_no_bonus():
    rows = [FLAT] * 8 + [(110.0, 111.0, 109.0, 110.0)] + [(110.0,) * 4] * 30
    trades = run(minutes(rows), stop=1.0, target=2.0)
    assert trades.reason[0] == ExitReason.TARGET
    assert trades.r[0] == pytest.approx(2.0)


def test_signal_exit_happens_at_the_next_open():
    rows = [FLAT] * 15 + [(100.5, 100.5, 100.5, 100.5)] * 30
    trades = run(minutes(rows), exits=(2,))
    assert trades.reason[0] == ExitReason.SIGNAL
    assert from_micros(trades.exit_time[0]) == T0 + timedelta(minutes=15)
    assert trades.exit[0] == pytest.approx(100.5)


def test_nothing_is_held_past_the_end_of_day_deadline():
    start = datetime(2026, 1, 14, 21, 30, tzinfo=UTC)  # 16:30 New York, deadline 16:45
    trades = run(minutes([FLAT] * 30, start=start))
    assert trades.reason[0] == ExitReason.END_OF_DAY
    assert from_micros(trades.exit_time[0]) == datetime(2026, 1, 14, 21, 45, tzinfo=UTC)


@pytest.mark.parametrize("side", [1, -1])
def test_a_market_that_closes_before_the_deadline_ends_the_trade_at_its_last_price(side):
    today = minutes([FLAT] * 39 + [(100.0, 103.0, 100.0, 103.0)])
    tomorrow = minutes([(150.0,) * 4] * 30, start=T0 + timedelta(days=1))
    trades = run(pl.concat([today, tomorrow]), side=side, stop=5.0, hold=600)
    assert from_micros(trades.exit_time[0]) == T0 + timedelta(minutes=40)
    assert trades.exit[0] == pytest.approx(103.0 if side > 0 else 103.0 + SPREAD)
    assert trades.r[0] == pytest.approx((3.0 * side - SPREAD) / 5.0)
    assert trades.cost_r[0] == pytest.approx(SPREAD / 5.0)


def test_a_pause_within_the_day_delays_the_exit_to_the_next_price():
    rows = [FLAT] * 12 + [(90.0,) * 4] * 60
    trades = run(minutes(rows, skip=tuple(range(12, 60))), stop=50.0, hold=10)
    assert from_micros(trades.exit_time[0]) == T0 + timedelta(minutes=60)
    assert trades.exit[0] == pytest.approx(90.0)


def test_no_entry_after_the_deadline():
    start = datetime(2026, 1, 14, 21, 40, tzinfo=UTC)
    assert len(run(minutes([FLAT] * 20, start=start))) == 0


def test_only_one_position_at_a_time():
    trades = run(minutes([FLAT] * 60), hold=12, more=(1, 2, 3))
    # bars closing at 5, 10, 15 and 20: the first holds until 17, so only the last can follow it
    assert [from_micros(t).minute for t in trades.entry_time] == [5, 20]


def test_a_signal_without_a_price_soon_after_is_skipped():
    gap = tuple(range(5, 20))
    assert len(run(minutes([FLAT] * 60, skip=gap))) == 0


def test_costs_widen_with_the_stress_factor_on_both_sides():
    m1 = minutes([FLAT] * 60)
    stressed = run(m1, hold=10, fills=FillModel(spread_factor=2.0, entry_slippage=0.0, stop_slippage=0.0))
    assert stressed.r[0] == pytest.approx(-2 * SPREAD)
    short = run(
        m1, side=-1, hold=10, fills=FillModel(spread_factor=2.0, entry_slippage=0.0, stop_slippage=0.0)
    )
    assert short.r[0] == pytest.approx(-2 * SPREAD)


def test_commission_and_slippage_are_charged():
    m1 = minutes([FLAT] * 60)
    paid = run(m1, hold=10, fills=FillModel(commission_bp=10.0, entry_slippage=0.5, stop_slippage=0.0))
    # spread 0.2, half a spread of slippage 0.1, commission 10 bp of the price
    assert paid.r[0] == pytest.approx(-(0.2 + 0.1 + 0.1), abs=1e-3)
    dip = minutes([FLAT] * 7 + [(100.0, 100.0, 90.0, 99.5)] + [FLAT] * 30)
    slipped = run(dip, stop=1.0, fills=FillModel(entry_slippage=0.0, stop_slippage=1.0))
    assert slipped.r[0] == pytest.approx(-1.2)


def test_net_result_plus_costs_is_the_mid_price_move():
    rows = [FLAT] * 5 + [(100.0 + i / 10,) * 4 for i in range(40)]
    trades = run(minutes(rows), hold=10, stop=2.0)
    assert (trades.r[0] + trades.cost_r[0]) * 2.0 == pytest.approx(1.0)


def test_a_day_label_is_the_trading_day():
    start = datetime(2026, 1, 14, 23, 0, tzinfo=UTC)  # evening in New York: already Thursday's session
    trades = run(minutes([FLAT] * 60, start=start), hold=10)
    assert trades.day[0] == datetime(2026, 1, 15).toordinal()  # noqa: DTZ001


def test_no_data_gives_no_trades():
    m1 = minutes([FLAT] * 5)
    assert len(run(m1)) == 0
    assert to_micros(T0) > 0
