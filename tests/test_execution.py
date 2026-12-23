"""Orders and what becomes of them, on the MetaTrader adapter with a broker that misbehaves on demand."""

import copy
import random
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from desk.broker.base import BrokerError
from desk.broker.mt5 import Mt5Broker
from desk.domain import Check, ExitReason, Mode, OrderRequest, Outcome, Side, Signal
from desk.execution import Executor, Exit
from desk.gate import Verdict
from desk.risk import RiskLimits
from desk.riskbook import RiskBook, resume
from desk.store.db import Database, parse
from tests.broker.fake_mt5 import CHOSEN, FakeMt5, ManualClock

MAGIC = 7
#: Tuesday 10 November 2026, 10:00:02 New York
START = datetime(2026, 11, 10, 15, 0, 2, tzinfo=UTC)


class Rig:
    """A demo account with 1000 dollars, gold at 3600.00 / 3600.18, and the module under test."""

    def __init__(self, folder, *, hedging=True):
        self.clock = ManualClock(START)
        self.api = FakeMt5(self.clock, hedging=hedging)
        self.broker = Mt5Broker(CHOSEN, self.clock, self.api)
        self.broker.connect()
        self.db = Database(folder / "desk.db")
        self.book = RiskBook(self.db, RiskLimits(), Mode.DEMO)
        account = self.broker.account()
        self.book.update(account.balance, account.equity, self.clock.now())
        self.start = self.clock.now()
        self.desk = self.restart()

    def restart(self, **more) -> Executor:
        self.desk = Executor(self.db, self.broker, self.book, self.clock, mode=Mode.DEMO, magic=MAGIC, **more)
        return self.desk

    def new_process(self) -> None:
        """It knows what is on the disk and nothing else."""
        self.broker = Mt5Broker(CHOSEN, self.clock, self.api)
        self.broker.connect()
        self.restart()

    def signal(self, **changes) -> Signal:
        t = self.start
        good = Signal("trend-1", "f" * 16, "XAUUSD", Side.LONG, t, 10.0, None, t + timedelta(hours=4))
        return replace(good, **changes)

    def verdict(self, **changes) -> Verdict:
        """0.01 lot is one ounce, so ten dollars down to the stop cost ten dollars."""
        return replace(Verdict((), 0.01, 10.0, 3600.18, 3590.18, 0.0), **changes)

    def open(self, signal=None, **verdict) -> None:
        self.desk.open(signal or self.signal(), "XAUUSD", self.verdict(**verdict))

    def wait(self, seconds, every=1.0) -> None:
        """Let the desk look at the account again and again, as the trader does."""
        end = self.clock.now() + timedelta(seconds=seconds)
        while self.clock.now() < end:
            self.clock.advance(seconds=every)
            self.desk.reconcile()

    @property
    def intent(self) -> sqlite3.Row:
        [row] = self.db.query("SELECT * FROM intents")
        return row

    @property
    def halted(self) -> str:
        return self.book.state(()).halted

    def orders(self):
        """What the journal says about orders, oldest first."""
        return [e.payload for e in reversed(self.db.events(kind="order"))]

    def alarms(self) -> list[str]:
        return [str(e.payload) for e in self.db.events(min_severity="critical")]

    def foreign(self, magic=0, comment="", symbol="XAUUSD", side=Side.LONG, sl=0.0) -> None:
        """Somebody else trades on the same account."""
        kind = self.api.ORDER_TYPE_BUY if side is Side.LONG else self.api.ORDER_TYPE_SELL
        order = {"action": 1, "symbol": symbol, "type": kind, "volume": 0.02, "type_filling": 0}
        assert self.api.order_send(order | {"magic": magic, "comment": comment, "sl": sl}).retcode == 10009
        self.api.sent.clear()


@pytest.fixture(params=[True, False], ids=["hedging", "netting"])
def rig(tmp_path, request):
    made = Rig(tmp_path, hedging=request.param)
    yield made
    made.db.close()


@pytest.fixture
def one(tmp_path):
    """For what does not depend on the kind of account."""
    made = Rig(tmp_path)
    yield made
    made.db.close()


# -- opening ---------------------------------------------------------------------------------------


def test_an_order_carries_its_stop_and_the_number_of_its_intent(rig):
    rig.open(tp=3620.18)
    [sent] = rig.api.sent
    assert (sent["symbol"], sent["volume"], sent["sl"], sent["tp"]) == ("XAUUSD", 0.01, 3590.18, 3620.18)
    assert (sent["magic"], sent["comment"], sent["position"]) == (MAGIC, rig.intent["id"], 0)
    assert len(rig.intent["id"]) <= 20
    row = rig.intent
    assert (row["state"], row["fill_price"], row["fill_volume"]) == ("OPEN", 3600.18, 0.01)
    assert (row["mode"], row["market"], row["risk_money"]) == ("DEMO", "XAUUSD", 10.0)
    [holding] = rig.desk.holdings
    assert holding.position.identifier == row["position_ticket"] == row["broker_order"]
    assert rig.desk.doubts == ()
    [step] = rig.orders()
    assert (step["action"], step["outcome"], step["code"]) == ("open", "FILLED", 10009)
    assert (step["intent"], step["price"], step["volume"]) == (row["id"], 3600.18, 0.01)


def test_one_signal_leads_to_one_order_also_after_a_restart(one):
    one.open()
    one.open()
    one.restart()
    one.open()
    assert len(one.api.sent) == 1
    one.open(one.signal(strategy_id="trend-2"))  # another strategy with the same idea is another signal
    assert len(one.api.sent) == 2


def test_an_order_leaves_as_long_as_its_signal_lives_and_no_longer(one):
    """Sixty seconds from the end of the bar, and not from the moment at which somebody decided about it."""
    closed = one.clock.now()
    one.clock.advance(seconds=50)
    write = one.desk._set

    def slow(name, **values):
        write(name, **values)
        if values.get("state") == "SENT":  # another process held the database
            one.clock.advance(seconds=14)

    one.desk._set = slow
    one.open(one.signal(bar_close=closed))
    assert one.api.sent == []
    assert (one.intent["state"], "minal czas" in one.intent["message"]) == ("REJECTED", True)


