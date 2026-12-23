"""Results as the owner sees them: per session, days without trades included."""

from datetime import UTC, date, datetime

import pytest

from desk.domain import Mode
from desk.performance import Costs, costs, days, metrics, sessions
from desk.store.db import Database, dumps
from tests.factories import equity, intent


def at(day: int, hour: int = 20, month: int = 1) -> datetime:
    return datetime(2027, month, day, hour, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def test_sessions_skip_weekends_and_days_when_the_market_is_shut():
    assert sessions(date(2026, 12, 23), date(2027, 1, 5)) == [
        date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 29),
        date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 4), date(2027, 1, 5),
    ]  # fmt: skip


def test_days_without_trades_count_as_zero(db):
    equity(db, at(4, 15), 1000)
    intent(db, at(5), net=4.0, r=1.6)
    intent(db, at(7), net=-2.5, r=-1.0)
    result = days(db, Mode.DRY_RUN, date(2027, 1, 8), 20)
    assert [(d.day.day, d.net, d.trades) for d in result] == [
        (4, 0.0, 0), (5, 4.0, 1), (6, 0.0, 0), (7, -2.5, 1), (8, 0.0, 0),
    ]  # fmt: skip
    assert metrics(result).daily_mean == pytest.approx(1.5 / 5)


def test_a_trade_closed_after_the_rollover_belongs_to_the_next_session(db):
    equity(db, at(4, 15), 1000)
    intent(db, at(5, 23), net=3.0)  # 18:00 in New York
    result = {d.day.day: d.net for d in days(db, Mode.DRY_RUN, date(2027, 1, 6), 20)}
    assert result[5] == 0.0
    assert result[6] == 3.0


@pytest.mark.parametrize("count", [1, 2, 20])
def test_a_result_from_a_day_without_a_session_counts_in_the_next_one(db, count):
    equity(db, at(4, 15), 1000)
    intent(db, at(8), net=10.0)  # Friday
    intent(db, at(9), net=-2.0)  # Saturday, a leftover
    result = days(db, Mode.DRY_RUN, date(2027, 1, 11), count)
    assert result[-1].net == -2.0
    assert sum(d.net for d in result) == (-2.0 if count == 1 else 8.0)


def test_only_the_last_sessions_and_the_chosen_mode_are_counted(db):
    equity(db, at(4, 15), 1000)
    intent(db, at(4), net=100.0)
    intent(db, at(6), net=1.0)
    intent(db, at(6), net=50.0, mode="DEMO", strategy_id="other-1")
    result = days(db, Mode.DRY_RUN, date(2027, 1, 7), 3)
    assert [d.day.day for d in result] == [5, 6, 7]
    assert sum(d.net for d in result) == 1.0


def test_metrics_of_a_known_series(db):
    equity(db, at(4, 15), 1000)
    for day, net, r in ((4, 5.0, 2.0), (5, -2.5, -1.0), (6, -2.5, -1.0), (7, 2.5, 1.0)):
        intent(db, at(day), net=net, r=r)
    m = metrics(days(db, Mode.DRY_RUN, date(2027, 1, 7), 20))
    assert (m.sessions, m.trades, m.net) == (4, 4, 2.5)
    assert m.win_rate == pytest.approx(0.5)
    assert m.profit_factor == pytest.approx(7.5 / 5.0)
    assert m.expectancy == pytest.approx(0.625)
    assert m.expectancy_r == pytest.approx(0.25)
    assert m.max_drawdown == pytest.approx(5.0)
    assert (m.best_day, m.worst_day) == (5.0, -2.5)


def test_nothing_is_invented_when_there_is_no_history(db):
    assert days(db, Mode.DEMO, date(2027, 1, 8), 20) == []
    m = metrics([])
    assert (m.sessions, m.trades, m.net) == (0, 0, 0.0)
    assert (m.daily_mean, m.win_rate, m.profit_factor, m.expectancy_r) == (None, None, None, None)


def test_profit_factor_is_undefined_without_losses(db):
    equity(db, at(4, 15), 1000)
    intent(db, at(4), net=5.0, r=2.0)
    m = metrics(days(db, Mode.DRY_RUN, date(2027, 1, 4), 20))
    assert m.profit_factor is None


# -- what the broker takes, beside what the study reckoned with ------------------------------------


