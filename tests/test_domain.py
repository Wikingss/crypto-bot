"""Core value types: sizing arithmetic and refusal of impossible values."""

import dataclasses

import pytest

from desk.domain import Mode, Side, SymbolSpec


def gold(**changes) -> SymbolSpec:
    base = SymbolSpec(
        name="XAUUSD",
        digits=2,
        point=0.01,
        tick_size=0.01,
        tick_value_loss=1.0,  # 100 oz contract: one cent is one dollar per lot
        contract_size=100.0,
        volume_min=0.01,
        volume_max=50.0,
        volume_step=0.01,
        stops_level_points=20,
        freeze_level_points=0,
        filling_flags=2,
        trade_mode=4,
        execution_mode=2,
        currency_profit="USD",
    )
    return dataclasses.replace(base, **changes)


def test_there_is_no_mode_for_real_money():
    assert {m.value for m in Mode} == {"DRY_RUN", "DEMO"}


def test_money_at_risk_for_one_lot():
    assert gold().loss_per_lot(stop_distance=10.0) == pytest.approx(1000.0)


def test_smallest_gold_position_risks_ten_dollars_with_a_ten_dollar_stop():
    assert gold().min_risk(stop_distance=10.0) == pytest.approx(10.0)
    # a 1 oz contract makes the same trade a hundred times smaller
    assert gold(contract_size=1.0, tick_value_loss=0.01).min_risk(stop_distance=10.0) == pytest.approx(0.1)


def test_volume_is_always_rounded_down_never_up():
    spec = gold()
    assert spec.volume_for(risk_money=25.9, stop_distance=10.0) == pytest.approx(0.02)
    # 2.50 USD cannot buy the smallest lot: the answer is zero, not "round up to 0.01"
    assert spec.volume_for(risk_money=2.5, stop_distance=10.0) == 0.0


def test_volume_rounding_does_not_lose_a_step_to_binary_fractions():
    # 0.29 / 0.01 is 28.999999999999996 in floating point
    assert gold().volume_for(risk_money=290.0, stop_distance=10.0) == pytest.approx(0.29)


def test_volume_respects_the_broker_maximum():
    assert gold(volume_max=0.05).volume_for(risk_money=10_000.0, stop_distance=1.0) == pytest.approx(0.05)


def test_prices_snap_to_the_tick_grid():
    spec = gold(tick_size=0.25, digits=2)
    assert spec.round_price(2000.37) == pytest.approx(2000.25)
    assert spec.round_price(2000.38) == pytest.approx(2000.5)


@pytest.mark.parametrize("distance", [0.0, -1.0, float("nan"), float("inf")])
def test_a_position_without_a_real_stop_cannot_be_sized(distance):
    with pytest.raises(ValueError, match="stop"):
        gold().volume_for(risk_money=10.0, stop_distance=distance)


def test_only_full_trading_in_both_directions_is_a_market():
    modes = {mode: gold(trade_mode=mode).tradable for mode in range(6)}  # 4 is "full" in MetaTrader
    assert modes == {0: False, 1: False, 2: False, 3: False, 4: True, 5: False}


def test_side_knows_its_direction_and_opposite():
    assert Side.LONG * 5 == 5
    assert Side.SHORT * 5 == -5
    assert Side.LONG.opposite is Side.SHORT