def test_the_owner_hears_that_the_broker_took_a_position_away(one):
    """A stop-out: the margin was gone, which the limits should have made impossible."""
    one.open()
    deals, by_stop = one.api.history_deals_get, one.api.DEAL_REASON_SL
    one.api.history_deals_get = lambda *a: tuple(
        copy.replace(d, reason=one.api.DEAL_REASON_SO) if d.reason == by_stop else d for d in deals(*a)
    )
    one.api.price("XAUUSD", 3589.0)
    one.wait(5)
    assert (one.intent["state"], one.intent["exit_reason"]) == ("CLOSED", "BROKER")
    [alarm] = one.alarms()
    assert "zamkniete poza systemem (SO)" in alarm


def test_a_refused_signal_never_reaches_the_broker(one):
    with pytest.raises(ValueError, match="bramk"):
        one.open(checks=(Check("kill", False),))
    assert one.api.sent == []
    assert one.db.query("SELECT * FROM intents") == []


@pytest.fixture
def busy(monkeypatch) -> list[str]:
    """Another process holds the database just when the desk notes that the first order leaves."""
    note, failed = Executor._set, list[str]()

    def locked(self, name, **values):
        if values.get("state") == "SENT" and not failed:
            failed.append(name)
            raise sqlite3.OperationalError("database is locked")
        note(self, name, **values)

    monkeypatch.setattr(Executor, "_set", locked)
    return failed


def test_an_order_that_broke_off_before_it_left_can_be_tried_again(one, busy):
    with pytest.raises(sqlite3.OperationalError):
        one.open()
    assert (one.intent["state"], one.api.sent) == ("PENDING", [])
    one.open()
    assert one.intent["state"] == "OPEN"
    assert len(one.api.sent) == 1


def test_an_order_that_has_not_left_in_time_is_dropped(one, busy):
    """It would count as a trade of the day until the next start, and look like an order on its way."""
    with pytest.raises(sqlite3.OperationalError):
        one.open()
    one.wait(60, every=5)
    assert one.intent["state"] == "PENDING"  # until then it can still be sent
    one.wait(5)
    assert (one.intent["state"], one.api.sent, one.desk.doubts) == ("ABANDONED", [], ())
    [said] = one.db.events(kind="books", min_severity="warning")
    assert "nie wyslano" in said.payload["message"]
    one.wait(60, every=5)
    assert len(one.db.events(kind="books", min_severity="warning")) == 1


def slowly(one, seconds, price=3600.0) -> None:
    """The terminal thinks about the question before the order while the price goes on."""
    check = one.api.order_check

    def answer(request):
        found = check(request)
        one.clock.advance(seconds=seconds)
        one.api.price("XAUUSD", price)
        return found

    one.api.order_check = answer


@pytest.mark.parametrize(
    ("seconds", "price", "why"), [(61, 3600.0, "czas"), (40, 3605.0, "cena"), (40, 3596.0, "cena")]
)
def test_an_order_does_not_leave_when_its_signal_or_its_price_has_grown_old(one, seconds, price, why):
    """The volume belongs to the price that the gate has seen: any other would risk another amount."""
    slowly(one, seconds, price)
    one.open(deviation=100)
    assert one.api.sent == []
    assert one.intent["state"] == "REJECTED"
    assert why in one.intent["message"]
    assert one.desk.doubts == ()
    assert not one.halted
    [said] = one.db.events(kind="order")
    assert said.severity == "warning"


def test_a_small_move_before_the_order_is_part_of_the_slippage_that_the_gate_has_allowed(one):
    slowly(one, 40, 3600.4)
    one.open(deviation=100)
    [sent] = one.api.sent
    assert (sent["price"], sent["deviation"]) == (3600.58, 60)
    assert one.intent["state"] == "OPEN"


@pytest.mark.parametrize(("seconds", "asked"), [(0, 6), (25, 3)])
def test_a_terminal_that_stays_silent_is_not_asked_for_ever(one, seconds, asked):
    """Each question can take long, and meanwhile nobody looks after the other positions."""
    questions = []

    def silent(request):
        questions.append(request)
        one.clock.advance(seconds=seconds)
        one.api._fail(-10005)

    one.api.order_check = silent
    one.open()
    assert len(questions) == asked
    assert (one.intent["state"], one.intent["code"], one.api.sent) == ("REJECTED", -10005, [])
    assert not one.halted


def test_a_broker_that_refuses_is_not_asked_again(one):
    questions, check = [], one.api.order_check

    def counted(request):
        questions.append(request)
        return check(request)

    one.api.order_check = counted
    one.api.account["margin_free"] = one.api.account["balance"] = 1.0
    one.open()
    assert one.intent["state"] == "REJECTED"
    assert len(questions) == 1


def test_an_entry_does_not_leave_when_the_switch_is_pressed_during_the_very_last_question(one, monkeypatch):
    """The prices and the account are asked for once more, right before the order."""
    send, account, sending, pressed = one.broker.send, one.api.account_info, [], []

    def asked():
        pressed.extend(sending)
        return account()

    monkeypatch.setattr(one.broker, "send", lambda request: sending.append(True) or send(request))
    monkeypatch.setattr(one.api, "account_info", asked)
    one.restart(stopped=lambda: "wylacznik awaryjny (panel): boje sie" if pressed else "")
    one.open()
    assert pressed
    assert one.api.sent == []
    assert one.intent["state"] == "REJECTED"
    assert "boje sie" in one.intent["message"]


@pytest.mark.parametrize("silent", [False, True], ids=["a slow answer", "no answer"])
def test_an_entry_does_not_leave_after_the_switch_was_pressed(one, monkeypatch, silent):
    """The terminal has taken its time for the questions that come before an order."""
    pressed, check = [], one.broker.check

    def slow(request):
        pressed.append(one.clock.now())
        answer = check(request)
        return replace(answer, outcome=Outcome.REJECTED, code=-10005) if silent else answer

    monkeypatch.setattr(one.broker, "check", slow)
    one.restart(stopped=lambda: "wylacznik awaryjny (panel): boje sie" if pressed else "")
    one.open()
    assert one.api.sent == []
    assert len(pressed) == 1
    assert one.intent["state"] == "REJECTED"
    if not silent:
        assert "boje sie" in one.intent["message"]


def test_the_intent_is_on_disk_before_the_broker_hears_of_it(one, monkeypatch):
    seen, send = [], one.api.order_send

    def spy(request):
        with closing(sqlite3.connect(one.db.path)) as other:
            seen.extend(other.execute("SELECT id, state FROM intents").fetchall())
        return send(request)

    monkeypatch.setattr(one.api, "order_send", spy)
    one.open()
    assert seen == [(one.intent["id"], "SENT")]


