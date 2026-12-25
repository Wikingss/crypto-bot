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


def part(db, capital=1000.0) -> RiskBook:
    return RiskBook(db, RiskLimits(capital=capital), Mode.DEMO)


def open_risk(risk=2.5) -> Exposure:
    return Exposure("XAUUSD", Side.LONG, risk, "s", "metale w gore")


def settled(b: RiskBook, balance: float, now=NOW, **more) -> None:
    """A minute in which nothing changes, while the books of the trader agree with the broker."""
    for second in (0, 60):
        moment = now + timedelta(seconds=second)
        b.update(balance, balance, moment, settled=moment, **more)


def ended(db, net: float) -> None:
    """A trade of the desk that has been closed and settled."""
    factories.intent(db, NOW, net=net, mode="DEMO")


def said(db, severity="debug") -> list[str]:
    return [str(e.payload.get("message")) for e in reversed(db.events(min_severity=severity))]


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
        b.update(1000.0, equity, NOW)
    assert b.state(()).peak == 1012.0


def test_a_restart_remembers_everything(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(1000.0, 1010.0, NOW)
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
    assert ["obsuniecie" in text for text in said(db, "critical")] == [True]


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


def test_a_technical_halt_does_not_forget_the_peak(db):
    """Otherwise every halt of this kind would allow another five percent of losses, at full risk."""
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(955.0, 955.0, NOW + timedelta(days=1))
    b.halt("nieznana odpowiedz brokera", now=NOW)
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="wyjasnione")
    b.update(955.0, 955.0, NOW + timedelta(days=1))
    assert (b.state(()).halted, b.state(()).peak) == ("", 1000.0)


def test_the_drawdown_limit_is_heard_during_another_halt(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.halt("nieznana odpowiedz brokera", now=NOW)
    b.update(949.0, 949.0, NOW + timedelta(days=1))
    b.update(948.0, 948.0, NOW + timedelta(days=1, minutes=1))
    assert b.state(()).halted == "nieznana odpowiedz brokera; obsuniecie 51.00 od szczytu 1000.00, limit 5.0%"
    first, second = said(db, "critical")
    assert "nieznana odpowiedz" in first
    assert "obsuniecie 51.00" in second
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="wyjasnione")
    b.update(948.0, 948.0, NOW + timedelta(days=1, minutes=2))
    assert (b.state(()).halted, b.state(()).peak) == ("", 948.0)


def test_who_decides_about_a_drawdown_can_also_be_the_trader(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(950.5, 950.5, NOW + timedelta(days=1))
    b.halt("nastepna transakcja juz sie nie miesci", now=NOW, fallen=True)
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="wyjasnione")
    b.update(950.5, 950.5, NOW + timedelta(days=1))
    assert (b.state(()).halted, b.state(()).peak) == ("", 950.5)


def test_after_a_lifted_halt_the_drawdown_limit_works_again(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(950.0, 950.0, NOW + timedelta(days=1))  # exactly the limit
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="gram dalej")
    b.update(950.0, 950.0, NOW + timedelta(days=1))
    assert (b.state(()).halted, b.state(()).peak) == ("", 950.0)
    b.update(902.0, 902.0, NOW + timedelta(days=2))
    assert "obsuniecie 48.00" in b.state(()).halted


def test_the_first_reason_of_a_halt_is_kept(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.halt("pozycja bez stop lossa", now=NOW)
    b.halt("nieznana odpowiedz brokera", now=NOW)
    assert b.state(()).halted == "pozycja bez stop lossa"
    assert len(said(db, "critical")) == 1


def test_a_halt_that_is_lifted_at_the_same_moment_stays_lifted(db, monkeypatch):
    """`desk resume` writes from another process, between the look of the trader and its own writing."""
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.halt("nieznany blad brokera", now=NOW)
    write = Database.write

    def late(self):
        monkeypatch.undo()
        riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="wyjasnione")
        return write(self)

    monkeypatch.setattr(Database, "write", late)
    b.update(1001.0, 1001.0, NOW + timedelta(minutes=1))
    assert b.state(()).halted == ""


