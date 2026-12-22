"""Risk manager: limits are enforced on the worst case, not on hope."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from desk import risk
from desk.domain import Side
from desk.risk import Exposure, RiskLimits, RiskState
from tests.test_domain import gold

LIMITS = RiskLimits()


def assess(state, limits, spec, stop_distance, bet="metale w gore"):
    return risk.assess(state, limits, spec, stop_distance, bet=bet)


def state(**changes) -> RiskState:
    base = {
        "balance": 10_000.0,
        "equity": 10_000.0,
        "day_start": 10_000.0,
        "peak": 10_000.0,
        "halted": "",
        "exposures": (),
        "trades_today": 0,
    }
    return RiskState(**(base | changes))


def failed(result):
    return {c.name for c in result.checks if not c.ok}


def position(symbol="EURUSD", risk=25.0, bet=None):
    return Exposure(symbol=symbol, side=Side.LONG, risk=risk, strategy_id="s", bet=bet or f"zaklad {symbol}")


def test_size_follows_from_the_stop_and_the_allowed_risk():
    # 0.25 % of 10 000 is 25; gold with a 10 dollar stop loses 1000 per lot
    result = assess(state(), LIMITS, gold(), 10.0)
    assert result.ok
    assert result.volume == pytest.approx(0.02)
    assert result.risk == pytest.approx(20.0)


def test_a_minimum_lot_that_is_too_big_is_refused_never_rounded_up():
    small = state(balance=1000.0, equity=1000.0, day_start=1000.0, peak=1000.0)
    result = assess(small, LIMITS, gold(), 10.0)
    assert failed(result) == {"volume"}
    assert result.volume == 0
    assert "10.00" in next(c.detail for c in result.checks if c.name == "volume")


def test_risk_is_taken_from_the_smaller_of_balance_and_equity():
    floating_profit = assess(state(equity=20_000.0, peak=20_000.0), LIMITS, gold(), 10.0)
    assert floating_profit.risk <= 25.0


def test_open_risk_is_limited_in_total():
    two = (position("EURUSD"), position("GBPUSD"))
    assert "open_risk" in failed(assess(state(exposures=two), LIMITS, gold(), 10.0))
    assert assess(state(exposures=two[:1]), LIMITS, gold(), 10.0).ok


def test_the_daily_limit_counts_what_open_positions_can_still_lose():
    # 0.6 % lost today and 0.25 % at risk leave no room for another 0.2 %
    tired = state(balance=9_940.0, equity=9_950.0, exposures=(position(risk=25.0),))
    assert "daily_loss" in failed(assess(tired, LIMITS, gold(), 10.0))
    assert assess(state(balance=9_950.0, equity=9_950.0), LIMITS, gold(), 10.0).ok


def test_a_stop_in_profit_uses_no_risk_but_does_not_pay_for_more():
    locked = position("USDJPY", risk=-10.0)
    assert assess(state(exposures=(position(), locked)), LIMITS, gold(), 10.0).ok
    three = (position(), position("GBPUSD", risk=15.0), locked)
    assert "open_risk" in failed(assess(state(exposures=three), LIMITS, gold(), 10.0))


def test_drawdown_is_measured_from_the_peak():
    fallen = state(balance=9_505.0, equity=9_505.0, day_start=9_505.0)
    assert "drawdown" in failed(assess(fallen, LIMITS, gold(), 10.0))


def test_a_latched_halt_blocks_everything():
    assert "halt" in failed(assess(state(halted="drawdown"), LIMITS, gold(), 10.0))


def test_one_position_per_symbol_so_averaging_down_is_impossible():
    held = state(exposures=(position("XAUUSD", 5.0),))
    assert "symbol_free" in failed(assess(held, LIMITS, gold(), 10.0))


def test_the_same_bet_is_never_made_twice():
    silver = state(exposures=(position("XAGUSD", 5.0, bet="metale w gore"),))
    assert failed(assess(silver, LIMITS, gold(), 10.0)) == {"same_bet"}
    assert assess(silver, LIMITS, gold(), 10.0, bet="metale w dol").ok


@pytest.mark.parametrize(
    ("held", "wanted", "ok"),
    [
        ("dolar w gore, jen w dol", "jen w dol", False),
        ("dolar w gore", "dolar w gore, jen w dol", False),
        ("dolar w gore, jen w dol", "jen w gore", True),
        ("dolar w gore, jen w dol", "dolar w dol, jen w gore", True),
    ],
)
def test_one_shared_part_makes_it_the_same_bet(held, wanted, ok):
    dollar = state(exposures=(position("USDJPY", 5.0, bet=held),))
    assert assess(dollar, LIMITS, gold(), 10.0, bet=wanted).ok is ok


def test_half_way_to_the_drawdown_limit_the_risk_is_halved():
    fallen = state(balance=9_750.0, equity=9_750.0, day_start=9_750.0)
    before = state(balance=9_760.0, equity=9_760.0, day_start=9_760.0)
    small = gold(volume_min=0.001, volume_step=0.001)
    assert assess(before, LIMITS, small, 10.0).risk == pytest.approx(24.0)
    assert assess(fallen, LIMITS, small, 10.0).risk == pytest.approx(12.0)


def test_counts_are_limited():
    assert "trades_today" in failed(assess(state(trades_today=LIMITS.trades_per_day), LIMITS, gold(), 10.0))
    many = tuple(position(f"S{i}", 0.0) for i in range(LIMITS.positions))
    assert "positions" in failed(assess(state(exposures=many), LIMITS, gold(), 10.0))


@pytest.mark.parametrize("bad", [math.nan, 0.0, -5.0, math.inf])
def test_a_nonsensical_account_or_stop_is_refused_not_computed(bad):
    assert not assess(state(balance=bad, equity=bad), LIMITS, gold(), 10.0).ok
    assert not assess(state(), LIMITS, gold(), bad).ok


@given(
    balance=st.floats(100, 1e6),
    lost=st.floats(0, 0.06),
    open_risk=st.lists(st.floats(0, 0.004), max_size=3),
    stop=st.floats(0.5, 200),
)
def test_no_accepted_trade_can_break_a_limit_even_if_every_stop_is_hit(balance, lost, open_risk, stop):
    now = balance * (1 - lost)
    held = tuple(position(f"S{i}", r * balance) for i, r in enumerate(open_risk))
    result = assess(
        state(balance=now, equity=now, day_start=balance, peak=balance, exposures=held),
        LIMITS,
        gold(),
        stop,
    )
    if result.ok:
        worst = now - sum(e.risk for e in held) - result.risk
        assert lost < LIMITS.drawdown / 2 or result.risk <= LIMITS.per_trade * now / 2 * (1 + 1e-9)
        assert result.risk <= LIMITS.per_trade * now * (1 + 1e-9)
        assert sum(e.risk for e in held) + result.risk <= LIMITS.open_total * now * (1 + 1e-9)
        assert balance - worst <= LIMITS.daily_loss * balance * (1 + 1e-9)
        assert balance - worst <= LIMITS.drawdown * balance * (1 + 1e-9)