def test_an_order_that_the_broker_would_not_take_is_not_sent(one):
    one.open(volume=0.015)
    assert one.api.sent == []
    assert (one.intent["state"], one.intent["code"]) == ("REJECTED", 10014)
    assert one.desk.holdings == []
    assert one.desk.doubts == ()
    assert "10014" in str(one.orders())


@pytest.mark.parametrize(("code", "alarm"), [(10004, False), (10018, False), (10030, True), (10027, True)])
def test_a_rejected_order_is_over_and_a_wrong_setting_rings_the_phone(one, code, alarm):
    one.api.script(retcode=code)
    one.open()
    assert (one.intent["state"], one.intent["code"]) == ("REJECTED", code)
    one.wait(30)
    assert len(one.api.sent) == 1
    assert one.desk.doubts == ()
    assert not one.halted
    assert bool(one.alarms()) is alarm


def test_a_partial_fill_counts_with_the_volume_that_was_filled(rig):
    rig.api.script(retcode=10010, volume=0.01)
    rig.open(volume=0.04, risk=40.0)
    row = rig.intent
    assert (row["state"], row["fill_volume"], row["risk_money"]) == ("OPEN", 0.01, 10.0)
    [exposure] = rig.desk.exposures()
    assert exposure.risk == pytest.approx(10.0)
    assert exposure.bet == "metale w gore"


def test_an_order_that_is_filled_in_two_parts_counts_as_a_whole(one):
    """The answer is lost, and the first look finds only a part of the order at the broker."""
    one.api.script(retcode=10012, volume=0.01, fills_after=0)
    one.open(volume=0.03, risk=30.0)
    assert (one.intent["fill_volume"], one.intent["risk_money"]) == (0.01, pytest.approx(10.0))
    one.api._open[0].volume = 0.03
    one.wait(1)
    assert (one.intent["fill_volume"], one.intent["risk_money"]) == (0.03, pytest.approx(30.0))
    assert one.desk.doubts == ()
    one.api._open[0].volume = 0.04  # more than the desk has ordered
    one.wait(1)
    assert "wieksza" in one.desk.doubts[0]


def test_the_risk_follows_from_the_real_entry_and_the_real_stop(one):
    send = one.api.order_send

    def fill(request):
        one.api.price("XAUUSD", 3601.0)  # it moved while the order was on its way
        return send(request)

    one.api.order_send = fill
    one.open()
    assert one.intent["fill_price"] == 3601.18
    assert one.desk.exposures()[0].risk == pytest.approx(11.0)


# -- no clear answer -------------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [{"retcode": 10012}, {"error": -10002}, {"retcode": 10008}])
def test_an_order_filled_without_an_answer_is_found(rig, answer):
    rig.api.script(**answer, fills_after=0)
    rig.open()
    rig.wait(2)
    assert rig.intent["state"] == "OPEN"
    assert rig.intent["fill_price"] == 3600.18
    assert rig.desk.holdings[0].position is not None
    assert rig.desk.doubts == ()
    assert not rig.halted
    assert len(rig.api.sent) == 1


@pytest.mark.parametrize("retcode", [10009, 10010])
def test_an_answer_without_the_number_of_the_order_is_looked_up(rig, retcode):
    send = rig.api.order_send
    rig.api.order_send = lambda request: copy.replace(send(request), order=0)
    rig.api.script(retcode=retcode, volume=0.01)
    rig.open()
    [position] = rig.api.positions_get()
    assert (rig.intent["state"], rig.intent["position_ticket"]) == ("OPEN", position.identifier)
    rig.wait(5)
    assert rig.desk.doubts == ()
    assert not rig.halted
    assert len(rig.api.sent) == 1


def test_while_an_order_is_in_doubt_nothing_else_may_be_opened_and_its_risk_counts(one):
    one.api.script(retcode=10012)
    one.open()
    assert one.intent["state"] == "UNKNOWN"
    [doubt] = one.desk.doubts
    assert one.intent["id"] in doubt
    assert "XAUUSD" in doubt
    assert one.desk.exposures()[0].risk == 10.0
    assert one.alarms() == []
    one.wait(130)
    assert len(one.alarms()) == 1  # two minutes without a trace


def test_an_order_without_a_trace_is_given_up_after_an_hour_and_never_repeated(one):
    one.api.script(error=-10002)
    one.open()
    one.wait(3590, every=10)
    assert one.intent["state"] == "UNKNOWN"
    one.wait(30, every=10)
    assert one.intent["state"] == "ABANDONED"
    assert one.desk.doubts == ()
    assert one.desk.holdings == []
    assert not one.halted
    assert len(one.api.sent) == 1


def test_an_order_is_not_given_up_while_the_history_does_not_answer(one):
    one.api.script(error=-10002)
    one.api.broken["history_deals_get"] = -1
    one.open()
    one.wait(3 * 3600, every=7)
    assert one.intent["state"] == "UNKNOWN"
    assert one.desk.doubts
    del one.api.broken["history_deals_get"]
    one.wait(11)
    assert one.intent["state"] == "ABANDONED"


def test_an_order_in_doubt_that_was_filled_and_stopped_out_is_settled(rig):
    rig.api.script(retcode=10012, fills_after=0)
    rig.api.broken["positions_get"] = -1  # the terminal is silent at the worst moment
    with pytest.raises(BrokerError):
        rig.open()
    rig.clock.advance(seconds=20)
    rig.api.price("XAUUSD", 3590.0)
    del rig.api.broken["positions_get"]
    rig.wait(2)
    row = rig.intent
    assert (row["state"], row["exit_reason"]) == ("CLOSED", "STOP")
    assert row["net"] == pytest.approx(rig.broker.account().balance - 1000)


def test_a_broker_that_replaces_the_comment_does_not_hide_the_position(one, monkeypatch):
    send = one.api.order_send
    monkeypatch.setattr(one.api, "order_send", lambda order: send({**order, "comment": "broker"}))
    one.api.script(retcode=10012, fills_after=0)
    one.open()
    one.wait(2)
    assert one.intent["state"] == "OPEN"
    assert one.desk.doubts == ()
    assert not one.halted