def test_nothing_to_lift_is_said(db):
    book(db).update(1000.0, 1000.0, NOW)
    with pytest.raises(ValueError, match="nie ma blokady"):
        riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="x")


def test_modes_do_not_share_their_memory(db):
    book(db, Mode.DEMO).update(10_000.0, 10_000.0, NOW)
    paper = book(db, Mode.DRY_RUN)
    paper.update(1000.0, 1000.0, NOW)
    assert (paper.state(()).day_start, paper.state(()).peak) == (1000.0, 1000.0)
    ended(db, -20.0)  # with the other mode
    settled(paper, 1000.0, NOW + timedelta(minutes=1))
    assert paper.state(()).day_start == 1000.0


def test_a_day_past_its_limit_says_so_once(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    assert b.state(()).over == ""
    b.update(1000.0, 990.1, NOW)
    assert b.state(()).over == ""
    b.update(1000.0, 990.0, NOW)
    b.update(990.0, 989.0, NOW + timedelta(minutes=1))
    assert b.state(()).over == "strata dnia 10.00 przekroczyla dzienny limit 10.00"
    assert (b.view(()).over, b.view(()).halted) == (b.state(()).over, "")
    [event] = db.events()
    assert event.payload["message"] == f"{b.state(()).over}, dzis nic juz nie otworze"
    assert (event.severity, event.ref) == ("warning", "phone:day:DEMO:2027-01-04")
    b.update(989.0, 989.0, NOW + timedelta(hours=7))  # 17:00 New York
    assert b.state(()).over == ""


@pytest.mark.parametrize("later", ["a rebound", "a restart", "a payment"])
def test_a_lost_day_stays_lost(db, later):
    b = book(db)
    settled(b, 1000.0)
    b.update(990.0, 989.0, NOW)
    if later == "a rebound":
        b.update(990.0, 1010.0, NOW + timedelta(minutes=1))
    if later == "a restart":
        b = book(db)
        b.update(999.0, 999.0, NOW + timedelta(minutes=1))
    if later == "a payment":
        settled(b, 5000.0, NOW + timedelta(minutes=1))
    assert "dzienny limit" in b.state(()).over


def test_a_clock_that_was_wrong_for_a_while_gives_no_second_chance(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(989.0, 989.0, NOW)
    b.update(989.0, 989.0, NOW + timedelta(hours=7))  # seen as the next day
    assert b.state(()).over == ""
    b.update(989.0, 995.0, NOW + timedelta(minutes=1))  # it is still Monday
    assert (b.state(()).over != "", b.state(()).day_start) == (True, 1000.0)
    b.update(996.0, 996.0, NOW + timedelta(hours=8))  # and now it is really Tuesday
    assert (b.state(()).over, b.state(()).day_start) == ("", 996.0)


# -- money that comes from outside -----------------------------------------------------------------


def test_money_paid_in_is_no_profit(db):
    """A deposit that counts as the profit of the day would let the desk lose all of it on the same day."""
    b = book(db)
    settled(b, 1000.0)
    ended(db, -5.0)
    settled(b, 995.0, NOW + timedelta(minutes=1))
    settled(b, 1995.0, NOW + timedelta(minutes=2))
    state = b.state(())
    assert (state.day_start, state.peak) == (2000.0, 2000.0)
    assert ["1000.00" in text and "limity" in text for text in said(db)] == [True]
    settled(b, 1995.0, NOW + timedelta(minutes=3))  # it is counted once
    settled(book(db), 1995.0, NOW + timedelta(minutes=4))
    assert b.state(()).day_start == 2000.0
    b.update(1995.0, 1980.0, NOW + timedelta(minutes=5))
    assert b.state(()).over == "strata dnia 20.00 przekroczyla dzienny limit 20.00"


def test_money_that_nobody_has_explained_yet_is_not_there_to_be_risked(db):
    b, paid = book(db), NOW + timedelta(minutes=1)
    settled(b, 1000.0)
    b.update(1500.0, 1490.0, paid, settled=paid)
    state = b.state(())
    assert (state.balance, state.equity, state.day_start) == (1000.0, 990.0, 1000.0)
    b.update(1500.0, 1490.0, paid + timedelta(seconds=59), settled=paid + timedelta(seconds=59))
    assert b.state(()).balance == 1000.0
    b.update(1500.0, 1490.0, paid + timedelta(seconds=60), settled=paid + timedelta(seconds=60))
    state = b.state(())
    assert (state.balance, state.equity, state.day_start) == (1500.0, 1490.0, 1500.0)
    [row] = db.query("SELECT balance, equity FROM equity ORDER BY ts DESC LIMIT 1")
    assert tuple(row) == (1500.0, 1490.0)  # the curve shows the account as it is


def test_a_payment_that_came_while_the_desk_was_off_is_noticed(db):
    settled(book(db), 1000.0)
    b = book(db)
    settled(b, 1500.0, NOW + timedelta(hours=1))
    assert (b.state(()).day_start, b.state(()).peak) == (1500.0, 1500.0)


def test_a_day_begins_when_it_is_clear_whose_money_it_is(db):
    """The target was hit while the desk was off, and the books hear of it only after the first look."""
    b = book(db)
    settled(b, 1000.0)
    b.update(1000.0, 989.0, NOW + timedelta(hours=1))
    later = NOW + timedelta(days=1)
    b = book(db)
    b.update(1005.0, 1005.0, later)
    assert b.state(()).over  # it is still yesterday
    ended(db, 5.0)
    b.update(1005.0, 1005.0, later + timedelta(seconds=1), settled=later + timedelta(seconds=1))
    assert (b.state(()).day_start, b.state(()).over) == (1005.0, "")


def test_a_difference_that_is_only_rounding_does_not_hold_up_the_day(db):
    b = book(db)
    settled(b, 951.01)
    ended(db, 0.96)
    ended(db, 0.6)
    assert 952.57 - (0.96 + 0.6) > 951.01
    settled(b, 952.57, NOW + timedelta(days=1))
    assert b.state(()).day_start == 952.57
    assert said(db) == []


def test_a_payment_at_the_turn_of_the_day_is_counted_once(db):
    b = book(db)
    settled(b, 1000.0)
    settled(b, 1500.0, NOW + timedelta(hours=7))
    assert (b.state(()).day_start, b.state(()).peak) == (1500.0, 1500.0)


def test_the_result_of_a_trade_is_not_taken_for_a_payment(db):
    b = book(db)
    settled(b, 1000.0)
    b.update(1005.0, 1005.0, NOW, settled=NOW)  # the target is hit, and the books hear of it a moment later
    assert b.state(()).peak == 1000.0  # nobody knows yet what it is
    ended(db, 5.0)
    settled(b, 1005.0, NOW + timedelta(seconds=1))
    state = b.state(())
    assert (state.day_start, state.peak) == (1000.0, 1005.0)
    assert said(db) == []


@pytest.mark.parametrize("first", ["the balance", "the trade"])
def test_a_trade_and_its_money_that_come_apart_are_no_payment(db, first):
    """The terminal shows the balance and the end of a trade one after the other, in either order."""
    b = book(db)
    settled(b, 1000.0)
    if first == "the trade":
        ended(db, 5.0)
    shown = 1005.0 if first == "the balance" else 1000.0
    for second in range(120, 175):
        moment = NOW + timedelta(seconds=second)
        b.update(shown, shown, moment, settled=moment)
    if first == "the balance":
        ended(db, 5.0)
    settled(b, 1005.0, NOW + timedelta(minutes=3))
    state = b.state(())
    assert (state.equity, state.day_start, state.peak) == (1005.0, 1000.0, 1005.0)
    assert said(db) == []


@pytest.mark.parametrize("pause", [1, 14, 45, 90, 600])
def test_a_payment_is_recognised_however_seldom_somebody_looks(db, pause):
    """The terminal is slow. Every look reads the account first and then compares the books with it."""
    b, compared, begun = book(db), None, NOW + timedelta(minutes=5)
    settled(b, 1000.0)
    for look in range(200):
        now = begun + timedelta(seconds=look * pause)
        b.update(1500.0, 1500.0, now, settled=compared)
        compared = now + timedelta(seconds=min(pause / 2, 5))
        if b.state(()).day_start == 1500.0:
            break
    assert b.state(()).day_start == 1500.0
    assert now - begun <= timedelta(seconds=60 + 2 * pause)


def test_only_a_comparison_from_after_the_money_came_says_whose_it_is(db):
    """The books were compared, a target was hit, and then the terminal took its time for one answer."""
    b, hit = book(db), NOW + timedelta(minutes=5)
    settled(b, 1000.0)
    b.update(1005.0, 1005.0, hit, settled=hit - timedelta(seconds=1))
    b.update(1005.0, 1005.0, hit + timedelta(minutes=3), settled=hit + timedelta(seconds=1))
    assert (b.state(()).day_start, said(db)) == (1000.0, [])


def test_a_clock_that_was_set_back_does_not_hold_up_a_payment(db):
    b, paid = book(db), NOW + timedelta(minutes=2)
    settled(b, 1000.0)
    b.update(1500.0, 1500.0, paid, settled=paid)
    settled(b, 1500.0, paid - timedelta(hours=1))
    assert b.state(()).day_start == 1500.0


def test_a_comparison_by_a_clock_that_was_fast_says_nothing(db):
    b, now = book(db), NOW + timedelta(minutes=5)
    settled(b, 1000.0)
    b.update(1005.0, 1005.0, now, settled=now + timedelta(hours=1))
    b.update(1005.0, 1005.0, now + timedelta(seconds=1), settled=now + timedelta(hours=1))
    assert (b.state(()).day_start, said(db)) == (1000.0, [])


def test_costs_that_are_taken_at_the_entry_are_no_payment_later(db):
    """Many brokers take half of the commission at once, and the books hear of it when the trade ends."""
    b = book(db)
    settled(b, 1000.0)
    settled(b, 999.88, NOW + timedelta(minutes=1), exposures=(open_risk(),))
    ended(db, -0.24)
    settled(b, 999.76, NOW + timedelta(minutes=2))
    assert (b.state(()).day_start, said(db)) == (1000.0, [])


def test_a_payment_during_a_trade_is_counted_in_full(db):
    b = book(db)
    settled(b, 1000.0)
    settled(b, 1499.88, NOW + timedelta(minutes=1), exposures=(open_risk(),))
    assert b.state(()).day_start == pytest.approx(1499.88)
    ended(db, -0.24)
    settled(b, 1499.76, NOW + timedelta(minutes=2))
    assert (b.state(()).day_start, b.state(()).peak) == (pytest.approx(1500.0), pytest.approx(1500.0))


def test_while_the_books_are_in_doubt_nothing_is_a_payment(db):
    b = book(db)
    settled(b, 1000.0)
    b.update(1005.0, 1005.0, NOW, settled=NOW)
    for second in range(5):
        b.update(1005.0, 1005.0, NOW + timedelta(seconds=second))
    assert b.state(()).day_start == 1000.0
    ended(db, 5.0)
    settled(b, 1005.0, NOW + timedelta(minutes=1))
    assert (b.state(()).day_start, b.state(()).peak) == (1000.0, 1005.0)


@pytest.mark.parametrize(("lost", "halted"), [(12.0, False), (60.0, True)], ids=["the day", "the drawdown"])
def test_money_that_nobody_explains_does_not_hide_a_loss_for_long(db, lost, halted):
    """Somebody has closed half of a position by hand, so the books are in doubt until the rest has gone."""
    b, paid = book(db), NOW + timedelta(minutes=2)
    settled(b, 1000.0)
    b.update(1100.0, 1100.0, paid)
    b.update(1100.0, 1100.0 - lost, paid + timedelta(minutes=4, seconds=59))
    state = b.state(())
    assert (state.over, state.halted, state.equity) == ("", "", 1000.0 - lost)
    b.update(1100.0, 1100.0 - lost, paid + timedelta(minutes=5))
    state = b.state(())
    assert f"strata dnia {lost:.2f}" in state.over
    assert bool(state.halted) is halted
    settled(b, 1100.0, paid + timedelta(minutes=6))
    assert (b.state(()).day_start, b.state(()).peak) == (1100.0, 1100.0)


def look_by_look(db, b: RiskBook, results: dict[int, float], until: int) -> int | None:
    """300 are paid in at the tenth second, while the books are in doubt for another reason.

    Every result is in the balance at its second, and the books hear of it two seconds later. Returns when
    the day is over.
    """
    balance = 1000.0
    for second in range(until):
        balance += (300.0 if second == 10 else 0.0) + results.get(second, 0.0)
        if (net := results.get(second - 2)) is not None:
            ended(db, net)
        b.update(balance, balance, NOW + timedelta(minutes=5, seconds=second))
        if b.state(()).over:
            return second
    return None


@pytest.mark.parametrize(
    "more", [{}, {750: -0.5}, {750: -0.5, 1020: -0.5}, {500 + n * 60: -0.5 for n in range(20)}]
)
def test_trades_that_end_do_not_help_a_payment_to_hide_a_loss(db, more):
    """Each of them changes for a moment how much money nobody can explain."""
    b = book(db)
    settled(b, 1000.0)
    noticed = look_by_look(db, b, {240: -6.0, 480: -6.0} | more, 1500)
    assert noticed is not None
    assert noticed - 480 <= 302


def test_a_profit_beside_an_old_payment_does_not_end_the_day(db):
    """The equity had it already, the balance has it now, and the books hear of it a moment later."""
    b, begun = book(db), NOW + timedelta(minutes=5)
    settled(b, 1000.0)
    ended(db, -12.0)
    for second in range(0, 400, 10):
        b.update(1288.0, 1294.0, begun + timedelta(seconds=second))
    b.update(1294.0, 1294.0, begun + timedelta(seconds=400))
    ended(db, 6.0)
    b.update(1294.0, 1294.0, begun + timedelta(seconds=401))
    state = b.state(())
    assert (state.over, state.equity) == ("", 994.0)


def test_a_second_payment_hides_a_loss_no_longer_than_the_first(db):
    b, begun = book(db), NOW + timedelta(minutes=5)
    settled(b, 1000.0)
    for second in range(0, 1000, 5):
        paid = 300.0 + (200.0 if second >= 400 else 0.0)
        b.update(
            1000.0 + paid, 1000.0 + paid - (12.0 if second >= 500 else 0.0), begun + timedelta(seconds=second)
        )
        if b.state(()).over:
            break
    assert second == 700


@pytest.mark.parametrize("paid", [50.0, 5000.0])
def test_a_payment_that_is_recognised_late_is_no_loss(db, paid):
    """It has been there for longer than unexplained money hides a loss, and now it belongs to the account."""
    b = book(db)
    settled(b, 1000.0)
    for minute in range(2, 17):  # somebody holds a position by hand
        b.update(1000.0 + paid, 1000.0 + paid, NOW + timedelta(minutes=minute))
    settled(b, 1000.0 + paid, NOW + timedelta(minutes=17))
    state = b.state(())
    assert (state.over, state.halted, state.day_start) == ("", "", 1000.0 + paid)


def test_a_profit_that_comes_during_a_restart_does_not_end_the_day(db):
    """The new process has never seen the account without it, and the books hear of it a moment later."""
    b = book(db)
    settled(b, 1000.0)
    ended(db, -12.0)
    b.update(988.0, 994.0, NOW + timedelta(minutes=2))
    b = book(db)
    b.update(994.0, 994.0, NOW + timedelta(minutes=3))
    assert b.state(()).over == ""
    ended(db, 6.0)
    b.update(994.0, 994.0, NOW + timedelta(minutes=3, seconds=2))
    assert (b.state(()).over, b.state(()).equity) == ("", 994.0)


def test_a_profit_that_the_books_learn_of_late_does_not_count_and_does_no_harm(db):
    b = book(db)
    settled(b, 1000.0)
    ended(db, -8.0)
    settled(b, 992.0, NOW + timedelta(minutes=1))
    for minute in range(2, 20):
        b.update(998.0, 998.0, NOW + timedelta(minutes=minute))
    state = b.state(())
    assert (state.over, state.halted, state.day_start, state.peak) == ("", "", 1000.0, 1000.0)
    ended(db, 6.0)
    settled(b, 998.0, NOW + timedelta(minutes=20))
    assert (b.state(()).equity, b.state(()).day_start, b.state(()).peak) == (998.0, 1000.0, 1000.0)


def test_money_that_is_gone_is_a_loss_and_hides_no_payment(db):
    b = book(db)
    settled(b, 1000.0)
    settled(b, 994.0, NOW + timedelta(minutes=1))  # a fee, or a trade that somebody made by hand
    assert (b.state(()).day_start, b.state(()).peak) == (1000.0, 1000.0)
    settled(b, 1994.0, NOW + timedelta(minutes=2))
    assert (b.state(()).day_start, b.state(()).peak) == (2000.0, 2000.0)


def test_another_account_counts_from_its_own_money(db):
    b = book(db)
    settled(b, 1000.0, account="1@A")
    b.update(985.0, 985.0, NOW, account="1@A")
    assert b.state(()).over
    b.halt("nieznany blad brokera", now=NOW)
    settled(b, 900.0, NOW + timedelta(minutes=1), account="2@B")
    settled(b, 900.0, NOW + timedelta(minutes=2), account="2@B")
    state = b.state(())
    assert (state.day_start, state.peak) == (900.0, 900.0)
    assert "dzienny limit" in state.over  # changing the account is no way to go on after a lost day
    assert state.halted == "nieznany blad brokera"  # whatever it was, a person has to look at it
    settled(b, 9000.0, NOW + timedelta(hours=7), account="3@C")
    state = b.state(())
    assert (state.day_start, state.peak, state.over) == (9000.0, 9000.0, "")
    text = "inny rachunek albo inna jego czesc niz dotad, limity licza sie od"
    assert said(db)[-3:] == ["handel zatrzymany: nieznany blad brokera", f"{text} 900.00", f"{text} 9000.00"]


def test_only_a_part_of_the_account_is_at_stake(db):
    b = part(db)
    b.update(50_000.0, 50_000.0, NOW)
    state, view = b.state(()), b.view(())
    assert (state.balance, state.equity, state.day_start, state.peak) == (1000.0,) * 4
    assert (view.per_trade, view.day_limit, view.drawdown_limit) == (2.5, 10.0, 50.0)
    assert b.beyond == 49_000.0
    b.update(49_991.0, 49_990.0, NOW + timedelta(minutes=1))
    assert (b.state(()).balance, b.state(()).equity) == (991.0, 990.0)
    assert b.state(()).over == "strata dnia 10.00 przekroczyla dzienny limit 10.00"
    rows = db.query("SELECT balance, equity FROM equity ORDER BY ts")
    assert [tuple(r) for r in rows] == [(1000.0, 1000.0), (991.0, 990.0)]


def test_in_the_risky_mode_a_day_may_cost_a_third_and_no_fall_stops_the_desk(db):
    b = RiskBook(db, RiskLimits(risky=True), Mode.DEMO)
    b.update(1000.0, 1000.0, NOW)
    view = b.view(())
    assert (view.risky, view.per_trade, view.open_limit, view.day_limit) == (True, 100.0, 300.0, 300.0)
    b.update(701.0, 701.0, NOW + timedelta(minutes=1))
    assert b.state(()).over == ""
    b.update(700.0, 700.0, NOW + timedelta(minutes=2))
    assert b.state(()).over == "strata dnia 300.00 przekroczyla dzienny limit 300.00"
    b.update(490.0, 490.0, NOW + timedelta(days=1))  # the next day begins with what is left
    assert (b.state(()).over, b.state(()).halted) == ("", "")
    assert (b.view(()).day_limit, b.view(()).per_trade) == (pytest.approx(147), pytest.approx(24.5))
    b.update(20.0, 20.0, NOW + timedelta(days=2))
    assert b.state(()).halted == ""
    assert not RiskBook(db, LIMITS, Mode.DEMO).view(()).risky


def test_the_part_keeps_what_it_earns_and_a_restart_does_not_refill_it(db):
    part(db).update(50_000.37, 50_000.37, NOW)
    for net, now, holds in ((100.0, NOW, 1100.0), (-140.0, NOW + timedelta(days=1), 960.0)):
        ended(db, net)
        b = part(db)
        settled(b, 49_000.37 + holds, now)
        assert (b.state(()).equity, b.beyond) == (holds, 49_000.37)
    assert not [text for text in said(db) if "przybylo" in text or "rachunek" in text]


def test_a_payment_belongs_to_the_part_as_well(db):
    b = part(db)
    settled(b, 50_000.0)
    settled(b, 50_200.0, NOW + timedelta(minutes=1))
    state = b.state(())
    assert (state.equity, state.day_start, state.peak) == (1200.0, 1200.0, 1200.0)
    assert ["na rachunku przybylo 200.00" in text for text in said(db)] == [True]


def test_money_that_nobody_has_explained_yet_is_not_there_for_a_part_either(db):
    b = part(db)
    settled(b, 50_000.0)
    b.update(50_300.0, 50_300.0, NOW + timedelta(minutes=1))
    assert (b.state(()).balance, b.state(()).equity) == (1000.0, 1000.0)


def test_an_account_with_less_than_the_part_counts_in_full(db):
    b = part(db)
    b.update(400.0, 410.0, NOW)
    assert (b.state(()).balance, b.state(()).equity, b.beyond) == (400.0, 410.0, 0.0)


def test_another_part_of_an_account_counts_from_its_own_money(db):
    book(db).update(50_000.0, 50_000.0, NOW, account="a")
    for b, money in ((part(db), 1000.0), (part(db, 2000.0), 2000.0), (book(db), 50_000.0)):
        b.update(50_000.0, 50_000.0, NOW + timedelta(minutes=1), account="a")
        state = b.state(())
        assert (state.equity, state.day_start, state.peak) == (money,) * 3
        assert (state.halted, state.over) == ("", "")
        assert f"inna jego czesc niz dotad, limity licza sie od {money:.2f}" in said(db)[-1]
    book(db).halt("nieznany blad brokera", now=NOW)
    again = part(db)
    again.update(50_000.0, 50_000.0, NOW + timedelta(minutes=2), account="a")
    assert again.state(()).halted == "nieznany blad brokera"


@pytest.mark.parametrize(("left", "anew"), [(10_000.0, 1000.0), (1000.0, 1000.0), (600.0, 600.0)])
def test_a_part_that_is_gone_begins_anew_when_a_person_says_so(db, left, anew):
    """The demo account has been set back, so more is missing than the desk had: no reason to go on."""
    b = part(db)
    b.update(50_000.0, 50_000.0, NOW)
    for minute in (1, 2):
        b.update(left, left, NOW + timedelta(minutes=minute))
        assert f"obsuniecie {50_000 - left:.2f}" in b.state(()).halted
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="nowe saldo demo")
    tomorrow = NOW + timedelta(days=1)
    for minute in (0, 1):
        b.update(left, left, tomorrow + timedelta(minutes=minute))
        state = b.state(())
        assert (state.halted, state.over) == ("", "")
        assert (state.equity, state.day_start, state.peak) == (anew,) * 3
    assert [f"licza sie od {anew:.2f}" in text for text in said(db)].count(True) == 1


@pytest.mark.parametrize("left", [5000.0, 9000.0])
def test_a_part_that_is_gone_breaks_no_limit_of_the_day(db, left):
    """The halt says enough. The desk trades again on the day on which a person lifts it."""
    b = part(db)
    b.update(10_000.0, 10_000.0, NOW)
    b.update(left, left, NOW + timedelta(minutes=1))
    told = len(said(db, "warning"))
    for day in (1, 2):
        b.update(left, left, NOW + timedelta(days=day))
    assert len(said(db, "warning")) == told
    assert b.state(()).halted
    later = NOW + timedelta(days=2, minutes=1)
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=later, reason="nowe saldo demo")
    b.update(left, left, later)
    state = b.state(())
    assert (state.halted, state.over, state.equity) == ("", "", 1000.0)


