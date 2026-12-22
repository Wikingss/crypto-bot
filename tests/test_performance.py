"""Results as the owner sees them: per session, days without trades included."""

from datetime import UTC, date, datetime

import pytest

from desk.domain import Mode
from desk.performance import days, metrics, sessions
from desk.store.db import Database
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