def test_a_fill_that_comes_much_too_late_is_closed_and_stops_the_desk(rig):
    rig.api.script(retcode=10012, fills_after=1800)
    rig.open()
    rig.wait(1790, every=10)
    assert rig.db.one("SELECT state FROM intents")["state"] == "UNKNOWN"
    rig.wait(60)
    assert rig.api.positions_get() == ()
    assert "spozni" in rig.halted
    assert rig.alarms()
    rows = {r["strategy_id"]: r for r in rig.db.query("SELECT * FROM intents")}
    assert rows["trend-1"]["state"] == "ABANDONED"  # its result says nothing about the strategy
    [other] = [r for name, r in rows.items() if name != "trend-1"]
    assert (other["state"], other["exit_reason"]) == ("CLOSED", "KILL")
    assert other["net"] == pytest.approx(rig.broker.account().balance - 1000)


def test_a_late_fill_that_was_stopped_out_before_anybody_saw_it_is_in_the_books(rig):
    rig.api.script(retcode=10012, fills_after=600)
    rig.open(volume=0.02, risk=20.0)
    rig.wait(590, every=5)
    rig.clock.advance(seconds=11)
    rig.api._settle()  # filled now, and the price falls through the stop at once
    rig.api.price("XAUUSD", 3580.0)
    rig.wait(5)
    late, booked = rig.db.query("SELECT * FROM intents ORDER BY state")
    assert (late["state"], late["net"]) == ("ABANDONED", None)
    assert (booked["state"], booked["strategy_id"], booked["exit_reason"]) == ("CLOSED", "nieznana", "STOP")
    entry, _ = rig.broker.deals(parse(late["created"]), rig.clock.now())
    assert (booked["volume"], booked["fill_volume"], parse(booked["fill_time"])) == (0.02, 0.02, entry.time)
    assert booked["net"] == pytest.approx(rig.broker.account().balance - 1000)
    assert booked["r_multiple"] == pytest.approx(booked["net"] / 20, rel=0.01)
    assert "spozni" in rig.halted


def test_a_late_fill_that_only_the_history_shows_stops_the_desk_too(one):
    one.api.script(retcode=10012, fills_after=600)
    one.open()
    shown, one.api.positions_get = one.api.positions_get, lambda **_: ()
    one.wait(610, every=5)
    assert "spozni" in one.halted
    one.api.positions_get = shown
    one.wait(5)
    assert one.api.positions_get() == ()
    rows = {r["strategy_id"]: r["state"] for r in one.db.query("SELECT * FROM intents")}
    assert rows == {"trend-1": "ABANDONED", "nieznana": "CLOSED"}


@pytest.mark.parametrize("script", [{"retcode": 10999}, {"raises": OSError("pipe")}])
def test_an_answer_that_nobody_knows_stops_the_desk(one, script):
    one.api.script(**script)
    one.open()
    assert one.intent["state"] == "UNKNOWN"
    assert one.halted


def test_an_answer_that_nobody_knows_stops_the_desk_also_when_nobody_can_write_it_down(one, busy_at):
    """The position is found a second later and looks like any other."""
    one.api.script(retcode=10999, fills_after=0)
    lost = busy_at('"open"')
    with pytest.raises(sqlite3.OperationalError):
        one.open()
    one.wait(5)
    assert lost
    assert one.halted


@pytest.mark.parametrize("what", ["open", "close"])
def test_a_halt_is_not_lost_when_the_database_is_held_from_the_answer_on(one, monkeypatch, what):
    """Nobody else knows the answer, so the reason waits in memory until it can be written down."""
    if what == "close":
        one.open()
    write, held = Database.write, []

    def refused(db):
        if held:
            raise sqlite3.OperationalError("database is locked")
        return write(db)

    monkeypatch.setattr(Database, "write", refused)
    with monkeypatch.context() as during:
        send = one.api.order_send
        during.setattr(one.api, "order_send", lambda order: (held.append(order), send(order))[1])
        one.api.script(retcode=10999, fills_after=0)
        act = one.open if what == "open" else lambda: one.desk.close(one.desk.holdings[0], ExitReason.TIME)
        with pytest.raises(sqlite3.OperationalError):
            act()
    held.clear()
    one.wait(5)
    assert "nierozpoznana odpowiedz" in one.halted
    assert len(one.alarms()) == 1
    assert one.intent["state"] == ("OPEN" if what == "open" else "CLOSED")
    assert len(one.api.sent) == (1 if what == "open" else 2)


# -- positions that cannot be trusted ----------------------------------------------------------------


def test_a_position_without_a_stop_is_closed_at_once(rig, monkeypatch):
    send = rig.api.order_send
    monkeypatch.setattr(rig.api, "order_send", lambda o: send({k: v for k, v in o.items() if k != "sl"}))
    rig.open()
    rig.wait(3)
    assert rig.api.positions_get() == ()
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "KILL")
    assert "stop" in rig.halted


def test_a_position_of_the_desk_that_the_books_do_not_know_is_closed(rig):
    rig.foreign(magic=MAGIC, comment="old", sl=3500.0)
    rig.wait(3)
    assert rig.api.positions_get() == ()
    assert rig.halted
    assert rig.alarms()
    row = rig.intent
    assert (row["state"], row["exit_reason"], row["volume"]) == ("CLOSED", "KILL", 0.02)
    assert row["net"] == pytest.approx(rig.broker.account().balance - 1000)


def test_an_unknown_position_goes_also_when_its_risk_cannot_be_told(rig):
    """The stop is so near that the loss is less than half a cent, and the terminal rounds it to nothing."""
    rig.api.symbols["XAUUSD"]["trade_contract_size"] = 1.0
    rig.foreign(magic=MAGIC, comment="old", sl=3599.9)
    rig.api._open[0].volume = 0.01
    rig.wait(3)
    assert rig.api.positions_get() == ()
    assert rig.halted


def test_a_position_of_somebody_else_blocks_new_orders_and_is_never_touched(one):
    one.foreign()
    one.wait(5)
    [doubt] = one.desk.doubts
    assert "XAUUSD" in doubt
    assert "0.02" in doubt
    assert len(one.api.positions_get()) == 1
    assert one.api.sent == []
    assert one.desk.exposures() == []
    assert not one.halted
    [warning] = one.db.events(min_severity="warning")
    assert "XAUUSD" in str(warning.payload)


def test_a_missing_position_blocks_new_orders_until_it_is_explained(one):
    one.open()
    kept, one.api._open = one.api._open, []
    one.wait(2)
    assert "XAUUSD" in one.desk.doubts[0]
    assert one.intent["state"] == "OPEN"
    assert one.alarms() == []
    one.wait(60)
    assert len(one.alarms()) == 1
    one.api._open = kept
    one.wait(1)
    assert one.desk.doubts == ()


