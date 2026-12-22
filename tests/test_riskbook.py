"""The memory of the risk manager: it survives restarts and cannot be talked out of a halt."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from desk import riskbook
from desk.domain import Mode, Side
from desk.risk import Exposure, RiskLimits
from desk.riskbook import RiskBook
from desk.store.db import Database, parse
from tests import factories

#: Monday 4 January 2027, 10:00 New York
NOW = datetime(2027, 1, 4, 15, tzinfo=UTC)
LIMITS = RiskLimits()


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def book(db, mode=Mode.DEMO) -> RiskBook:
    return RiskBook(db, LIMITS, mode)


def open_risk(risk=2.5) -> Exposure:
    return Exposure("XAUUSD", Side.LONG, risk, "s", "metale w gore")


def test_the_first_look_sets_the_day_and_the_peak(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    state = b.state(())
    assert (state.day_start, state.peak, state.halted, state.trades_today) == (1000.0, 1000.0, "", 0)


def test_the_day_starts_again_at_the_rollover_and_not_before(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(995.0, 995.0, NOW + timedelta(hours=6))  # 16:00 New York
    assert b.state(()).day_start == 1000.0
    b.update(995.0, 994.0, NOW + timedelta(hours=7))  # 17:00 New York
    assert b.state(()).day_start == 994.0


def test_the_peak_only_rises(db):
    b = book(db)
    for equity in (1000.0, 1012.0, 1003.0):
        b.update(equity, equity, NOW)
    assert b.state(()).peak == 1012.0


def test_a_restart_remembers_everything(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(1010.0, 1010.0, NOW)
    b.halt("nieznany blad brokera", now=NOW)
    again = book(db)
    again.update(990.0, 990.0, NOW + timedelta(minutes=1))
    state = again.state(())
    assert (state.day_start, state.peak) == (1000.0, 1010.0)
    assert "nieznany blad" in state.halted


def test_the_drawdown_limit_latches_a_halt(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(949.0, 949.0, NOW + timedelta(days=1))
    assert "obsuniecie" in b.state(()).halted
    # a recovery on paper does not lift it, nor does the next day
    b.update(1005.0, 1005.0, NOW + timedelta(days=2))
    assert b.state(()).halted
    [event] = db.events(kind="risk")
    assert event.severity == "critical"


def test_only_a_person_with_a_reason_lifts_a_halt(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(949.0, 949.0, NOW)
    with pytest.raises(ValueError, match="powod"):
        riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason=" ")
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="sprawdzone")
    b.update(949.0, 949.0, NOW)
    state = b.state(())
    # the drawdown is counted from here on, otherwise the halt would come back at once
    assert (state.halted, state.peak) == ("", 949.0)


def test_nothing_to_lift_is_said(db):
    book(db).update(1000.0, 1000.0, NOW)
    with pytest.raises(ValueError, match="nie ma blokady"):
        riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="x")


def test_modes_do_not_share_their_memory(db):
    book(db, Mode.DEMO).update(10_000.0, 10_000.0, NOW)
    paper = book(db, Mode.DRY_RUN)
    paper.update(1000.0, 1000.0, NOW)
    assert paper.state(()).peak == 1000.0


def test_a_day_past_its_limit_says_so(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    assert b.day_is_over(NOW) == ""
    b.update(1000.0, 989.9, NOW)
    assert "dzienny limit" in b.day_is_over(NOW)
    b.update(989.9, 989.9, NOW + timedelta(hours=7))
    assert b.day_is_over(NOW + timedelta(hours=7)) == ""


def test_todays_trades_are_counted_from_the_journal(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    factories.intent(db, mode="DEMO", signal_time="2027-01-04T14:30:00.000+00:00")
    factories.intent(db, mode="DEMO", signal_time="2027-01-03T23:30:00.000+00:00")  # Sunday evening is Monday
    factories.intent(db, mode="DEMO", signal_time="2027-01-01T15:00:00.000+00:00")
    factories.intent(db, mode="DEMO", signal_time="2027-01-04T13:30:00.000+00:00", state="REJECTED")
    factories.intent(db, mode="DRY_RUN", signal_time="2027-01-04T13:00:00.000+00:00")
    assert b.state(()).trades_today == 2


def test_a_nonsensical_balance_is_refused(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    for bad in (0.0, -5.0, float("nan")):
        with pytest.raises(ValueError, match="saldo"):
            b.update(bad, bad, NOW)
    assert b.state(()).peak == 1000.0


def test_equity_is_written_once_a_minute(db):
    b = book(db)
    for seconds in (0, 1, 59, 60, 61, 125):
        b.update(1000.0, 1000.0 + seconds, NOW + timedelta(seconds=seconds), exposures=(open_risk(),))
    rows = db.query("SELECT * FROM equity ORDER BY ts")
    assert [parse(r["ts"]) for r in rows] == [NOW, NOW + timedelta(minutes=1), NOW + timedelta(minutes=2)]
    assert [r["open_risk"] for r in rows] == [2.5] * 3


def test_the_disk_is_left_alone_while_nothing_new_happens(db):
    """The account is looked at every second, and every write waits for the disk."""
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    with closing(sqlite3.connect(db.path)) as other:

        def writes() -> int:
            return other.execute("PRAGMA data_version").fetchone()[0]

        before = writes()
        for second in range(1, 50):
            b.update(1000.0, 999.0, NOW + timedelta(seconds=second))
        assert writes() == before
        assert b.state(()).equity == 999.0
        b.update(1001.0, 1001.0, NOW + timedelta(seconds=50))  # a new peak cannot wait
        assert writes() != before
        before = writes()
        b.update(1001.0, 950.0, NOW + timedelta(seconds=51))  # and neither can a halt
        assert writes() != before
    assert b.state(()).peak == 1001.0
    assert b.state(()).halted


def test_every_limit_is_shown_in_money(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(998.0, 997.0, NOW)
    view = b.view((open_risk(2.5),))
    assert view.per_trade == pytest.approx(0.0025 * 997)
    assert (view.open_risk, view.day_start, view.peak) == (2.5, 1000.0, 1000.0)
    assert view.day_worst == pytest.approx(1000 - (998 - 2.5))
    assert view.day_limit == pytest.approx(10.0)
    assert view.drawdown_limit == pytest.approx(50.0)