def traded(db, closed, *, spread=0.30, studied=0.20, **more):
    """A trade in gold that loses 0.25 USD when the price moves by 1."""
    context = {"quote_spread": spread, "study_spread": studied}
    intent(db, closed, **{"fill_price": 3600.0, "context": dumps(context)} | more)


FRIDAY = date(2027, 1, 8)


def test_the_costs_of_a_trade_stand_beside_those_of_the_study(db):
    traded(db, at(5), fill_price=3600.1, costs=-0.02)
    found = costs(db, Mode.DRY_RUN, FRIDAY, 20)
    assert found == Costs(
        trades=1,
        spread=pytest.approx(0.30 * 0.25),
        rest=pytest.approx(0.1 * 0.25 + 0.02),
        studied_spread=pytest.approx(0.20 * 0.25),
        studied_rest=pytest.approx(0.25 * 0.20 * 0.25),  # the study pays a quarter of the spread on top
    )


def test_a_price_beyond_the_stop_is_a_cost_and_the_study_expects_half_a_spread_there(db):
    traded(db, at(5), close_price=3588.8, exit_reason="STOP")  # the stop was at 3590
    traded(db, at(5), side=-1, sl=3610.0, close_price=3611.2, exit_reason="STOP")
    found = costs(db, Mode.DRY_RUN, FRIDAY, 20)
    assert found.rest == pytest.approx(1.2 * 0.25)
    assert found.studied_rest == pytest.approx(0.75 * 0.20 * 0.25)


def test_a_better_price_than_the_one_asked_for_saves_costs(db):
    traded(db, at(5), side=-1, fill_price=3600.2)
    assert costs(db, Mode.DRY_RUN, FRIDAY, 20).rest == pytest.approx(-0.2 * 0.25)


def test_the_study_pays_a_commission_where_the_market_has_one(db):
    more = {"requested_price": 1.1, "fill_price": 1.1, "stop_distance": 0.001, "risk_money": 2.0}
    traded(db, at(5), spread=0.0001, studied=0.0001, market="EURUSD", symbol="EURUSD", **more)
    found = costs(db, Mode.DRY_RUN, FRIDAY, 20)
    assert found.studied_rest == pytest.approx((0.25 * 0.0001 + 0.6e-4 * 1.1) * 2000)


def test_costs_are_the_mean_of_the_trades_of_the_last_sessions_in_this_mode(db):
    traded(db, at(4), spread=9.0)
    traded(db, at(5), spread=0.1)
    traded(db, at(6), spread=0.3)
    traded(db, at(7), spread=9.0, mode="DEMO")
    traded(db, at(8, 23), spread=9.0)  # belongs to Monday
    found = costs(db, Mode.DRY_RUN, FRIDAY, 4)
    assert (found.trades, found.spread) == (2, pytest.approx(0.2 * 0.25))


def test_nothing_is_said_about_costs_without_the_numbers_of_the_study(db):
    intent(db, at(5))
    traded(db, at(5), studied=0.0)
    traded(db, None)  # still open
    assert costs(db, Mode.DRY_RUN, FRIDAY, 20) is None


@pytest.mark.parametrize(
    ("paid", "dear", "times"),
    [
        ({"spread": 0.31}, "spread", 1.55),  # without slippage, as on most demo accounts, all is 1.24 times
        ({"spread": 0.40}, "all", 1.6),
        ({"spread": 0.20, "fill_price": 3600.3}, "all", 2.0),  # 0.50 in all instead of 0.25
        ({"spread": 0.0, "costs": -0.125}, "all", 2.0),  # a commission instead of the spread
        ({"spread": 0.40, "fill_price": 3599.9}, "spread", 2.0),  # better prices than asked for
        ({"spread": 0.29}, None, 0.0),  # up to 1.5 times the study: a month like that is nothing unusual
        ({"spread": 0.10}, None, 0.0),
    ],
)
def test_what_is_dear_is_named_and_how_many_times_dearer_it_is_than_in_the_study(db, paid, dear, times):
    for _ in range(5):
        traded(db, at(5), studied=0.20, **paid)
    found = costs(db, Mode.DRY_RUN, FRIDAY, 20)
    assert found.dear == dear
    assert dear is None or found.times == pytest.approx(times)


def test_a_few_trades_say_nothing_about_a_broker(db):
    for _ in range(4):
        traded(db, at(5), spread=0.90, studied=0.20)
    assert costs(db, Mode.DRY_RUN, FRIDAY, 20).dear is None