def test_a_history_that_does_not_answer_keeps_nobody_from_closing_the_rest(rig):
    rig.open()
    rig.foreign(magic=MAGIC, comment="old", symbol="EURUSD", sl=1.0)
    rig.api.broken["history_deals_get"] = -1  # Terminal: Call failed
    rig.api.price("XAUUSD", 3590.0)  # the stop at the broker ends the gold trade
    rig.wait(5)
    assert rig.api.positions_get() == ()
    assert any("XAUUSD zniknela" in doubt for doubt in rig.desk.doubts)
    del rig.api.broken["history_deals_get"]
    rig.wait(15)
    assert rig.desk.doubts == ()
    assert {r["state"] for r in rig.db.query("SELECT state FROM intents")} == {"CLOSED"}


def test_a_position_that_comes_back_after_it_was_given_up_is_closed(one):
    """The books know its number already, from the first time."""
    one.foreign(magic=MAGIC, comment="old", sl=3500.0)
    one.api.broken["order_send"] = -1
    one.wait(5)
    assert one.intent["state"] == "CLOSING"
    kept, one.api._open = one.api._open, []
    one.wait(3700, every=20)
    assert one.intent["state"] == "ABANDONED"
    one.api._open = kept
    one.api.broken.clear()
    one.wait(5)
    assert one.api.positions_get() == ()
    assert one.intent["state"] == "CLOSED"


def test_what_the_broker_never_explains_ends_after_an_hour_with_a_halt(one):
    """The demo account has run out, and the owner has made a new one."""
    one.open()
    one.api._open.clear()
    one.api._deals.clear()
    one.wait(3590, every=10)
    assert one.desk.doubts
    assert not one.halted
    one.wait(30, every=10)
    assert one.desk.doubts == ()
    assert one.desk.holdings == []
    assert one.intent["state"] == "ABANDONED"
    assert "zamkniecia" in one.intent["message"]
    assert "XAUUSD zniknela" in one.halted  # so that `desk resume` can end it
    resume(one.db, Mode.DEMO, actor="test", now=one.clock.now(), reason="nowe konto")
    one.wait(3600, every=10)
    assert not one.halted


def test_what_the_history_has_not_been_asked_about_stays_in_doubt(one):
    one.open()
    one.api._open.clear()
    one.api.broken["history_deals_get"] = -1
    one.wait(3 * 3600, every=10)
    assert one.desk.doubts
    assert not one.halted
    assert one.intent["state"] == "OPEN"


# -- endings -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bid", "reason", "gross"),
    [(3590.0, "STOP", -10.18), (3620.18, "TARGET", 20.0), (3588.0, "STOP", -12.18)],
)
def test_the_books_take_the_result_from_the_deals_of_the_broker(rig, bid, reason, gross):
    rig.api.commission = 3.0  # per lot and side
    rig.open(tp=3620.18)
    rig.clock.advance(minutes=5)
    rig.api.price("XAUUSD", bid)
    rig.wait(1)
    row = rig.intent
    assert (row["state"], row["exit_reason"]) == ("CLOSED", reason)
    assert row["gross"] == pytest.approx(gross)
    assert row["costs"] == pytest.approx(-0.06)
    assert row["net"] == pytest.approx(gross - 0.06)
    assert row["net"] == pytest.approx(rig.broker.account().balance - 1000)
    assert row["r_multiple"] == pytest.approx((gross - 0.06) / 10)
    assert parse(row["close_time"]) - rig.start >= timedelta(minutes=5)
    assert rig.desk.holdings == []
    assert rig.desk.doubts == ()


def test_the_owner_hears_that_another_program_has_closed_a_position(one):
    """By its reason alone it could be the desk: every program that uses the package is an EXPERT."""
    one.open()
    [position] = one.api._open
    by = {"order": one.api._ticket(), "magic": 99, "comment": "", "reason": one.api.DEAL_REASON_EXPERT}
    price = one.api._exit_price(position.symbol, position.side)
    one.api._reduce(position, position.volume, price, one.clock.now(), by)
    one.wait(5)
    [event] = one.db.events(kind="trade")
    assert "zamkniete poza systemem (EXPERT)" in event.payload["message"]
    assert event.severity == "warning"


def test_a_position_closed_by_hand_is_settled_with_a_warning(one):
    one.open()
    ticket = one.api.positions_get()[0].ticket
    one.api.order_send(
        {"action": 1, "symbol": "XAUUSD", "type": 1, "volume": 0.01, "position": ticket, "type_filling": 0}
    )
    one.api._deals[-1]["reason"] = one.api.DEAL_REASON_MOBILE
    one.wait(1)
    assert (one.intent["state"], one.intent["exit_reason"]) == ("CLOSED", "BROKER")
    assert any("XAUUSD" in str(e.payload) for e in one.db.events(min_severity="warning"))


def test_closing_names_the_position_and_keeps_the_reason(rig):
    rig.open()
    [holding] = rig.desk.holdings
    rig.desk.close(holding, ExitReason.TIME)
    order = rig.api.sent[-1]
    assert (order["position"], order["volume"]) == (holding.position.ticket, 0.01)
    assert order["type"] == rig.api.ORDER_TYPE_SELL
    rig.wait(1)
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "TIME")
    assert rig.api.positions_get() == ()
    assert [o["action"] for o in rig.orders()] == ["open", "close"]


def test_a_stop_that_was_faster_than_the_closing_order_is_a_stop(one):
    one.open()
    [holding] = one.desk.holdings
    one.api.price("XAUUSD", 3589.0)
    one.desk.close(holding, ExitReason.TIME)
    one.wait(1)
    assert (one.intent["state"], one.intent["exit_reason"]) == ("CLOSED", "STOP")


def test_the_end_of_a_trade_is_in_the_books_and_in_the_journal_or_in_neither(one, busy_at):
    one.open()
    lost = busy_at('"STOP"')
    one.api.price("XAUUSD", 3589.0)
    with pytest.raises(sqlite3.OperationalError):
        one.wait(2)
    assert lost
    assert one.intent["state"] == "OPEN"
    one.wait(2)
    assert one.intent["state"] == "CLOSED"
    [told] = one.db.events(kind="trade")
    assert told.payload["reason"] == "STOP"