def test_a_part_that_has_only_lost_is_not_filled_up_by_a_person_either(db):
    b = part(db)
    b.update(50_000.0, 50_000.0, NOW)
    b.update(49_900.0, 49_900.0, NOW + timedelta(minutes=1))
    assert b.state(()).halted
    riskbook.resume(db, Mode.DEMO, actor="wlasciciel", now=NOW, reason="gramy dalej")
    b.update(49_900.0, 49_900.0, NOW + timedelta(minutes=2))
    assert (b.state(()).halted, b.state(()).equity, b.state(()).peak) == ("", 900.0, 900.0)


# -- half of the drawdown --------------------------------------------------------------------------


def eased(db) -> list[str]:
    return [e.payload["message"] for e in db.events(ref="phone:eased:DEMO")]


def test_the_owner_hears_once_that_the_risk_has_been_halved(db):
    """On a small account hardly anything fits then, and nothing else would tell why the desk is so quiet."""
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(975.5, 975.5, NOW + timedelta(minutes=1))
    assert eased(db) == []
    for minute, equity in enumerate((975.0, 974.0, 976.0, 975.0, 980.0, 974.0), start=2):
        b.update(equity, equity, NOW + timedelta(minutes=minute))
    [text] = eased(db)
    assert "obsuniecie 25.00" in text
    assert "o polowe" in text
    assert db.events(ref="phone:eased:DEMO")[0].severity == "warning"
    again = book(db)
    again.update(974.0, 974.0, NOW + timedelta(hours=1))
    assert len(eased(db)) == 1