@pytest.mark.parametrize("never", ["sent", "shown"])
def test_the_journal_says_what_became_of_an_order_also_when_the_first_note_fails(
    one, monkeypatch, busy_at, never
):
    lost = busy_at("nie wyslano na czas" if never == "sent" else "broker nie pokazal go")
    if never == "sent":
        locked = sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(one.desk, "_busy", lambda _: (_ for _ in ()).throw(locked))
        with pytest.raises(sqlite3.OperationalError):
            one.open()
    else:
        one.api.script(error=-10001)
        one.open()
    with pytest.raises(sqlite3.OperationalError):
        one.wait(2 * 3600, every=10)
    one.wait(20, every=10)
    assert lost
    assert one.intent["state"] == "ABANDONED"
    told = [e.payload["message"] for e in one.db.events(kind="books")]
    assert len([text for text in told if text in lost[0]]) == 1


def test_the_alarm_about_a_position_that_does_not_close_is_repeated_when_the_first_note_fails(one, busy_at):
    one.open()
    one.api.broken["order_send"] = -1
    lost = busy_at("nie jest jeszcze zamknieta")
    one.desk.close(one.desk.holdings[0], ExitReason.TIME)
    one.wait(55)
    assert one.alarms() == []
    with pytest.raises(sqlite3.OperationalError):
        one.wait(10)
    one.wait(2)
    assert lost
    assert len(one.alarms()) == 1


def test_closing_is_repeated_with_growing_pauses_until_it_works(rig):
    rig.open()
    for _ in range(4):
        rig.api.script(retcode=10021)  # no prices
    rig.desk.close(rig.desk.holdings[0], ExitReason.END_OF_DAY)
    assert rig.intent["state"] == "CLOSING"
    assert len(rig.api.sent) == 2
    rig.wait(1)
    assert len(rig.api.sent) == 2
    rig.wait(9)
    assert len(rig.api.sent) == 4  # after two and seven seconds
    rig.wait(120)
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "END_OF_DAY")
    assert len(rig.api.sent) == 6


def test_closing_waits_for_nothing_when_the_obstacle_is_gone(one):
    """The button Algo Trading was off for half an hour."""
    one.open()
    one.api.terminal["trade_allowed"] = False
    one.desk.close(one.desk.holdings[0], ExitReason.END_OF_DAY)
    one.wait(1800)
    one.api.terminal["trade_allowed"] = True
    one.wait(61)
    assert one.api.positions_get() == ()


def test_who_leaves_does_not_wait_until_a_refused_closing_is_due(rig):
    """The button was off for minutes, and the desk is stopped right after somebody has switched it on."""
    rig.open()
    rig.api.terminal["trade_allowed"] = False
    rig.desk.close(rig.desk.holdings[0], ExitReason.END_OF_DAY)
    rig.wait(300)
    rig.api.terminal["trade_allowed"] = True
    rig.desk.hurry()
    rig.wait(2)
    assert rig.api.positions_get() == ()


def test_who_leaves_does_not_close_twice_what_may_be_closed_already(rig):
    """The server of a hedging account knows the ticket, so there another order does no harm."""
    rig.open()
    rig.api.script(retcode=10012, fills_after=8)
    rig.desk.close(rig.desk.holdings[0], ExitReason.KILL)
    rig.desk.hurry()
    rig.wait(9)
    assert rig.api.positions_get() == ()
    assert len(rig.api.sent) == (3 if rig.broker.hedging else 2)


def test_who_leaves_does_not_repeat_an_order_that_was_filled(rig):
    """The terminal shows it a moment later."""
    rig.open()
    rig.wait(5)
    rig.api.lag = 1.5
    rig.desk.close(rig.desk.holdings[0], ExitReason.KILL)
    rig.desk.hurry()
    rig.wait(4, every=0.5)
    assert rig.intent["state"] == "CLOSED"
    assert len(rig.api.sent) == 2


def test_closing_goes_on_when_the_clock_is_set_back(rig):
    rig.open()
    rig.api.script(retcode=10021)
    rig.desk.close(rig.desk.holdings[0], ExitReason.END_OF_DAY)
    rig.clock.advance(minutes=-30)
    rig.wait(3)
    assert rig.api.positions_get() == ()


def test_a_position_that_cannot_be_closed_rings_the_phone_and_blocks_new_orders(one):
    one.open()
    for _ in range(50):
        one.api.script(retcode=10018)
    one.desk.close(one.desk.holdings[0], ExitReason.END_OF_DAY)
    one.wait(55)
    assert one.alarms() == []
    one.wait(10)
    assert len(one.alarms()) == 1
    assert "XAUUSD" in one.desk.doubts[0]
    one.wait(3 * 3600, every=5)
    assert 2 <= len(one.alarms()) <= 4  # a phone that rings all night gets switched off
    assert len(one.api.sent) < 60


@pytest.mark.parametrize("mode", Mode)
def test_the_alarm_about_a_position_that_stays_open_says_what_to_do(one, mode):
    """The market may end in ten minutes, which is no time to look for the right page of the guide."""
    one.desk = Executor(one.db, one.broker, one.book, one.clock, mode=mode, magic=MAGIC)
    one.open()
    for _ in range(50):
        one.api.script(retcode=10018)
    one.desk.close(one.desk.holdings[0], ExitReason.END_OF_DAY)
    one.wait(65)
    [alarm] = one.alarms()
    assert "nie jest jeszcze zamknieta" in alarm
    # a simulated position is not in the terminal
    assert ("zamknij ja teraz w terminalu albo w MetaTrader 5 na telefonie" in alarm) is (mode is Mode.DEMO)
    assert "telefon" not in " ".join(one.desk.doubts)


def test_a_closing_order_without_an_answer_is_looked_up_first(rig):
    rig.open()
    rig.api.script(retcode=10012, fills_after=3)
    rig.desk.close(rig.desk.holdings[0], ExitReason.TIME)
    rig.wait(8)
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "TIME")
    assert len(rig.api.sent) == 2


def test_what_was_left_of_a_position_is_closed_as_well(rig):
    rig.open(volume=0.03, risk=30.0)
    rig.api.script(retcode=10010, volume=0.01)
    rig.desk.close(rig.desk.holdings[0], ExitReason.TIME)
    rig.wait(10)
    assert rig.api.positions_get() == ()
    assert [o["volume"] for o in rig.api.sent] == [0.03, 0.03, 0.02]
    assert rig.intent["net"] == pytest.approx(rig.broker.account().balance - 1000)
    assert rig.intent["state"] == "CLOSED"