def test_after_a_recovery_the_next_halving_is_told_again(db):
    b = book(db)
    for minute, equity in enumerate((1000.0, 974.0, 987.4, 974.0, 987.5, 974.0)):
        b.update(equity, equity, NOW + timedelta(minutes=minute))
    assert len(eased(db)) == 2


def test_a_payment_does_not_make_an_old_halving_news(db):
    """For a minute the new money hides the loss, because nobody knows yet where it comes from."""
    b = book(db)
    settled(b, 1000.0)
    ended(db, -30.0)
    for minute, balance in ((2, 970.0), (4, 1070.0), (6, 1170.0)):
        settled(b, balance, NOW + timedelta(minutes=minute))
    assert (b.state(()).equity, b.state(()).peak) == (1170.0, 1200.0)
    assert len(eased(db)) == 1


def test_a_halt_says_enough(db):
    b = book(db)
    b.update(1000.0, 1000.0, NOW)
    b.update(940.0, 940.0, NOW + timedelta(minutes=1))
    assert b.state(()).halted
    assert eased(db) == []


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
        b.update(1000.0, 1001.0, NOW + timedelta(seconds=50))  # a new peak cannot wait
        assert writes() != before
        before = writes()
        b.update(1000.0, 950.0, NOW + timedelta(seconds=51))  # and neither can a halt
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