# -- a restart in the middle -----------------------------------------------------------------------------


def test_after_a_crash_before_sending_the_intent_is_dropped(one, monkeypatch):
    def crash(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(one.api, "order_check", crash)
    with pytest.raises(KeyboardInterrupt):
        one.open()
    assert one.intent["state"] == "PENDING"
    one.restart()
    assert one.intent["state"] == "ABANDONED"
    one.wait(1)
    assert one.desk.doubts == ()


def test_after_a_crash_while_sending_the_position_is_found(rig, monkeypatch):
    send = rig.api.order_send

    def crash(request):
        send(request)
        raise KeyboardInterrupt

    monkeypatch.setattr(rig.api, "order_send", crash)
    with pytest.raises(KeyboardInterrupt):
        rig.open()
    assert rig.intent["state"] == "SENT"
    rig.restart()
    rig.wait(1)
    assert rig.intent["state"] == "OPEN"
    assert rig.desk.holdings[0].position is not None


def test_the_hour_without_a_deal_begins_when_the_position_is_gone(one):
    """It could not be closed for more than an hour, and then the deal is shown a moment after its end."""
    one.open()
    one.api.terminal["trade_allowed"] = False
    one.desk.close(one.desk.holdings[0], ExitReason.END_OF_DAY)
    one.wait(65 * 60, every=5)
    deals = one.api.history_deals_get
    one.api.history_deals_get = lambda *a: tuple(d for d in deals(*a) if d.entry == 0)
    one.api.terminal["trade_allowed"] = True
    one.wait(61)
    assert one.api.positions_get() == ()
    assert (one.intent["state"], one.halted) == ("CLOSING", "")
    one.api.history_deals_get = deals
    one.wait(15)
    assert (one.intent["state"], one.halted) == ("CLOSED", "")
    assert one.intent["net"] == pytest.approx(-0.18)


def test_closing_goes_on_after_a_restart(rig):
    rig.open()
    rig.api.script(retcode=10031)
    rig.desk.close(rig.desk.holdings[0], ExitReason.SIGNAL)
    rig.restart()
    rig.wait(2 if rig.broker.hedging else 110)  # elsewhere the first order may still be on its way
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "SIGNAL")


@pytest.mark.parametrize("before", [1, 3])
def test_after_a_restart_an_order_that_may_be_on_its_way_is_not_doubled(rig, before):
    """On a netting account the second one would open an opposite position, which has no stop."""
    rig.open()
    for _ in range(before - 1):
        rig.api.script(retcode=10021)
    rig.api.script(retcode=10012, fills_after=40)
    rig.desk.close(rig.desk.holdings[0], ExitReason.KILL)
    while len(rig.api.sent) <= before:
        rig.wait(1)
    rig.new_process()
    rig.wait(120)
    assert (rig.intent["state"], rig.halted) == ("CLOSED", "")
    # with hedging the server knows the ticket, so there is nothing to wait for
    assert len(rig.api.sent) == 1 + before + rig.broker.hedging


def test_a_closing_that_broke_off_before_its_order_left_is_not_waited_for(rig):
    """Another process holds the database just when the desk wants to say what it does."""
    rig.open()
    failed = []

    def busy(_: str) -> None:
        if not failed:
            failed.append(True)
            raise sqlite3.OperationalError("database is locked")

    rig.restart(busy=busy)
    rig.desk.reconcile()
    with pytest.raises(sqlite3.OperationalError):
        rig.desk.close(rig.desk.holdings[0], ExitReason.SIGNAL)
    rig.desk.reconcile()
    rig.desk.close(rig.desk.holdings[0], ExitReason.SIGNAL)
    rig.wait(1)
    assert (rig.intent["state"], rig.intent["exit_reason"]) == ("CLOSED", "SIGNAL")


def test_the_books_of_the_other_mode_are_left_alone(one):
    one.open()
    dry = Executor(one.db, one.broker, one.book, one.clock, mode=Mode.DRY_RUN, magic=MAGIC + 1)
    dry.reconcile()
    assert dry.holdings == []
    assert one.intent["state"] == "OPEN"


# -- without books ---------------------------------------------------------------------------------------


def test_the_emergency_exit_needs_no_books(one):
    one.open()
    one.foreign(symbol="EURUSD")
    assert Exit(one.broker, MAGIC, one.clock).step() == {}
    [left] = one.api.positions_get()
    assert left.symbol == "EURUSD"


def test_the_books_know_later_that_the_emergency_exit_was_the_desks_own(one):
    one.open()
    one.clock.advance(seconds=5)
    assert Exit(one.broker, MAGIC, one.clock).step() == {}
    one.wait(1)
    assert (one.intent["state"], one.intent["exit_reason"]) == ("CLOSED", "KILL")
    [event] = one.db.events(kind="trade")
    assert "poza systemem" not in event.payload["message"]


@pytest.mark.parametrize(
    ("answer", "moments"),
    [({"retcode": 10018}, [0, 2, 7, 17, 47]), ({"retcode": 10012}, [0, 10, 20, 30, 60])],
    ids=["refused", "in doubt"],
)
def test_the_emergency_exit_waits_between_its_orders_like_any_other(one, answer, moments):
    one.open()
    for _ in range(5):
        one.api.script(**answer)
    way_out, begun, sent, seen = Exit(one.broker, MAGIC, one.clock), one.clock.now(), len(one.api.sent), []
    [ticket] = [p.ticket for p in one.api.positions_get()]
    while left := way_out.step():
        assert "XAUUSD" in left[ticket]
        if len(one.api.sent) > sent:
            sent = len(one.api.sent)
            seen.append((one.clock.now() - begun).total_seconds())
        one.clock.advance(seconds=1)
    assert seen == moments


def test_the_emergency_exit_knows_what_a_process_before_may_have_sent(rig):
    rig.open()
    begun = {rig.intent["position_ticket"]: rig.clock.now()}
    rig.clock.advance(seconds=5)
    way_out, sent = Exit(rig.broker, MAGIC, rig.clock, begun=begun), len(rig.api.sent)
    left = way_out.step()
    if rig.broker.hedging:  # the server knows the ticket, so nothing can be closed twice
        assert left == {}
        return
    assert "XAUUSD" in left[rig.intent["position_ticket"]]
    rig.clock.advance(seconds=54)
    assert way_out.step() == left
    assert len(rig.api.sent) == sent
    rig.clock.advance(seconds=1)
    assert way_out.step() == {}


def test_the_emergency_exit_of_somebody_who_leaves_tries_at_once(one):
    one.open()
    for _ in range(5):
        one.api.script(retcode=10018)
    way_out = Exit(one.broker, MAGIC, one.clock)
    for _ in range(60):
        way_out.step()
        one.clock.advance(seconds=1)
    assert one.api.positions_get() != ()
    way_out.hurry()
    assert way_out.step() == {}


def test_the_emergency_exit_does_not_believe_a_terminal_without_its_server(one):
    """One that has been started anew may show no positions before it has reached the broker."""
    one.open()
    one.api.disconnect()
    one.api.positions_get = lambda **_: ()
    with pytest.raises(BrokerError, match="nie ma polaczenia z serwerem"):
        Exit(one.broker, MAGIC, one.clock).step()


def test_the_emergency_exit_sends_nothing_while_the_terminal_has_no_server(one):
    """It still shows its old list, and a refusal would only cost the time until the next attempt."""
    one.open()
    one.api.disconnect()
    way_out, sent = Exit(one.broker, MAGIC, one.clock), len(one.api.sent)
    with pytest.raises(BrokerError, match="nie ma polaczenia z serwerem"):
        way_out.step()
    assert len(one.api.sent) == sent
    one.api.reconnect()
    assert way_out.step() == {}


def test_the_emergency_exit_hands_on_every_order_and_every_answer(one):
    one.open()
    one.api.script(retcode=10018)
    heard, sent = [], len(one.api.sent)

    def hear(request, answer) -> None:
        heard.append((len(one.api.sent) - sent, answer and answer.code))

    way_out = Exit(one.broker, MAGIC, one.clock, hear)
    way_out.step()
    one.clock.advance(seconds=2)
    way_out.step()
    assert heard == [(0, None), (1, 10018), (1, None), (2, 10009)]


def test_the_emergency_exit_does_not_forget_an_order_in_whose_middle_it_was_stopped(rig, monkeypatch):
    """The request to stop comes while the order is under way, and the list is a few seconds old."""
    rig.open()
    send = rig.api.order_send

    def stopped(order):
        send(order)
        raise KeyboardInterrupt

    rig.api.lag = 3.0
    rig.clock.advance(seconds=5)
    rig.api.positions_get()
    monkeypatch.setattr(rig.api, "order_send", stopped)
    way_out = Exit(rig.broker, MAGIC, rig.clock)
    with pytest.raises(KeyboardInterrupt):
        way_out.step()
    monkeypatch.setattr(rig.api, "order_send", send)
    way_out.hurry()
    sent = len(rig.api.sent)
    for _ in range(8):
        left = way_out.step()
        rig.clock.advance(seconds=1)
    assert (left, rig.api._open) == ({}, [])
    assert rig.broker.hedging or len(rig.api.sent) == sent  # with a ticket nothing is closed twice


def test_the_emergency_exit_tries_every_position(one):
    one.open()
    one.api.add("XAGUSD", 40.0, digits=3, contract=5000)
    wanted = {"price": 40.018, "expires": one.clock.now()}
    order = OrderRequest("b", "XAGUSD", Side.LONG, 0.01, 39.0, 0.0, 100, MAGIC, **wanted)
    assert one.broker.send(order).code == 10009
    one.api.script(retcode=10021)
    [left] = Exit(one.broker, MAGIC, one.clock).step().values()
    assert "XAUUSD" in left
    assert len(one.api.positions_get()) == 1


# -- everything at once ----------------------------------------------------------------------------------

_FAULTS = [
    {"retcode": 10012, "fills_after": 0},
    {"retcode": 10012, "fills_after": 40},
    {"retcode": 10012},
    {"retcode": 10008, "fills_after": 2},
    {"error": -10002, "fills_after": 0},
    {"error": -10001},
    {"error": -10004},
    {"retcode": 10010, "volume": 0.01},
    {"retcode": 10004},
    {"retcode": 10031},
    {"retcode": 10021},
]


@pytest.mark.parametrize("seed", range(30))
def test_whatever_happens_the_books_end_up_equal_to_the_account(tmp_path, seed):
    """Random orders, faults, price moves and restarts; afterwards every cent is accounted for."""
    dice = random.Random(seed)
    rig = Rig(tmp_path, hedging=seed % 2 == 0)
    signals = 0
    for _ in range(40):
        what = dice.random()
        if what < 0.35 and not rig.desk.holdings and not rig.desk.doubts:
            if dice.random() < 0.6:
                rig.api.script(**dice.choice(_FAULTS))
            side = dice.choice([Side.LONG, Side.SHORT])
            bid, ask = rig.api._quotes["XAUUSD"]
            price = ask if side is Side.LONG else bid
            signals += 1
            sent = len(rig.api.sent)
            rig.open(
                rig.signal(bar_close=rig.clock.now(), side=side),
                volume=0.02,
                risk=20.0,
                price=price,
                sl=round(price - 10 * side, 2),
                tp=round(price + 15 * side, 2),
            )
            assert len(rig.api.sent) <= sent + 1
        elif what < 0.6:
            for holding in rig.desk.holdings:
                if holding.state == "OPEN":
                    if dice.random() < 0.5:
                        rig.api.script(**dice.choice(_FAULTS))
                    rig.desk.close(holding, ExitReason.TIME)
        elif what < 0.75:
            rig.api.price("XAUUSD", round(rig.api._quotes["XAUUSD"][0] + dice.uniform(-12, 12), 2))
        elif what < 0.85:
            rig.restart()
        rig.clock.advance(seconds=dice.choice([1, 3, 15, 70, 70, 1200]))
        rig.desk.reconcile()
    rig.api._scripts.clear()
    rig.wait(4000, every=20)
    for holding in rig.desk.holdings:
        rig.desk.close(holding, ExitReason.TIME)
    rig.wait(60)

    assert signals > 1
    assert rig.api.positions_get() == ()
    assert rig.desk.holdings == []
    assert rig.desk.doubts == ()
    states = {r["state"] for r in rig.db.query("SELECT state FROM intents")}
    assert states <= {"CLOSED", "REJECTED", "ABANDONED"}
    booked = sum(r["net"] for r in rig.db.query("SELECT net FROM intents WHERE state = 'CLOSED'"))
    assert booked == pytest.approx(rig.broker.account().balance - 1000, abs=1e-6)
    rig.db.close()
