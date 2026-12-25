"""The loop itself: from a strategy's wish to a closed trade, and everything that may go wrong between."""

import itertools
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from desk import board, calendar_feed, history, performance, registry, riskbook, switches, trader
from desk.broker import paper
from desk.broker.base import BrokerError
from desk.broker.mt5 import Mt5Broker
from desk.comparison import compare
from desk.config import BrokerSettings, Secrets, Settings
from desk.context import Context
from desk.data.barstore import BROKER, BarStore
from desk.data.schema import BAR_SCHEMA
from desk.domain import ExitReason, Mode, Outcome
from desk.execution import Executor
from desk.lab.simulate import FillModel, Minutes, simulate
from desk.markets import MARKETS
from desk.performance import opening
from desk.quant.bars import from_micros, resample
from desk.releases import FLAT_BEFORE, Release, avoid, official, windows
from desk.risk import RiskLimits
from desk.riskbook import RiskBook
from desk.store.db import Database, iso, parse
from desk.trader import Trader
from tests import wishes
from tests.broker.fake_mt5 import FakeMt5, ManualClock
from tests.factories import equity, intent
from tests.quant.market import random_market
from tests.wishes import Coin, Wish, published, trial

#: Wednesday 11 November 2026, 10:00 New York. No release this day.
T = datetime(2026, 11, 11, 15, tzinfo=UTC)
LOGIN, SERVER = 5_012_345, "Broker-Demo"
#: Every quarter of an hour from ten to three in New York.
OFTEN = " ".join(f"{hour}:{minute:02d}" for hour in range(10, 15) for minute in (0, 15, 30, 45))


def at(hour: str, day: int = 11) -> datetime:
    """A moment of November 2026 by the clocks of New York."""
    hours, minutes = hour.split(":")
    return datetime(2026, 11, day, int(hours), int(minutes), tzinfo=UTC) + timedelta(hours=5)


def still(bid: float = 3600.0, spread: float = 0.18, *, ends: int = 24) -> pl.DataFrame:
    """Two months of a market that does not move, with the week of gold. `ends` closes its days earlier."""
    times = pl.datetime_range(T - timedelta(days=60), T + timedelta(days=1), "1m", eager=True, time_unit="us")
    here = pl.col("t").dt.convert_time_zone("America/New_York").dt.replace_time_zone(None)
    prices = dict.fromkeys(("bo", "bh", "bl", "bc"), bid) | dict.fromkeys(
        ("ao", "ah", "al", "ac"), bid + spread
    )
    return (
        pl.DataFrame({"t": times})
        .filter(here.dt.offset_by("7h").dt.weekday() <= 5, here.dt.hour() != 17)
        .filter(~here.dt.hour().is_between(ends, 16))
        .with_columns(sp=pl.lit(spread), **{k: pl.lit(v) for k, v in prices.items()})
        .with_columns(n=pl.lit(1, dtype=pl.UInt32))
        .select(list(BAR_SCHEMA))
    )


class Rig:
    """A demo account with 1000 dollars at a broker with one-ounce gold, ten minutes before the signal."""

    def __init__(self, folder, monkeypatch, *, broker=Mt5Broker, **settings) -> None:
        self.home, self.broker, self._monkeypatch = folder, broker, monkeypatch
        self.clock = ManualClock(T - timedelta(minutes=10))
        self.api = FakeMt5(self.clock)
        self.api.add("XAUUSD", 3600.0, contract=1.0)
        self.db = Database(folder / "var" / "desk.db")
        chosen = {"home": folder, "broker": BrokerSettings(login=LOGIN, server=SERVER)} | settings
        self.ctx = Context(
            Settings(**chosen), Secrets(), self.db, BarStore(folder / "bars"), self.clock, folder / "var"
        )
        self.trader: Trader | None = None

    def study(self, *trials, verdict="APPROVED", **more) -> None:
        self._monkeypatch.setattr(registry, "trials", lambda: trials)
        published(dict.fromkeys(trials, verdict), self.home, **more)

    def demo(self) -> None:
        chosen = self.ctx.settings.broker
        account = switches.mark(chosen.login, chosen.server)
        now = self.clock.now()
        switches.set_mode(self.db, Mode.DEMO, actor="test", now=now, reason="test", account=account)

    def market(self) -> Mt5Broker:
        return self.broker(self.ctx.settings.broker, self.clock, self.api)

    def start(self) -> None:
        """A new process on the same database. It looks around until its histories are read."""
        self.trader = Trader(self.ctx, self.market())
        self.wait(5)

    def wait(self, seconds: float, every: float = 1.0) -> None:
        end = self.clock.now() + timedelta(seconds=seconds)
        while self.clock.now() < end:
            self.trader.step()
            self.clock.sleep(min(every, max((end - self.clock.now()).total_seconds(), 0.001)))

    def until(self, moment: datetime, every: float = 60.0) -> None:
        """Up to a moment, looking rarely on the way and at the moment itself."""
        assert moment >= self.clock.now()
        self.wait((moment - self.clock.now()).total_seconds(), every)
        self.trader.step()

    # what became of it

    def trades(self) -> list[sqlite3.Row]:
        return self.db.query("SELECT * FROM intents ORDER BY created, id")

    @property
    def trade(self) -> sqlite3.Row:
        [row] = self.trades()
        return row

    def held(self) -> list[str]:
        """What the broker has."""
        return [p.symbol for p in self.api._open]

    def decisions(self) -> list[dict]:
        return [e.payload for e in reversed(self.db.events(kind="gate"))]

    def said(self, severity="critical", kind=None) -> list[str]:
        """Messages of the journal of at least this weight, oldest first."""
        found = reversed(self.db.events(kind=kind, min_severity=severity))
        return [str(e.payload.get("message", e.payload)) for e in found]

    def alarms(self) -> list[str]:
        return self.said("critical")

    def view[V: board._View](self, kind: type[V]) -> V:
        posted = board.read(self.db, kind)
        assert posted is not None
        assert timedelta(0) <= self.clock.now() - posted.time <= timedelta(seconds=10)
        return posted.value

    @property
    def beat(self) -> board.Beat:
        return board.beats(self.db)["trader"]


@pytest.fixture
def make(tmp_path, monkeypatch):
    made: list[Rig] = []

    def rig(**more) -> Rig:
        made.append(Rig(tmp_path, monkeypatch, **more))
        return made[-1]

    yield rig
    for one in made:
        one.db.close()


@pytest.fixture
def rig(make) -> Rig:
    """On the demo account, with one approved strategy that buys gold once, after the bar of ten o'clock."""
    made: Rig = make()
    made.study(trial(Wish(at="10:00")))
    made.demo()
    made.start()
    return made


def reasons(decision: dict) -> list[str]:
    return [c["name"] for c in decision["checks"] if not c["ok"]]


def lose(rig: Rig, hours: list[str]) -> None:
    """The signals of these hours, and after each of them a price that falls through the stop."""
    for hour in hours:
        rig.until(at(hour), every=120)
        rig.wait(4)
        for position in list(rig.api._open):
            rig.api.price("XAUUSD", position.sl - 0.05)
            rig.wait(3)
            rig.api.price("XAUUSD", 3600.0)
            rig.wait(2)


def owes(rig: Rig, balance: float, peak: float) -> None:
    """The account after losses of the days before."""
    rig.api.account["balance"] = balance
    rig.wait(3)
    with rig.db.write() as con:
        con.execute("UPDATE risk_state SET high_water = ?", (peak,))
        con.execute("UPDATE risk_days SET start = ?, over = ''", (balance,))
    rig.wait(3)


# -- from a signal to a trade ----------------------------------------------------------------------


def test_a_signal_becomes_one_order_and_the_journal_explains_it(rig):
    rig.until(T)
    assert rig.api.sent == []  # the terminal gets a second to finish the bar
    rig.wait(60)
    [sent] = rig.api.sent
    assert (sent["symbol"], sent["type"], sent["volume"]) == ("XAUUSD", 0, 0.5)  # 2.50 dollars, stop 5
    assert (sent["sl"], sent["tp"]) == (3595.18, 0.0)
    [decision] = rig.decisions()
    assert (decision["ok"], decision["mode"]) == (True, "DEMO")
    assert decision["strategy"].startswith("wish-")
    assert (decision["market"], decision["symbol"], decision["side"]) == ("XAUUSD", "XAUUSD", 1)
    assert (decision["volume"], decision["risk"]) == (0.5, pytest.approx(2.5))
    assert parse(decision["signal_time"]) == T
    assert {"demo_account", "spread", "daily_loss", "money"} <= {c["name"] for c in decision["checks"]}
    [event] = rig.db.events(kind="gate")
    assert event.ref == decision["intent"] == rig.trade["id"] == sent["comment"]
    [order, *_] = rig.db.events(kind="order")
    assert order.id > event.id  # the decision is written down before the order leaves
    assert rig.trade["state"] == "OPEN"


def test_in_a_dry_run_nothing_leaves_the_desk(make):
    rig = make()  # nobody has switched anything on
    rig.api.history("XAUUSD", still())
    rig.study(trial(Wish(at="10:00")), verdict="EXPERIMENT")
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.api.sent == []
    assert (rig.trade["mode"], rig.trade["state"], rig.trade["volume"]) == ("DRY_RUN", "OPEN", 0.5)
    assert rig.decisions()[0]["mode"] == "DRY_RUN"
    account = rig.view(board.AccountView)
    assert (account.source, account.is_demo, account.login) == ("paper", False, "")
    assert (account.balance, account.currency) == (1000.0, "USD")


def dry(make, account: dict, **settings) -> Rig:
    """A desk in DRY_RUN beside a demo account with this money, seconds before the signal."""
    rig: Rig = make(**settings)
    rig.api.account |= account
    rig.api.history("XAUUSD", still())
    rig.study(trial(Wish(at="10:00")))
    rig.start()
    return rig


def test_the_simulation_has_the_money_of_the_demo_account(make):
    """A cent account counts in cents: a thousand of them would be ten dollars, too few for any trade."""
    rig = dry(make, {"balance": 100_000.0, "currency": "USC"})
    rig.until(T + timedelta(seconds=30), every=1)
    account = rig.view(board.AccountView)
    assert (account.balance, account.currency) == (100_000.0, "USC")
    assert (rig.trade["mode"], rig.trade["volume"]) == ("DRY_RUN", 50.0)
    [start] = [e for e in rig.db.events(kind="control") if e.ref.startswith("paper:")]
    assert "100000.00 USC" in start.payload["reason"]
    assert str(LOGIN) not in start.ref


def test_the_simulation_goes_its_own_way_from_there(make):
    rig = dry(make, {"balance": 5000.0})
    rig.api.account["balance"] = 4000.0  # something else trades on the demo account
    rig.start()
    assert rig.view(board.AccountView).balance == 5000.0
    assert rig.alarms() == []


def other_account(rig: Rig, login: int) -> None:
    """The owner has written another one into the settings, and the terminal is logged in there."""
    chosen = rig.ctx.settings.broker.model_copy(update={"login": login})
    rig.ctx = replace(rig.ctx, settings=rig.ctx.settings.model_copy(update={"broker": chosen}))
    rig.api.account["login"] = login


@pytest.mark.parametrize("login", [7_654_321, LOGIN + 100])  # the second one is shown just like the first
def test_on_another_account_the_orders_have_to_be_allowed_again(make, login):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    other_account(rig, login)
    rig.start()
    rig.until(T + timedelta(minutes=5))
    assert rig.api.sent == []
    assert switches.mode(rig.db) is Mode.DRY_RUN
    assert rig.trade["mode"] == "DRY_RUN"
    [alarm] = rig.alarms()
    assert "inny rachunek" in alarm
    assert "desk mode demo" in alarm
    assert str(login) not in str([e.payload for e in rig.db.events()])
    rig.demo()
    rig.until(T + timedelta(minutes=10))
    assert switches.mode(rig.db) is Mode.DEMO
    assert len(rig.alarms()) == 1


def test_the_board_tells_from_the_first_look_on_with_which_account_the_desk_works(make):
    """`desk mode demo` asks for it, also while the terminal does not let anybody in."""
    rig = make()
    rig.api.start_error = -10005
    rig.start()
    assert rig.view(board.SettingsView).account == switches.mark(LOGIN, SERVER)


def test_a_desk_that_still_runs_with_the_old_settings_does_not_take_orders_for_another_account(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.start()
    new = switches.mark(7_654_321, SERVER)
    switches.set_mode(rig.db, Mode.DEMO, actor="cli", now=rig.clock.now(), reason="test", account=new)
    rig.until(T + timedelta(minutes=5))
    assert rig.api.sent == []
    assert rig.trade["mode"] == "DRY_RUN"


@pytest.mark.parametrize("login", [7_000_001, LOGIN + 100])
def test_beside_another_demo_account_the_simulation_begins_anew(make, login):
    rig = dry(make, {"balance": 5000.0})
    other_account(rig, login)
    rig.api.account["balance"] = 2000.0
    rig.start()
    assert rig.view(board.AccountView).balance == 2000.0
    assert rig.alarms() == []


def test_the_risky_mode_trades_gold_of_an_ordinary_broker_until_a_third_of_the_account_is_lost(make):
    """With 100 ounces per lot the usual mode finds no position small enough for 1000 dollars."""
    rig = make(risk=RiskLimits(risky=True))
    rig.api.add("XAUUSD", 3600.0, contract=100.0)
    rig.study(trial(Wish(at="10:00 10:30 11:00 11:30 12:00", stop=22.0)))
    rig.demo()
    rig.start()
    told = [text for text in rig.said("info") if "strategie: " in text]
    assert "tryb DEMO, RYZYKOWNY (10% na transakcje, 30% dziennie), strategie: " in told[-1]
    lose(rig, ["10:00", "10:30", "11:00", "11:30", "12:00"])
    trades = rig.trades()
    assert [t["volume"] for t in trades] == [0.04, 0.04, 0.03]  # 10% of what is left, over a stop of 22
    balance = rig.view(board.AccountView).balance
    assert 700 < balance < 760  # one more loss would be more than 300 dollars
    assert {tuple(reasons(d)) for d in rig.decisions()[3:]} == {("daily_loss",)}
    risk = rig.view(board.RiskView)
    assert (risk.risky, risk.over, risk.halted) == (True, "", "")


def test_the_simulation_begins_with_the_part_that_the_desk_will_have(make):
    rig = dry(make, {"balance": 50_000.0, "currency": "PLN"}, risk=RiskLimits(capital=10_000))
    assert rig.view(board.AccountView).balance == 10_000.0
    less = {"risk": RiskLimits(capital=1000)}
    rig.ctx = replace(rig.ctx, settings=rig.ctx.settings.model_copy(update=less))
    rig.start()
    account = rig.view(board.AccountView)
    assert (account.server, account.balance, account.beyond) == ("symulacja 1000.00 PLN", 1000.0, 0.0)
    assert rig.alarms() == []  # another account to begin with is no loss
    assert rig.view(board.RiskView).halted == ""


def test_the_simulation_never_has_more_than_the_demo_account(make):
    rig = dry(make, {"balance": 400.0}, risk=RiskLimits(capital=1000))
    assert rig.view(board.AccountView).balance == 400.0


def test_on_a_rich_demo_account_the_desk_plays_with_its_part_only(make):
    """Some brokers begin every demo account with fifty thousand, and that says nothing about a thousand."""
    rig = make(risk=RiskLimits(capital=1000))
    rig.api.account["balance"] = 50_000.0
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    [sent] = rig.api.sent
    assert sent["volume"] == 0.5  # 2.50 dollars, as on an account with 1000
    account, risk = rig.view(board.AccountView), rig.view(board.RiskView)
    assert (account.balance, account.beyond) == (1000.0, 49_000.0)
    real = rig.api.account_info()
    assert account.equity == pytest.approx(real.equity - 49_000)
    assert account.margin_free == pytest.approx(real.margin_free - 49_000)
    assert (risk.per_trade, risk.day_limit, risk.peak) == (pytest.approx(2.5, abs=0.01), 10.0, 1000.0)
    [margin] = [c for c in rig.decisions()[0]["checks"] if c["name"] == "margin"]
    assert margin["detail"].endswith("dozwolony 500.00")


def test_an_empty_demo_account_is_told_and_not_remembered(make):
    rig = dry(make, {"balance": 0.0})
    assert "saldo 0" in rig.beat.detail
    rig.api.account["balance"] = 1000.0
    rig.wait(120)
    assert rig.view(board.AccountView).balance == 1000.0


def test_a_refusal_is_written_down_once_with_its_reasons(rig):
    rig.study(trial(Wish(at="10:00")), verdict="EXPERIMENT")
    registry.sync(rig.db, trader.load(rig.home / "research" / "results.json"), now=rig.clock.now())
    rig.until(T + timedelta(minutes=2), every=1)
    assert rig.api.sent == []
    [decision] = rig.decisions()
    assert not decision["ok"]
    assert reasons(decision) == ["strategy"]
    assert rig.trades() == []


def test_a_strategy_that_holds_the_market_asks_for_nothing_more(make):
    rig = make()
    rig.study(trial(Wish()))  # wants gold after every bar
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=46))
    assert len(rig.api.sent) == 1
    before, taken = rig.decisions()
    assert (reasons(before), taken["ok"]) == (["signal"], True)  # the first is the bar before the start


def test_a_trade_that_ends_within_the_minute_of_a_new_signal_makes_room_for_it(make):
    """The lab knows only the minute in which a stop was hit and allows a new trade from its beginning."""
    rig = make()
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=15, seconds=20), every=5)
    assert len(rig.trades()) == 1
    rig.api.price("XAUUSD", 3595.0)
    rig.wait(3)
    first, second = rig.trades()
    assert (first["state"], first["exit_reason"]) == ("CLOSED", "STOP")
    assert second["state"] == "OPEN"
    assert parse(second["signal_time"]) == T + timedelta(minutes=15)


def test_a_wide_spread_is_waited_out(rig):
    rig.until(T)
    rig.api.price("XAUUSD", 3600.0, 3602.0)
    rig.wait(20)
    assert rig.api.sent == []
    assert rig.decisions() == []
    rig.api.price("XAUUSD", 3601.0, 3601.18)
    rig.wait(5)
    [decision] = rig.decisions()
    assert decision["ok"]
    assert rig.trade["fill_price"] == 3601.18


def test_a_spread_that_stays_wide_costs_the_signal(rig):
    rig.until(T)
    rig.api.price("XAUUSD", 3600.0, 3602.0)
    rig.wait(120)
    assert rig.api.sent == []
    [decision] = rig.decisions()
    assert set(reasons(decision)) == {"signal", "spread"}


def test_a_signal_whose_market_lost_its_quotes_is_refused_in_the_end(rig):
    rig.until(T)
    rig.api.price("XAUUSD", 3600.0, 3602.0)
    rig.wait(10)
    rig.api.price("XAUUSD", 0.0, 0.0)
    rig.wait(120)
    assert rig.api.sent == []
    [decision] = rig.decisions()
    assert reasons(decision) == ["quote"]


def test_a_signal_that_is_heard_too_late_is_refused_in_writing(rig):
    """The study counts on this trade, so somebody has to be able to see why it was not made."""
    rig.until(T - timedelta(seconds=10))
    rig.api.disconnect()
    rig.wait(75)
    rig.api.reconnect()
    rig.wait(120)
    assert rig.trades() == []
    [decision] = rig.decisions()
    assert "signal" in reasons(decision)


def test_a_clock_that_is_set_back_a_little_does_not_cost_the_signal(rig):
    """The wish waits for a narrower spread, and meanwhile its bar has not even ended yet."""
    rig.until(T - timedelta(seconds=1))
    rig.api.price("XAUUSD", 3600.0, 3601.5)
    rig.wait(2.5, every=0.5)
    assert rig.decisions() == []
    rig.clock.time -= timedelta(seconds=2)
    rig.api.price("XAUUSD", 3600.0, 3600.18)
    rig.wait(5)
    assert rig.held() == ["XAUUSD"]


def test_after_a_restart_a_used_signal_is_not_used_again(rig):
    rig.until(T + timedelta(seconds=3), every=1)
    rig.api._open.clear()  # whatever became of the trade
    rig.start()
    rig.wait(30)
    assert len(rig.api.sent) == 1
    assert len(rig.decisions()) == 1


@pytest.mark.parametrize("by", ["the broker", "the gate"])
def test_after_a_restart_a_refused_signal_is_not_tried_again(rig, by):
    if by == "the broker":
        rig.api.script(retcode=10004)
    else:
        switches.kill(rig.db, rig.ctx.state_dir, actor="panel", now=rig.clock.now(), reason="stop")
    rig.until(T + timedelta(seconds=3), every=1)
    assert len(rig.decisions()) == 1
    switches.release(rig.db, rig.ctx.state_dir, actor="cli", now=rig.clock.now(), reason="dalej")
    rig.start()
    rig.wait(90)
    assert rig.held() == []
    assert len(rig.api.sent) == (by == "the broker")
    assert len(rig.decisions()) == 1


@pytest.mark.parametrize("nth", range(12))
def test_one_failed_write_neither_costs_the_trade_nor_doubles_it(rig, monkeypatch, nth):
    """Another process holds the database, at any moment between the signal and the finished books."""
    rig.until(T - timedelta(seconds=1))
    write, counted = Database.write, []

    @contextmanager
    def failing(db):
        counted.append(rig.clock.now())
        if len(counted) == nth + 1:
            raise sqlite3.OperationalError("database is locked")
        with write(db) as con:
            yield con

    monkeypatch.setattr(Database, "write", failing)
    rig.until(T + timedelta(minutes=3), every=1)
    assert rig.held() == ["XAUUSD"]
    assert len(rig.api.sent) == 1
    assert rig.trade["state"] == "OPEN"
    assert rig.alarms() == []


@pytest.mark.parametrize("question", ["order_calc_profit", "order_calc_margin", "order_check"])
def test_one_question_without_an_answer_does_not_cost_the_trade(rig, monkeypatch, question):
    """None of these moves any money, so they can simply be asked again."""
    rig.until(T - timedelta(seconds=1))
    answer, silent = getattr(rig.api, question), []

    def once(*args):
        if silent:
            return answer(*args)
        silent.append(question)
        rig.api._fail(-10005)
        return None

    monkeypatch.setattr(rig.api, question, once)
    rig.until(T + timedelta(minutes=1), every=1)
    assert silent
    assert rig.held() == ["XAUUSD"]
    assert len(rig.api.sent) == 1
    assert rig.alarms() == []


def test_while_the_broker_thinks_everybody_can_see_what_the_desk_waits_for(rig, monkeypatch):
    """The answer can take minutes, and the supervisor takes a silent process for a dead one."""
    seen = []

    def watched(ask):
        def asked(request):
            seen.append(rig.beat)
            return ask(request)

        return asked

    for name in ("order_check", "order_send"):
        monkeypatch.setattr(rig.api, name, watched(getattr(rig.api, name)))
    rig.until(T + timedelta(seconds=30), every=1)
    assert len(seen) >= 2
    assert {(b.status, b.detail) for b in seen} == {("busy", "zlecenie XAUUSD")}


def test_a_note_that_fails_until_the_signal_is_old_ends_it(rig, monkeypatch):
    note = Executor._set

    def locked(self, name, **values):
        if values.get("state") == "SENT" and rig.clock.now() < T + timedelta(minutes=2):
            raise sqlite3.OperationalError("database is locked")
        note(self, name, **values)

    monkeypatch.setattr(Executor, "_set", locked)
    rig.until(T + timedelta(minutes=3), every=1)
    assert rig.api.sent == []
    assert reasons(rig.decisions()[-1]) == ["signal"]  # so the journal explains why it came to nothing
    assert rig.beat.status == "ok"


def test_a_strategy_that_left_the_study_while_its_signal_waited_does_not_trade(rig):
    rig.until(T)
    rig.api.price("XAUUSD", 3600.0, 3605.0)
    rig.wait(5)
    report = trader.load(rig.home / "research" / "results.json")
    gone = report.trials[0].model_copy(update={"verdict": "REJECTED"})
    registry.sync(rig.db, report.model_copy(update={"trials": [gone]}), now=rig.clock.now())
    rig.api.price("XAUUSD", 3600.0, 3600.18)
    rig.wait(5)
    assert rig.trades() == []
    [decision] = rig.decisions()
    assert reasons(decision) == ["strategy"]


# -- several strategies ----------------------------------------------------------------------------


def test_gold_comes_first_and_the_same_bet_is_made_once(make):
    rig = make()
    rig.api.add("XAGUSD", 48.0, digits=3, contract=10.0, spread=20)
    silver = trial(Wish(at="10:00", stop=0.5), name="a", market="XAGUSD")
    rig.study(silver, trial(Wish(at="10:00"), name="z"))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]
    first, second = rig.decisions()
    assert (first["market"], first["ok"]) == ("XAUUSD", True)
    assert (second["market"], second["ok"]) == ("XAGUSD", False)
    assert reasons(second) == ["same_bet"]


def test_a_proven_strategy_comes_before_an_experiment(make):
    rig = make()
    trials = trial(Wish(at="10:00"), name="a"), trial(Wish(at="10:00"), name="z")
    rig.study(*trials)
    published({trials[0]: "EXPERIMENT", trials[1]: "APPROVED"}, rig.home)
    rig.demo()
    switches.set_experiments(rig.db, True, actor="test", now=rig.clock.now())
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.trade["strategy_id"] == trials[1].id


def test_the_open_risk_of_one_order_counts_for_the_next(make):
    """Three wishes in three independent markets, each a quarter of a percent; half a percent may be open."""
    rig = make()
    rig.api.add("US500", 7000.0, contract=0.1, spread=50)
    names = ("gold", "XAUUSD"), ("euro", "EURUSD"), ("index", "SPXUSD")
    stops = {"XAUUSD": 5.0, "EURUSD": 0.002, "SPXUSD": 20.0}
    rig.study(*(trial(Wish(at="10:00", stop=stops[m]), name=n, market=m) for n, m in names))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert len(rig.held()) == 2
    assert reasons(rig.decisions()[-1]) == ["open_risk"]


def test_a_mistake_in_one_strategy_suspends_it_and_not_the_others(make):
    rig = make()
    broken = trial(Wish(side=9), name="a")
    rig.study(broken, trial(Wish(at="10:00"), name="z"))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=31))
    assert rig.held() == ["XAUUSD"]
    assert {e.id: e.status for e in registry.entries(rig.db)}[broken.id] == "SUSPENDED"
    [alarm] = rig.alarms()
    assert broken.id in alarm
    assert "ZeroDivisionError" in alarm


def test_trouble_with_one_market_does_not_stop_the_others(make):
    class Deaf(Mt5Broker):
        def minutes(self, symbol, start, end):
            if symbol == "EURUSD":
                raise BrokerError("swiece EURUSD: terminal wciaz pobiera historie")
            return super().minutes(symbol, start, end)

    rig = make(broker=Deaf)
    rig.study(trial(Wish(at="10:00"), market="EURUSD", name="a"), trial(Wish(at="10:00"), name="z"))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]
    states = {row.market: row.state for row in rig.view(board.SymbolsView).rows}
    assert "historie" in states["EURUSD"]
    assert states["XAUUSD"] == ""


@pytest.fixture
def relay(make) -> Rig:
    """One strategy leaves the DAX after the very bar after which another one wants gold."""
    rig = make()
    rig.api.account["balance"] = 10_000.0
    rig.api.add("GER40", 24000.0, digits=1, contract=1.0, profit="EUR", spread=15)
    rig.api.history("GER40", still(24000.0, 1.5))
    first = trial(Wish(at="10:00", leave="10:15", hold="15:00", stop=60.0), name="dax", market="GRXEUR")
    rig.study(first, trial(Wish(at="10:15", hold="15:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=14), every=1)
    assert rig.held() == ["GER40"]
    return rig


@pytest.mark.parametrize("lag", [0.0, 0.2, 1.5])
def test_the_end_of_one_trade_does_not_cost_another_strategy_its_entry(relay, lag):
    """The terminal shows only a moment later that a position is gone. Until then the books do not agree."""
    relay.api.lag = lag
    relay.until(T + timedelta(minutes=16), every=1)
    assert relay.held() == ["XAUUSD"]
    assert relay.alarms() == []


def indices(rig: Rig) -> None:
    rig.api.account["balance"] = 10_000.0
    rig.api.add("GER40", 24000.0, digits=1, contract=1.0, profit="EUR", spread=15)
    rig.api.history("GER40", still(24000.0, 1.5))
    rig.api.add("US500", 7000.0, contract=1.0, spread=50)
    rig.api.history("US500", still(7000.0, 0.5))


DAX = trial(Wish(at="10:00", leave="10:15", hold="15:00", stop=60.0), name="dax", market="GRXEUR")
SPX = trial(Wish(at="10:15", hold="15:00", stop=20.0), name="spx", market="SPXUSD")


@pytest.mark.parametrize(
    ("trials", "left"),
    [
        (
            [
                trial(Wish(at="10:00", leave="10:15", hold="15:00"), name="a"),
                trial(Wish(at="10:15", hold="15:00"), name="b"),
            ],
            ["XAUUSD"],
        ),
        ([DAX, SPX], ["US500"]),
        (
            [
                DAX,
                trial(Wish(at="10:00", hold="15:00", stop=0.002), name="euro", market="EURUSD"),
                trial(Wish(at="10:15", hold="15:00"), name="gold"),
            ],
            ["EURUSD", "XAUUSD"],
        ),
    ],
    ids=["the same symbol", "the same bet", "the open risk"],
)
def test_no_rule_counts_a_position_that_is_just_being_closed(make, trials, left):
    rig = make()
    indices(rig)
    rig.study(*trials)
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=14, seconds=50))
    assert len(rig.held()) == len(trials) - 1
    rig.api.lag = 1.5
    rig.until(T + timedelta(minutes=17), every=1)
    assert sorted(rig.held()) == left


def test_a_signal_does_not_wait_for_ever_for_a_position_that_cannot_be_closed(relay):
    """The one who wants to know why nothing was bought finds it in the journal."""
    relay.until(T + timedelta(minutes=14, seconds=50))
    relay.api.broken["order_send"] = -10005
    relay.until(T + timedelta(minutes=15, seconds=50), every=1)
    assert (relay.held(), len(relay.decisions())) == (["GER40"], 1)
    relay.wait(20)
    assert "signal" in reasons(relay.decisions()[-1])


def test_a_market_that_is_heard_a_moment_later_may_still_make_room(make):
    """After the end of a bar no quote comes for a while, so its strategy can only be asked later."""
    rig = make()
    indices(rig)
    rig.study(DAX, SPX)
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=14, seconds=58), every=1)
    rig.api.freeze("GER40")
    rig.wait(5)
    assert rig.held() == ["GER40"]
    assert len(rig.decisions()) == 1
    rig.api.thaw()
    rig.wait(5)
    assert rig.held() == ["US500"]


def test_a_locked_database_does_not_make_the_desk_forget_what_the_strategies_have_said(relay, monkeypatch):
    """They say it once for each bar, the wish to leave as well as the wish to enter."""
    note, struck = Executor._set, []

    def locked(self, name, **values):
        if values.get("state") == "CLOSING" and not struck:
            struck.append(name)
            raise sqlite3.OperationalError("database is locked")
        note(self, name, **values)

    monkeypatch.setattr(Executor, "_set", locked)
    relay.until(T + timedelta(minutes=16), every=1)
    assert struck
    assert relay.held() == ["XAUUSD"]


# -- the ordinary ends of a trade ------------------------------------------------------------------


def test_a_position_is_closed_when_the_strategy_said_so_beforehand(rig):
    rig.until(at("15:59"), every=600)
    assert rig.held() == ["XAUUSD"]
    rig.until(at("16:00"))
    assert rig.held() == []
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "TIME")
    assert parse(rig.trade["close_time"]) - at("16:00") < timedelta(seconds=2)


def test_nothing_is_held_beyond_the_end_of_the_day(make):
    rig = make()
    rig.study(trial(Wish(at="10:00", hold="16:55")))
    rig.demo()
    rig.start()
    rig.until(at("16:44"), every=600)
    assert rig.held() == ["XAUUSD"]
    rig.until(at("16:45"))
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "END_OF_DAY"


def test_a_market_that_closes_early_is_left_before_it_closes(make):
    """This broker's euro stops at 15:00 every day, which only its bars can tell."""
    rig = make()
    rig.api.history("EURUSD", still(1.15, 0.0001, ends=15))
    rig.study(trial(Wish(at="10:00", stop=0.002), market="EURUSD"))
    rig.demo()
    rig.start()
    rig.until(at("14:54"), every=600)
    assert rig.held() == ["EURUSD"]
    rig.until(at("14:55"))
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "END_OF_DAY"


def test_after_a_restart_without_history_the_market_is_still_left_in_time(make, monkeypatch):
    """How long this market is open was learned from its history, and the history cannot be read again."""
    rig = make()
    rig.api.history("EURUSD", still(1.15, 0.0001, ends=15))
    rig.study(trial(Wish(at="10:00", stop=0.002), market="EURUSD"))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    read = rig.api.copy_rates_range

    def ask(symbol, *args):
        return rig.api._fail(-1) if symbol == "EURUSD" else read(symbol, *args)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    assert "EURUSD" in rig.beat.detail
    rig.until(at("14:54"), every=600)
    assert rig.held() == ["EURUSD"]
    rig.until(at("14:55"))
    assert rig.held() == []


@pytest.mark.parametrize("code", [-1, -10005])
def test_one_silent_answer_after_a_restart_does_not_make_a_market_deaf(relay, monkeypatch, code):
    """The strategy wants to leave in half a minute, and only its history can say so."""
    read, silent = relay.api.copy_rates_range, []

    def ask(symbol, *args):
        if symbol == "GER40" and not silent:
            silent.append(symbol)
            return relay.api._fail(code)
        return read(symbol, *args)

    monkeypatch.setattr(relay.api, "copy_rates_range", ask)
    relay.until(T + timedelta(minutes=14, seconds=30), every=1)
    relay.start()
    relay.until(T + timedelta(minutes=15, seconds=10), every=1)
    assert silent
    assert relay.held() == ["XAUUSD"]


def test_a_history_that_never_comes_is_asked_for_less_and_less_often(make, monkeypatch):
    """Such a question can take a minute, and until then nobody looks after the other markets."""
    rig = make()
    rig.study(trial(Wish(at="10:00", stop=0.002), market="EURUSD", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    read, asked = rig.api.copy_rates_range, []

    def ask(symbol, *args):
        if symbol != "EURUSD":
            return read(symbol, *args)
        asked.append(rig.clock.now())
        return rig.api._fail(-1)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.wait(2 * 3600, every=5)
    assert 3 <= len([t for t in asked if t - asked[0] <= timedelta(minutes=2)]) <= 4
    assert len(asked) <= 16
    assert "EURUSD" in rig.beat.detail


def test_after_a_long_question_for_a_history_the_others_have_their_turn(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00", stop=0.002), market="EURUSD", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    read, asked = rig.api.copy_rates_range, []

    def ask(symbol, *args):
        if symbol != "EURUSD":
            return read(symbol, *args)
        begun = rig.clock.now()
        rig.clock.advance(minutes=1)
        asked.append((begun, rig.clock.now()))
        return rig.api._fail(-1)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.wait(600)
    assert len(asked) > 2
    assert min(b[0] - a[1] for a, b in itertools.pairwise(asked)) >= timedelta(seconds=5)


def test_a_history_that_comes_in_pieces_is_soon_whole_although_every_second_question_fails(make, monkeypatch):
    rig = make()
    rig.clock.time = T - timedelta(minutes=5)
    rig.study(trial(Wish(at="10:00", memory=119)))
    rig.demo()
    read, asked = rig.api.copy_rates_range, []

    def ask(symbol, timeframe, since, until):
        if timeframe == rig.api.TIMEFRAME_M1 and until - since > timedelta(days=3).total_seconds():
            asked.append(since)
            if len(asked) % 2:
                return rig.api._fail(-1)
        return read(symbol, timeframe, since, until)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.until(T + timedelta(seconds=10), every=1)
    assert len(asked) >= 8
    assert rig.held() == ["XAUUSD"]


@pytest.mark.parametrize("arrives", [30, 60, 120, 600])
def test_a_history_that_the_terminal_still_downloads_is_asked_for_again(make, monkeypatch, arrives):
    """A new terminal has the last month and fetches the rest in the background, once somebody wants it."""
    rig = make()
    rig.clock.time = T - timedelta(minutes=30)
    rig.study(trial(Wish(at="10:00", memory=119)))
    rig.demo()
    whole, first = rig.api.copy_rates_range, rig.clock.now()

    def ask(symbol, timeframe, since, until):
        bars = whole(symbol, timeframe, since, until)
        fetched = rig.clock.now() >= first + timedelta(seconds=arrives)
        return bars if fetched else bars[bars["time"] >= (first - timedelta(days=30)).timestamp()]

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.until(T + timedelta(seconds=30), every=5)
    assert rig.held() == ["XAUUSD"]
    assert rig.beat.status == "ok"


def test_a_history_that_is_really_shorter_is_not_asked_for_all_the_time(make, monkeypatch):
    rig = make()
    rig.api.first_bar = T - timedelta(days=60)
    rig.study(trial(Wish(at="10:00", memory=119)))
    rig.demo()
    long, whole = [], rig.api.copy_rates_range

    def ask(symbol, timeframe, since, until):
        if until - since > timedelta(days=3).total_seconds():
            long.append(rig.clock.now())
        return whole(symbol, timeframe, since, until)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.until(at("16:00"), every=10)
    assert "za malo historii" in rig.beat.detail
    assert len(long) < 80
    assert not [t for t in long if t > at("15:00")]


def test_a_strategy_can_ask_to_leave(make):
    rig = make()
    rig.study(trial(Wish(at="10:00", leave="11:00")))
    rig.demo()
    rig.start()
    rig.until(at("10:59"), every=300)
    assert rig.held() == ["XAUUSD"]
    rig.until(at("11:00") + timedelta(seconds=2), every=1)
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "SIGNAL"


def test_after_leaving_the_same_bar_can_bring_a_new_trade(make):
    """As in the lab: the bar that ends one trade may begin the next."""
    rig = make()
    rig.study(trial(Wish(at="10:00 11:00", leave="11:00")))
    rig.demo()
    rig.start()
    rig.until(at("11:00") + timedelta(seconds=30), every=5)
    assert [t["state"] for t in rig.trades()] == ["CLOSED", "OPEN"]


def test_the_stop_at_the_broker_ends_a_trade_and_the_books_learn_of_it(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.price("XAUUSD", 3595.0)
    rig.wait(2)
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "STOP")
    assert rig.trade["net"] == pytest.approx(-2.59)
    assert rig.view(board.RiskView).trades_today == 1


# -- everything has to go --------------------------------------------------------------------------


def test_the_kill_switch_closes_everything_and_keeps_it_closed(make):
    rig = make()
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    assert rig.held() == ["XAUUSD"]
    switches.kill(rig.db, rig.ctx.state_dir, actor="wlasciciel", now=rig.clock.now(), reason="boje sie")
    rig.wait(2)
    assert rig.held() == []
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "KILL")
    assert "boje sie" in " ".join(rig.view(board.GateView).blocked_by)
    rig.until(T + timedelta(minutes=46))
    assert rig.held() == []
    assert [reasons(d) for d in rig.decisions()] == [["signal"], [], ["kill"], ["kill"], ["kill"]]
    switches.release(rig.db, rig.ctx.state_dir, actor="wlasciciel", now=rig.clock.now(), reason="juz nie")
    rig.until(T + timedelta(minutes=61))
    assert rig.held() == ["XAUUSD"]


@pytest.fixture
def two(make) -> Rig:
    """Gold and euro are open at the broker until the end of the day."""
    made: Rig = make()
    made.study(
        trial(Wish(at="10:00", hold="17:30"), name="a"),
        trial(Wish(at="10:00", stop=0.002, hold="17:30"), name="b", market="EURUSD"),
    )
    made.demo()
    made.start()
    made.until(T + timedelta(minutes=1), every=1)
    assert sorted(made.held()) == ["EURUSD", "XAUUSD"]
    return made


@pytest.mark.parametrize("why", ["the switch", "the mode"])
def test_nothing_is_opened_that_was_called_off_while_it_waited_for_an_answer(rig, monkeypatch, why):
    """The gate has let it pass, and then the terminal takes its time."""
    rig.until(T)
    check, asked = Mt5Broker.check, []

    def slow(self, request):
        asked.append(request)
        rig.clock.advance(seconds=5)
        if len(asked) == 2 and why == "the switch":
            (rig.ctx.state_dir / "KILL").touch()
        elif len(asked) == 2:
            switches.set_mode(rig.db, Mode.DRY_RUN, actor="cli", now=rig.clock.now(), reason="koniec")
        answer = check(self, request)
        return answer if len(asked) > 2 else replace(answer, outcome=Outcome.REJECTED, code=-10005)

    monkeypatch.setattr(Mt5Broker, "check", slow)
    rig.wait(60)
    assert len(asked) == 2
    assert rig.api.sent == []
    assert rig.trade["state"] == "REJECTED"


def test_the_kill_switch_works_while_the_history_of_deals_is_silent(two):
    two.api.broken["history_deals_get"] = -1  # Terminal: Call failed
    two.api.price("XAUUSD", 3590.0)  # the stop at the broker ends the gold trade
    two.wait(5)
    assert two.held() == ["EURUSD"]
    switches.kill(two.db, two.ctx.state_dir, actor="panel", now=two.clock.now(), reason="stop")
    two.wait(2)
    assert two.held() == []


def test_the_journal_does_not_repeat_that_it_closes_what_the_broker_does_not_show(two):
    two.api.broken["history_deals_get"] = -1
    two.api.price("XAUUSD", 3590.0)
    two.wait(5)
    switches.kill(two.db, two.ctx.state_dir, actor="panel", now=two.clock.now(), reason="stop")
    two.wait(60)
    [closing] = [text for text in two.said("warning", kind="risk") if "zamykam" in text]
    assert "(EURUSD)" in closing


def test_the_day_ends_while_the_history_of_deals_is_silent(two):
    two.until(at("16:40"), every=600)
    two.api.broken["history_deals_get"] = -1
    two.api.price("XAUUSD", 3590.0)
    two.until(at("16:45"), every=15)
    assert two.held() == []


@pytest.mark.parametrize("name", ["KILL", "KILL.txt"])
def test_the_kill_file_alone_is_enough(rig, name):
    rig.until(T + timedelta(minutes=5))
    (rig.ctx.state_dir / name).touch()
    rig.wait(2)
    assert rig.held() == []


def no_hours_of_gold(rig: Rig) -> None:
    rig.api.broken["copy_rates_range"] = -1


def a_wrong_clock(rig: Rig) -> None:
    rig.api.skew = timedelta(minutes=20)


@pytest.fixture(params=[no_hours_of_gold, a_wrong_clock])
def timeless(rig, request) -> Rig:
    """The terminal has been started anew with gold open, and nobody knows the time of its server."""
    rig.until(T + timedelta(minutes=5))
    assert rig.held() == ["XAUUSD"]
    request.param(rig)
    rig.api.kill()
    rig.wait(90)
    assert "nieznany czas serwera" in rig.beat.detail
    assert rig.held() == ["XAUUSD"]  # its stop is at the broker, and nothing has to go
    return rig


def heal(rig: Rig) -> None:
    rig.api.broken.clear()
    rig.api.skew = timedelta()


@pytest.mark.parametrize("why", ["the switch", "the file", "a halt", "the mode"])
def test_what_must_go_goes_although_nobody_knows_the_time_of_the_server(timeless, why):
    now = timeless.clock.now()
    if why == "the switch":
        timeless.db.set_control("kill", "on", actor="panel", now=now, reason="boje sie")
    elif why == "the file":
        (timeless.ctx.state_dir / "KILL").touch()
    elif why == "a halt":
        RiskBook(timeless.db, RiskLimits(), Mode.DEMO).halt("audyt", now=now)
    else:
        switches.set_mode(timeless.db, Mode.DRY_RUN, actor="cli", now=now, reason="koniec")
    timeless.wait(61)
    assert timeless.held() == []
    [note] = [m for m in timeless.said("warning") if "zamykam" in m]
    assert "XAUUSD" in note
    timeless.wait(600)
    assert len(timeless.api.sent) == 2  # the entry and one closing order
    assert [m for m in timeless.said("warning") if "zamykam" in m] == [note]
    # nothing is open that somebody would have to look after
    assert [a for a in timeless.alarms() if "handel zatrzymany" not in a] == []
    heal(timeless)
    timeless.wait(90)
    assert timeless.trade["state"] == "CLOSED"


def test_what_happened_without_the_time_of_the_server_is_over_when_it_is_known_again(make):
    rig = make()
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    a_wrong_clock(rig)
    rig.api.kill()
    file = rig.ctx.state_dir / "KILL"
    file.touch()
    rig.wait(90)
    assert rig.held() == []
    heal(rig)
    file.unlink()
    rig.until(T + timedelta(minutes=16))
    assert rig.held() == ["XAUUSD"]
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(180)
    assert rig.held() == ["XAUUSD"]
    [alarm] = rig.alarms()
    assert "XAUUSD" in alarm
    heal(rig)
    rig.wait(90)
    rig.api.lag = 1.5
    sent = len(rig.api.sent)
    file.touch()
    rig.wait(20)
    assert rig.held() == []
    assert len(rig.api.sent) == sent + 1


@pytest.mark.parametrize("why", ["the plan", "a release"])
def test_when_the_time_of_one_is_over_all_go_without_the_time_of_the_server(make, why):
    rig = make()
    rig.study(
        trial(Wish(at="10:00", hold="10:30" if why == "the plan" else "15:00"), name="a"),
        trial(Wish(at="10:00", stop=0.002, hold="15:00"), name="b", market="EURUSD"),
    )
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    if why == "a release":
        release = Release(T + timedelta(minutes=30) + FLAT_BEFORE, "CPI")
        with rig.db.write() as con:
            calendar_feed._add_windows(con, [release], calendar_feed.FED.name, rig.clock.now())
    no_hours_of_gold(rig)
    rig.api.kill()
    rig.until(T + timedelta(minutes=29), every=10)
    assert sorted(rig.held()) == ["EURUSD", "XAUUSD"]
    rig.until(T + timedelta(minutes=32), every=10)
    assert rig.held() == []


def test_a_refused_closing_is_repeated_also_without_the_time_of_the_server(timeless):
    for _ in range(6):
        timeless.api.script(retcode=10021)
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(180)
    assert timeless.held() == []


@pytest.mark.parametrize("function", ["positions_get", "order_send"])
def test_the_owner_hears_of_a_position_that_does_not_go_without_the_time_of_the_server(timeless, function):
    timeless.api.broken[function] = -1
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(120)
    assert len([m for m in timeless.said("warning") if "zamykam" in m]) == 1
    [link, by_hand] = sorted(timeless.alarms())
    assert "Otwarte pozycje: XAUUSD" in link
    assert "zamknij ja teraz" in by_hand
    assert "XAUUSD" in by_hand
    del timeless.api.broken[function]
    timeless.wait(61)
    assert timeless.held() == []


def test_an_empty_list_or_two_do_not_calm_the_owner_when_the_terminal_falls_silent_after_them(timeless):
    """They can be wrong for a moment, and they would be the last thing that anybody has seen."""
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(2)
    assert timeless.held() == []
    assert 0 < timeless.trader._exit.empty < 5
    timeless.api.broken["positions_get"] = -1
    timeless.wait(70)
    [by_hand] = [text for text in timeless.alarms() if "nie jest jeszcze zamknieta" in text]
    assert "XAUUSD" in by_hand


def test_nobody_else_loses_a_position_when_the_time_of_the_server_is_unknown(timeless):
    order = {"action": 1, "symbol": "XAUUSD", "type": 0, "volume": 0.01, "type_filling": 0}
    assert timeless.api.order_send(order | {"magic": 0, "comment": "", "sl": 3590.0}).retcode == 10009
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(61)
    assert [p.magic for p in timeless.api._open] == [0]


def test_a_refused_closing_is_repeated_as_slowly_as_with_the_time(timeless):
    """An order in every second helps nobody, and the owner has to hear that it does not work."""
    for _ in range(4000):
        timeless.api.script(retcode=10018)
    sent = len(timeless.api.sent)
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(3600)
    orders = len(timeless.api.sent) - sent
    assert 55 <= orders <= 70
    noted = [e.payload for e in timeless.db.events(kind="order", limit=500)]
    assert len([p for p in noted if p["action"] == "close" and p["code"] == 10018]) == orders
    by_hand = [text for text in timeless.alarms() if "zamknij ja teraz" in text]
    assert len(by_hand) == 3  # after a minute, and then ever more rarely
    assert all("XAUUSD" in text for text in by_hand)


@pytest.mark.parametrize("kind", ["hedging", "netting"])
def test_a_closing_that_comes_late_is_not_doubled_without_the_time(make, kind):
    """On a netting account a second order would open an opposite position, which has no stop."""
    rig = make()
    rig.api.account["margin_mode"] = 2 if kind == "hedging" else 0
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))

    def shown() -> tuple:
        return tuple((p.type, p.volume) for p in rig.api.positions_get())

    held = shown()
    assert len(held) == 1
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(20)
    for _ in range(20):
        rig.api.script(retcode=10012, fills_after=25)
    (rig.ctx.state_dir / "KILL").touch()
    seen = set()
    for _ in range(150):
        rig.wait(1)
        seen.add(shown())
    assert seen == {held, ()}


def halted(rig: Rig) -> str:
    return RiskBook(rig.db, RiskLimits(), Mode.DEMO).state(()).halted


def answered(rig: Rig) -> list[int]:
    """What the broker has said about orders, by the journal, newest first."""
    return [e.payload["code"] for e in rig.db.events(kind="order")]


def close_with_a_riddle(rig: Rig) -> None:
    """The switch is pressed, and the look that closes the position gets an answer that nobody knows."""
    rig.api.script(retcode=10099, fills_after=0)
    (rig.ctx.state_dir / "KILL").touch()
    sent = len(rig.api.sent)
    while len(rig.api.sent) == sent:
        rig.clock.sleep(1)
        rig.trader.step()
    assert rig.held() == []


def test_an_answer_that_nobody_understands_stops_the_desk_also_without_the_time(timeless):
    close_with_a_riddle(timeless)
    timeless.wait(2)
    assert "nierozpoznana odpowiedz" in halted(timeless)
    assert answered(timeless)[0] == 10099


def test_an_answer_that_nobody_understands_is_not_lost_when_the_desk_leaves(timeless):
    """In the same second the terminal answers everything again, so nothing is closed without the books."""
    close_with_a_riddle(timeless)
    heal(timeless)
    timeless.trader.leave()
    assert "nierozpoznana odpowiedz" in halted(timeless)
    assert 10099 in answered(timeless)


def test_an_answer_that_nobody_understands_in_the_last_seconds_is_not_lost(timeless):
    timeless.api.script(retcode=10099, fills_after=0)
    timeless.trader.leave()
    assert timeless.held() == []
    assert "nierozpoznana odpowiedz" in halted(timeless)
    assert answered(timeless)[0] == 10099


def test_an_answer_that_nobody_understands_waits_until_the_database_is_free(timeless, monkeypatch):
    close_with_a_riddle(timeless)
    (timeless.ctx.state_dir / "KILL").unlink()
    write, end = Database.write, timeless.clock.now() + timedelta(seconds=20)

    def locked(self):
        if timeless.clock.now() < end:
            timeless.clock.advance(seconds=5)
            raise sqlite3.OperationalError("database is locked")
        return write(self)

    monkeypatch.setattr(Database, "write", locked)
    timeless.wait(40)
    assert "nierozpoznana odpowiedz" in halted(timeless)
    assert answered(timeless)[0] == 10099


def test_what_has_been_closed_without_the_time_is_not_called_open_later(timeless):
    """The books still know nothing of it, and now the terminal does not answer at all."""
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(5)
    assert timeless.held() == []
    timeless.api.broken.update(account_info=-10005, positions_get=-10005)
    timeless.wait(1200, every=5)
    assert [a for a in timeless.alarms() if "XAUUSD" in a] == []


@pytest.mark.parametrize("wish", [{"hold": "15:00", "leave": "11:00"}, {"hold": "11:00"}], ids=str)
def test_a_trade_that_only_waits_for_its_result_takes_no_other_with_it(make, wish):
    """It has been closed, and the broker had not shown its deal yet when the terminal was started anew."""
    rig = make()
    rig.study(
        trial(Wish(at="10:00", **wish), name="a"),
        trial(Wish(at="10:00", hold="15:00", stop=0.002), name="b", market="EURUSD"),
    )
    rig.demo()
    rig.start()
    rig.until(at("10:59"), every=5)
    assert sorted(rig.held()) == ["EURUSD", "XAUUSD"]
    rig.api.broken["history_deals_get"] = -1
    rig.until(at("11:00"), every=1)
    rig.wait(5)
    assert (rig.held(), rig.trades()[0]["state"]) == (["EURUSD"], "CLOSING")
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(120)
    assert rig.held() == ["EURUSD"]
    assert not [text for text in rig.said("warning") if "zamykam" in text]


def test_what_has_begun_without_the_time_goes_on_when_its_reason_is_gone(timeless):
    """As with the books: a position that was told to leave does not stay after all."""
    switch = timeless.ctx.state_dir / "KILL"
    for _ in range(3):
        timeless.api.script(retcode=10021)
    switch.touch()
    timeless.wait(2)
    switch.unlink()
    timeless.wait(60)
    assert timeless.held() == []


@pytest.mark.parametrize("way", ["a look", "leaving", "a mistake"])
def test_nobody_believes_a_terminal_without_its_server_that_nothing_is_open(timeless, way):
    """Started anew it shows no positions until it has reached the broker."""
    positions, before = timeless.api.positions_get, timeless.alarms()
    timeless.api.disconnect()
    timeless.api.positions_get = lambda **_: ()
    (timeless.ctx.state_dir / "KILL").touch()
    if way == "a look":
        timeless.wait(130)
    elif way == "leaving":
        timeless.trader.leave()
    else:
        timeless.trader.abandon(RuntimeError("proba"))
    news = [text for text in timeless.alarms() if text not in before and "XAUUSD" in text]
    assert news != []
    if way != "a look":
        assert "nie ma polaczenia z serwerem" in news[-1]
    else:
        timeless.api.positions_get = positions
        timeless.api.reconnect()
        timeless.wait(70)
        assert timeless.held() == []


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_whoever_ends_does_not_believe_the_first_empty_list(timeless, way):
    """A terminal that has reached its broker a moment ago may not have the positions yet."""
    whole, asked = timeless.api.positions_get, []

    def late(**more):
        asked.append(more)
        return whole(**more) if len(asked) > 1 else ()

    timeless.api.positions_get = late
    if way == "leaving":
        timeless.trader.leave()
    else:
        timeless.trader.abandon(RuntimeError("proba"))
    assert timeless.held() == []


@pytest.mark.parametrize("before", ["a refusal", "no clear answer"])
def test_after_a_mistake_only_an_order_that_may_be_on_its_way_is_not_repeated(make, before):
    """On a netting account, where a second one opens an opposite position when both are carried out."""
    rig = make()
    rig.api.account["margin_mode"] = 0
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    for _ in range(4):
        rig.api.script(
            **({"retcode": 10018} if before == "a refusal" else {"retcode": 10012, "fills_after": 40})
        )
    (rig.ctx.state_dir / "KILL").touch()
    rig.wait(20)
    sent = len(rig.api.sent)
    rig.trader.abandon(RuntimeError("proba"))
    assert rig.held() == ([] if before == "a refusal" else ["XAUUSD"])
    assert len(rig.api.sent) == sent + (before == "a refusal")


@pytest.mark.parametrize("known", [True, False], ids=["the time is known", "no time"])
@pytest.mark.parametrize("why", ["the switch", "the mode"])
def test_on_a_netting_account_a_new_process_does_not_double_a_closing(make, why, known):
    """The answer to the first order was a timeout, and the server carries it out forty seconds later."""
    rig = make()
    rig.api.account["margin_mode"] = 0
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    rig.api.script(retcode=10012, fills_after=40)
    if why == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
    else:
        switches.set_mode(rig.db, Mode.DRY_RUN, actor="cli", now=rig.clock.now(), reason="koniec")
    rig.wait(5)
    if not known:
        a_wrong_clock(rig)
        rig.api.kill()
    rig.start()
    rig.wait(600, every=5)
    assert rig.held() == []
    assert len(rig.api.sent) == 2


def netting(make) -> Rig:
    """Gold is open on an account where a second closing order opens an opposite position."""
    made: Rig = make()
    made.api.account["margin_mode"] = 0
    made.study(trial(Wish(at="10:00")))
    made.demo()
    made.start()
    made.until(T + timedelta(minutes=5))
    assert made.held() == ["XAUUSD"]
    return made


def test_a_closing_that_was_refused_is_tried_again_at_once_also_without_the_books(make):
    """Only an order without a clear answer may still be on its way."""
    rig = netting(make)
    rig.api.script(retcode=10018)
    (rig.ctx.state_dir / "KILL").touch()
    rig.wait(1)
    assert rig.held() == ["XAUUSD"]
    rig.trader.abandon(RuntimeError("proba"))
    assert rig.held() == []


def test_a_new_process_counts_the_pause_from_a_late_answer(make):
    """The package comes back only after a minute, without an answer, and the server does it later still."""
    rig = netting(make)
    send, before = rig.api.order_send, len(rig.api.sent)

    def slow(order):
        rig.api.order_send = send
        rig.api.script(retcode=10012, fills_after=100)
        answer = send(order)
        rig.clock.advance(seconds=70)
        return answer

    rig.api.order_send = slow
    (rig.ctx.state_dir / "KILL").touch()
    while len(rig.api.sent) == before:
        rig.wait(1)
    rig.start()
    rig.wait(120)
    assert rig.held() == []
    assert len(rig.api.sent) == before + 1


def test_an_order_that_was_interrupted_is_not_repeated_beside_books_that_nobody_can_read(make, monkeypatch):
    """The process knows itself what it has sent last."""
    rig = netting(make)
    rig.api.script(retcode=10012, fills_after=20)
    before = len(rig.api.sent)
    stopped_in_an_order(rig)
    with monkeypatch.context() as patch:
        busy_for(rig, patch, 9, reading=True)
        end(rig)
    rig.clock.advance(seconds=30)
    rig.api.positions_get()  # now the server has carried it out
    assert rig.held() == []
    assert len(rig.api.sent) == before + 1


@pytest.mark.parametrize("reading", [False, True], ids=["writing", "reading"])
def test_a_database_that_is_free_for_the_last_words_takes_the_order_too(make, monkeypatch, reading):
    """The next process has to know that an order may be on its way."""
    rig = netting(make)
    rig.api.script(retcode=10012, fills_after=30)
    busy_for(rig, monkeypatch, 13, reading=reading)
    end(rig)
    assert "NIE UDALO SIE" in rig.alarms()[-1]
    assert rig.trade["state"] == "CLOSING"


@pytest.mark.parametrize("known", [True, False], ids=["the time is known", "no time"])
@pytest.mark.parametrize("why", ["the switch", "the mode", "a mistake"])
def test_a_new_process_does_not_double_a_closing_that_was_sent_without_the_books(make, why, known):
    """As above, only that the process before had to close without them."""
    rig = netting(make)
    if why != "a mistake" or not known:
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(30)
    rig.api.script(retcode=10012, fills_after=40)
    if why == "a mistake":
        rig.trader.abandon(RuntimeError("proba"))
    elif why == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
        rig.wait(5)
    else:
        switches.set_mode(rig.db, Mode.DRY_RUN, actor="cli", now=rig.clock.now(), reason="koniec")
        rig.wait(5)
    if known:
        heal(rig)
    (rig.ctx.state_dir / "KILL").touch()
    rig.start()
    rig.wait(600, every=5)
    assert rig.held() == []
    assert len(rig.api.sent) == 2


def stopped_in_an_order(rig: Rig) -> None:
    """The request to end comes while an order to close is under way, so nobody hears the answer to it."""
    send = rig.api.order_send

    def stopped(order):
        rig.api.order_send = send
        send(order)
        raise KeyboardInterrupt

    rig.api.order_send = stopped
    (rig.ctx.state_dir / "KILL").touch()
    with pytest.raises(KeyboardInterrupt):
        rig.wait(10)


@pytest.mark.parametrize("books", ["the same", "new ones"])
def test_a_clear_refusal_without_the_books_is_no_doubt_for_them(make, books):
    """The time of the server is known again a moment later, and no order can be on its way any more."""
    rig = netting(make)
    a_wrong_clock(rig)
    rig.api.kill()
    if books == "new ones":
        rig.start()
    rig.wait(30)
    rig.api.script(retcode=10004)
    (rig.ctx.state_dir / "KILL").touch()
    sent = len(rig.api.sent)
    while len(rig.api.sent) == sent:
        rig.wait(1)
    assert (answered(rig)[0], rig.held()) == (10004, ["XAUUSD"])
    heal(rig)
    rig.trader._again = rig.clock.now()  # the next look connects
    rig.wait(10)
    assert rig.held() == []


@pytest.mark.parametrize("carried_out", ["at once", "later"])
@pytest.mark.parametrize("before", ["no time", "a refusal"])
def test_an_order_in_whose_middle_the_desk_was_stopped_is_not_doubled(make, before, carried_out):
    """Without the time of the server the books cannot help. After a clear refusal they are not asked."""
    rig = netting(make)
    if before == "no time":
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(30)
    else:
        rig.api.script(retcode=10004)
        (rig.ctx.state_dir / "KILL").touch()
        rig.wait(1)
        assert answered(rig)[0] == 10004
    if carried_out == "later":
        rig.api.script(retcode=10012, fills_after=4)
    else:
        rig.api.lag = 3.0  # and the terminal still shows the position
    stopped_in_an_order(rig)
    sent = len(rig.api.sent)
    rig.trader.leave()
    rig.start()
    rig.wait(120)
    assert rig.held() == []
    assert len(rig.api.sent) == sent


class Abroad:
    """The time at the broker, which goes on while somebody turns the clock of the computer."""

    def __init__(self, rig: Rig) -> None:
        self.here, self.wrong = rig.clock, timedelta()
        rig.api.clock = self

    def now(self) -> datetime:
        return self.here.now() - self.wrong

    def turn(self, minutes: float) -> None:
        self.here.advance(minutes=minutes)
        self.wrong += timedelta(minutes=minutes)


@pytest.mark.parametrize("why", ["the switch", "the mode"])
@pytest.mark.parametrize(
    ("wrong", "process"), [(-20, "the same"), (20, "the same"), (20, "a new one")], ids=str
)
def test_a_clock_that_is_set_right_does_not_double_a_closing(make, wrong, process, why):
    """That it was wrong is why nobody knew the time of the server. The first order has had no answer."""
    rig = netting(make)
    broker = Abroad(rig)
    broker.turn(wrong)
    rig.api.kill()
    rig.wait(30)
    assert "nieznany czas serwera" in rig.beat.detail
    sent = len(rig.api.sent)
    rig.api.script(retcode=10012, fills_after=30)
    if why == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
    else:
        switches.set_mode(rig.db, Mode.DRY_RUN, actor="cli", now=rig.clock.now(), reason="koniec")
    while len(rig.api.sent) == sent:
        rig.wait(1)
    rig.wait(3)
    broker.turn(-wrong)
    if process == "a new one":
        rig.start()
    rig.trader._again = rig.clock.now()  # the next look connects
    rig.wait(120)
    assert rig.held() == []
    assert len(rig.api.sent) == sent + 1


def test_the_time_that_is_back_puts_no_order_off_that_can_do_no_harm(make):
    """The server of a hedging account finds the position by its ticket, so nothing is closed twice."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(30)
    for _ in range(6):
        rig.api.script(retcode=10012)
    (rig.ctx.state_dir / "KILL").touch()
    sent = len(rig.api.sent)
    while len(rig.api.sent) < sent + 5:
        rig.wait(1)
    last = rig.clock.now()
    rig.wait(50)
    heal(rig)
    rig.trader._again = rig.clock.now()  # the next look connects
    while len(rig.api.sent) < sent + 6:
        rig.wait(1)
    assert rig.clock.now() - last <= timedelta(seconds=62)


def test_closing_without_the_time_goes_on_when_the_clock_is_set_back(timeless):
    """It is still wrong then. The next try must not wait until the clock is where it was."""
    for _ in range(3):
        timeless.api.script(retcode=10021)
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(12)
    assert timeless.held() == ["XAUUSD"]
    timeless.clock.advance(minutes=-30)
    timeless.wait(15)
    assert timeless.held() == []


@pytest.mark.parametrize("last", [3, 4, 7])
def test_the_first_lists_of_a_terminal_that_has_just_started_are_not_believed(timeless, last):
    """They are empty but for the fourth, and then the terminal loses its broker. The owner hears of the
    open position, which the broker does not close."""
    whole, asked = timeless.api.positions_get, []

    def empty(**more):
        asked.append(1)
        return whole(**more) if len(asked) == 4 else ()

    timeless.api.positions_get = empty
    timeless.api.script(retcode=10018)
    (timeless.ctx.state_dir / "KILL").touch()
    while len(asked) < last:
        timeless.wait(1)
    timeless.api.disconnect()
    timeless.wait(180)
    [alarm] = [text for text in timeless.alarms() if "nie ma polaczenia z brokerem" in text]
    assert "Otwarte pozycje: XAUUSD" in alarm


def test_after_an_order_that_never_arrived_who_leaves_sends_another(trading):
    """On a hedging account it can do no harm, although nobody has heard an answer to the first."""
    known = trading.trader._reached
    trading.api.script(retcode=10012)
    stopped_in_an_order(trading)
    assert trading.held() == ["XAUUSD"]
    moments = closed_after(trading, trading.clock.now())
    trading.trader.leave()
    assert trading.held() == []
    assert moments[0] <= (1 if known else 10)  # without the books it is taken for an order in doubt


def test_after_a_mistake_in_a_new_process_the_order_of_the_one_before_is_not_doubled(make):
    """The new one has its books already and knows from them that somebody has begun to close."""
    rig = netting(make)
    (rig.ctx.state_dir / "KILL").touch()
    rig.api.script(retcode=10012, fills_after=40)
    rig.wait(2)
    rig.start()
    rig.trader.abandon(RuntimeError("proba"))
    rig.clock.advance(seconds=60)
    rig.api.positions_get()
    assert rig.held() == []
    assert len(rig.api.sent) == 2


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_a_server_that_is_back_in_time_still_gets_the_closing_order(make, way):
    """The terminal shows its old list all the time, and an order without a server would cost a minute."""
    rig = netting(make)
    rig.api.disconnect()
    sleep, back = rig.clock.sleep, rig.clock.now() + timedelta(seconds=8)

    def sleeping(seconds):
        sleep(seconds)
        if rig.clock.now() >= back:
            rig.api.reconnect()

    rig.clock.sleep = sleeping
    if way == "leaving":
        rig.trader.leave()
    else:
        rig.trader.abandon(RuntimeError("proba"))
    assert rig.held() == []


def closed_after(rig: Rig, begun: datetime) -> list[float]:
    """The seconds until each closing order, from now on."""
    send, moments = rig.api.order_send, []

    def noted(order):
        moments.append((rig.clock.now() - begun).total_seconds())
        return send(order)

    rig.api.order_send = noted
    return moments


def end(rig: Rig) -> None:
    """As `trader.run` ends when somebody asks for it."""
    try:
        rig.trader.leave()
    except sqlite3.Error as exc:
        rig.trader.abandon(exc)


def test_a_terminal_that_comes_back_without_its_time_makes_no_farewell_longer(rig):
    """It takes some seconds to start, and then the broker refuses. Every way out has the same end."""
    rig.until(T + timedelta(minutes=5))
    rig.api.kill()
    rig.api.start_error = -10003
    begun, info = rig.clock.now(), rig.api.initialize

    def started(*args, **more):
        if lasted(rig, begun) >= 7:
            rig.api.start_error = None
            no_hours_of_gold(rig)
        return info(*args, **more)

    rig.api.initialize = started
    for _ in range(20):
        rig.api.script(retcode=10018)
    rig.trader.leave()
    assert "NIE UDALO SIE zamknac pozycji: XAUUSD" in rig.alarms()[-1]
    assert lasted(rig, begun) < 15


def test_orders_that_nobody_could_write_down_make_no_farewell_longer(timeless, monkeypatch):
    """The database is taken right before the order, the request to end comes in its middle, and then
    the broker is gone."""
    lists = timeless.api.positions_get

    def busy(**more):
        timeless.api.positions_get = lists
        busy_for(timeless, monkeypatch, 90)
        return lists(**more)

    timeless.api.positions_get = busy
    timeless.api.script(retcode=10012)
    stopped_in_an_order(timeless)
    timeless.api.disconnect()
    begun = timeless.clock.now()
    end(timeless)
    assert lasted(timeless, begun) < 15


def test_a_database_that_is_taken_in_the_last_second_makes_no_farewell_longer(rig, monkeypatch):
    """Without a connection the whole time has gone by, and nobody can read the books any more."""
    rig.until(T + timedelta(minutes=5))
    rig.api.disconnect()
    begun, info = rig.clock.now(), rig.api.terminal_info

    def taken():
        if lasted(rig, begun) >= 12:
            rig.api.terminal_info = info
            busy_for(rig, monkeypatch, 60, reading=True)
        return info()

    rig.api.terminal_info = taken
    end(rig)
    assert rig.api.terminal_info is info
    assert lasted(rig, begun) < 15


def test_an_order_without_the_books_touches_no_finished_trade(timeless):
    """Another broker may have given the same number to a position a month ago."""
    ticket, before = timeless.trade["position_ticket"], timeless.clock.now() - timedelta(days=30)
    old = intent(timeless.db, before, mode="DEMO", position_ticket=ticket)
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(5)
    states = {row["id"]: row["state"] for row in timeless.trades()}
    assert states.pop(old) == "CLOSED"
    assert list(states.values()) == ["CLOSING"]


@pytest.mark.parametrize("trouble", ["no connection", "an order without an answer"])
@pytest.mark.parametrize("seconds", [14, 60])
def test_a_farewell_ends_in_time_also_when_nothing_could_be_sent(make, monkeypatch, trouble, seconds):
    """The whole time has gone by, and then the database does not take the last words."""
    rig = netting(make)
    if trouble == "no connection":
        rig.api.disconnect()
    else:
        rig.api.script(retcode=10012)
        (rig.ctx.state_dir / "KILL").touch()
        rig.wait(3)
    begun = rig.clock.now()
    busy_for(rig, monkeypatch, seconds)
    end(rig)
    assert lasted(rig, begun) < 15


def test_who_leaves_does_not_wait_long_for_a_busy_database(rig, monkeypatch):
    """The supervisor waits fifteen seconds for the desk, and so long the desk usually waits for the books."""
    rig.until(T + timedelta(minutes=5))
    busy_for(rig, monkeypatch, 60)
    moments = closed_after(rig, rig.clock.now())
    end(rig)
    assert rig.held() == []
    assert moments[0] <= 5


def lasted(rig: Rig, begun: datetime) -> float:
    return (rig.clock.now() - begun).total_seconds()


@pytest.mark.parametrize("lock", ["IMMEDIATE", "EXCLUSIVE"])
def test_a_file_that_is_really_locked_leaves_enough_time_to_close(rig, monkeypatch, lock):
    """With a real lock and real seconds, because every system waits for a file in its own way."""
    rig.until(T + timedelta(minutes=5))
    sent, send, moment, begun = [], rig.api.order_send, rig.clock.now(), time.monotonic()

    def timed(order):
        sent.append(time.monotonic() - begun)
        return send(order)

    monkeypatch.setattr(rig.clock, "now", lambda: moment + timedelta(seconds=time.monotonic() - begun))
    monkeypatch.setattr(rig.clock, "sleep", time.sleep)
    rig.api.order_send = timed
    with closing(sqlite3.connect(rig.db.path, isolation_level=None)) as other:
        other.execute(f"BEGIN {lock}")
        end(rig)
        took = time.monotonic() - begun
        other.execute("ROLLBACK")
    assert rig.held() == []
    assert sent[0] < 9
    assert took < 15  # by then the supervisor would have ended it by force


def test_a_simulation_that_is_stopped_waits_for_a_busy_database(make, monkeypatch):
    """Nothing is open at a broker, so there is no hurry and nothing to wake anybody for."""
    rig = dry(make, {})
    rig.until(T + timedelta(minutes=5))
    assert rig.trade["state"] == "OPEN"
    begun = rig.clock.now()
    busy_for(rig, monkeypatch, 8)
    end(rig)
    assert "trader zatrzymany" in rig.said("info")[-1]
    assert rig.alarms() == []
    assert lasted(rig, begun) <= 15


def test_the_last_words_wait_for_a_busy_database(trading, monkeypatch):
    """Everything is closed by then, and a database that was locked is no news on the phone."""
    begun, last_notes = trading.clock.now(), trading.trader._write_answers
    end_of_work = "CLOSED" if trading.trader._reached else "CLOSING"

    def busy() -> None:
        if trading.held() == [] and trading.trade["state"] == end_of_work:
            trading.trader._write_answers = last_notes
            busy_for(trading, monkeypatch, 9)
        last_notes()

    trading.trader._write_answers = busy
    end(trading)
    assert trading.held() == []
    assert trading.said("info")[-1] == "trader zatrzymany, nic nie jest otwarte"
    assert trading.alarms() == []
    assert lasted(trading, begun) <= 15


@pytest.mark.parametrize("filled", ["meanwhile", "later"])
def test_an_order_without_an_answer_is_minded_while_the_books_cannot_be_read(make, monkeypatch, filled):
    """The disk is slow for some seconds, just when the desk is asked to stop."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012, fills_after=12 if filled == "meanwhile" else 90)
    rig.wait(3)
    assert rig.trade["state"] == "UNKNOWN"
    begun = rig.clock.now()
    busy_for(rig, monkeypatch, 5, reading=True)
    end(rig)
    if filled == "meanwhile":
        assert (len(rig.api.sent), rig.held()) == (2, [])
    else:
        assert "moze jeszcze otworzyc pozycje: XAUUSD" in rig.alarms()[-1]
    assert lasted(rig, begun) <= 15


def test_what_was_closed_while_the_books_could_not_be_read_is_noted(rig, monkeypatch):
    rig.until(T + timedelta(minutes=5))
    busy_for(rig, monkeypatch, 5, reading=True)
    end(rig)
    assert rig.held() == []
    assert rig.alarms()[-1].endswith("nic nie jest otwarte")
    [note] = rig.db.events(ref=board.CLOSED)
    assert note.payload["trades"] == [rig.trade["id"]]


def stop_or_fail(rig: Rig, way: str) -> None:
    if way == "leaving":
        end(rig)
    else:
        rig.trader.abandon(RuntimeError("proba"))


@pytest.mark.parametrize("reading", [False, True], ids=["writing", "reading"])
@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_a_busy_database_holds_up_no_farewell(trading, monkeypatch, way, reading):
    """After fifteen seconds the supervisor would end it by force."""
    begun = trading.clock.now()
    busy_for(trading, monkeypatch, 60, reading=reading)
    moments = closed_after(trading, begun)
    stop_or_fail(trading, way)
    assert trading.held() == []
    assert moments[0] <= 8
    assert lasted(trading, begun) < 15


def test_a_refused_closing_is_repeated_also_when_the_books_are_out_of_reach_by_then(make, monkeypatch):
    """On this account an order without an answer would have to wait for a minute. This one was refused."""
    rig, sent = netting(make), []
    send = rig.api.order_send

    def refused(order):
        sent.append(order)
        if len(sent) == 1:
            rig.api.script(retcode=10021)
            busy_for(rig, monkeypatch, 60, reading=True)
        return send(order)

    rig.api.order_send = refused
    end(rig)
    assert rig.held() == []
    assert len(sent) == 2


def test_a_farewell_that_waits_for_an_order_beside_a_busy_database_is_over_in_time(make, monkeypatch):
    rig = gold_and_a_doubt(make)
    begun = rig.clock.now()
    busy_for(rig, monkeypatch, 60)
    stop_or_fail(rig, "a mistake")
    assert rig.held() == []
    assert lasted(rig, begun) < 15


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_an_order_beside_a_busy_database_is_known_to_the_next_process(make, monkeypatch, way):
    """It was sent without the books on a netting account, and the broker carries it out much later."""
    rig = netting(make)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(30)
    rig.api.script(retcode=10012, fills_after=40)
    busy_for(rig, monkeypatch, 7)
    stop_or_fail(rig, way)
    heal(rig)
    (rig.ctx.state_dir / "KILL").touch()
    rig.start()
    rig.wait(120)
    assert rig.held() == []
    assert len(rig.api.sent) == 2


@pytest.fixture
def unwritten(make, monkeypatch) -> Rig:
    """A closing order has left on a netting account, and the database was too busy to take a note of it.

    The broker carries it out after forty seconds, and here only the desk itself can know that.
    """
    rig = netting(make)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(30)
    rig.api.script(retcode=10012, fills_after=40)
    rig.db.set_control("kill", "on", actor="panel", now=rig.clock.now(), reason="boje sie")
    positions = rig.api.positions_get

    def busy(**more):
        rig.api.positions_get = positions
        busy_for(rig, monkeypatch, 16)
        return positions(**more)

    rig.api.positions_get = busy
    rig.wait(1)
    assert (len(rig.api.sent), rig.trade["state"]) == (2, "OPEN")
    monkeypatch.setattr(Mt5Broker, "_target", lambda *_: None)
    return rig


def test_who_leaves_does_not_double_an_order_that_is_not_in_the_books_yet(unwritten):
    """Now the time of the server is known again, so that they are used."""
    heal(unwritten)
    unwritten.trader.leave()
    unwritten.clock.advance(seconds=60)
    unwritten.api.positions_get()
    assert unwritten.held() == []
    assert len(unwritten.api.sent) == 2


def test_who_leaves_without_a_connection_tells_the_next_process_of_an_order(unwritten):
    unwritten.api.disconnect()
    unwritten.trader.leave()
    unwritten.api.reconnect()
    heal(unwritten)
    unwritten.start()
    unwritten.wait(120)
    assert unwritten.held() == []
    assert len(unwritten.api.sent) == 2


def test_an_old_answer_that_waits_for_the_database_holds_up_no_closing(timeless, monkeypatch):
    send, refused = timeless.api.order_send, []

    def refuse(order):
        refused.append(order)
        busy_for(timeless, monkeypatch, 90)
        timeless.api.script(retcode=10021)
        return send(order)

    timeless.api.order_send = refuse
    timeless.db.set_control("kill", "on", actor="panel", now=timeless.clock.now(), reason="boje sie")
    while not refused:
        timeless.clock.sleep(1)
        timeless.trader.step()
    assert timeless.held() == ["XAUUSD"]
    timeless.api.order_send = send
    moments = closed_after(timeless, timeless.clock.now())
    end(timeless)
    assert timeless.held() == []
    assert moments[0] <= 2


@pytest.mark.parametrize("filled", ["meanwhile", "later"])
def test_who_leaves_without_the_time_minds_an_order_without_an_answer(make, filled):
    """The broker may still carry it out, and then nobody is there any more."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012, fills_after=30 if filled == "meanwhile" else 90)
    rig.wait(3)
    assert rig.trade["state"] == "UNKNOWN"
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(20)
    rig.trader.leave()
    last = rig.said("info")[-1]
    if filled == "meanwhile":
        assert len(rig.api.sent) == 2
        assert rig.held() == []
    else:
        assert rig.alarms()[-1] == last
        assert "moze jeszcze otworzyc pozycje: XAUUSD" in last


def gold_and_a_doubt(make, **more) -> Rig:
    """Gold is open, and the order for the euro has had no answer."""
    rig = make()
    rig.study(
        trial(Wish(at="10:00", hold="17:30"), name="a"),
        trial(Wish(at="10:15", stop=0.002, hold="17:30"), name="b", market="EURUSD"),
    )
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=15))
    assert rig.held() == ["XAUUSD"]
    rig.api.script(retcode=10012, **more)
    rig.wait(10)
    assert [r["state"] for r in rig.trades()] == ["OPEN", "UNKNOWN"]
    return rig


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_an_order_without_an_answer_is_minded_also_beside_a_position(make, way):
    """The broker carries it out while the gold is closed or some seconds later."""
    rig = gold_and_a_doubt(make, fills_after=16)
    a_wrong_clock(rig)
    rig.api.kill()
    stop_or_fail(rig, way)
    rig.clock.advance(seconds=30)
    rig.api.positions_get()
    assert rig.held() == []


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_what_was_closed_without_the_books_is_noted_beside_an_order_without_an_answer(make, way):
    """Otherwise the supervisor would call the gold open, which the books learn only at the next start."""
    rig = gold_and_a_doubt(make)
    if way == "leaving":
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(3)
        rig.trader.leave()
    else:
        rig.trader.abandon(RuntimeError("proba"))
    assert rig.held() == []
    text = "nic nie jest otwarte, ale zlecenie bez odpowiedzi moze jeszcze otworzyc pozycje: EURUSD"
    assert rig.alarms()[-1].endswith(text)
    [note] = rig.db.events(ref=board.CLOSED)
    assert note.payload["trades"] == [rig.trades()[0]["id"]]


@pytest.mark.parametrize("filled", ["never", "meanwhile", "later"])
def test_who_leaves_does_not_call_an_order_without_an_answer_a_position(make, filled):
    """The owner would look for it in the terminal in vain, or would not look for it when it comes."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    late = {"never": {}, "meanwhile": {"fills_after": 8}, "later": {"fills_after": 90}}[filled]
    rig.api.script(retcode=10012, **late)
    rig.wait(3)
    assert rig.trade["state"] == "UNKNOWN"
    rig.trader.leave()
    last = rig.said("info")[-1]
    if filled == "meanwhile":
        assert last == "trader zatrzymany, nic nie jest otwarte"
        assert rig.held() == []
    else:
        text = "nic nie jest otwarte, ale zlecenie bez odpowiedzi moze jeszcze otworzyc pozycje: XAUUSD"
        assert rig.alarms()[-1] == last == f"trader zatrzymany, {text}"


@pytest.mark.parametrize("way", ["leaving", "leaving without the time", "a mistake"])
def test_who_leaves_tells_a_position_from_an_order_without_an_answer(make, way):
    """One is open and the broker refuses to close it, the other one was asked for and has no answer."""
    rig = gold_and_a_doubt(make)
    if way == "leaving without the time":
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(3)
    for _ in range(30):
        rig.api.script(retcode=10018)
    if way == "a mistake":
        rig.trader.abandon(RuntimeError("proba"))
    else:
        rig.trader.leave()
    last, doubt = rig.alarms()[-1], "zlecenie bez odpowiedzi moze jeszcze otworzyc pozycje: EURUSD"
    assert last.endswith(f"; {doubt}")
    if way == "leaving":
        assert last == f"trader zatrzymany, a pozycje zostaly otwarte: XAUUSD; {doubt}"
    else:
        assert "NIE UDALO SIE zamknac pozycji: XAUUSD" in last
        assert board.closed(rig.db) == set()


@pytest.mark.parametrize("state", ["only a doubt", "gold as well"])
def test_who_gives_up_without_a_connection_tells_them_apart_too(make, state):
    """Nobody can say whether the order has opened something, and the books know no position of it."""
    if state == "gold as well":
        rig = gold_and_a_doubt(make)
    else:
        rig = make()
        rig.study(trial(Wish(at="10:00")))
        rig.demo()
        rig.start()
        rig.until(T)
        rig.api.script(retcode=10012)
        rig.wait(3)
    rig.api.disconnect()
    rig.trader.abandon(RuntimeError("proba"))
    last, why = rig.alarms()[-1], "(terminal nie ma polaczenia z serwerem brokera)"
    if state == "gold as well":
        assert f"NIE UDALO SIE zamknac pozycji: XAUUSD {why}" in last
        assert last.endswith("; zlecenie bez odpowiedzi moglo otworzyc pozycje: EURUSD")
    else:
        assert "NIE UDALO SIE" not in last
        assert last.endswith(f"; zlecenie bez odpowiedzi moglo otworzyc pozycje: XAUUSD {why}")


@pytest.mark.parametrize("doubt", [False, True], ids=["only gold", "a doubt as well"])
def test_a_lost_connection_does_not_open_again_what_was_closed(make, doubt):
    """It was closed without the time of the server, so that the books still call it open."""
    if doubt:
        rig = gold_and_a_doubt(make)
    else:
        rig = make()
        rig.study(trial(Wish(at="10:00")))
        rig.demo()
        rig.start()
        rig.until(T + timedelta(minutes=5))
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(5)
    (rig.ctx.state_dir / "KILL").touch()
    rig.wait(20)
    assert (rig.held(), rig.trades()[0]["state"]) == ([], "CLOSING")
    rig.api.disconnect()
    rig.wait(1000, every=2)
    [link] = [m for m in rig.alarms() if "nie ma polaczenia" in m]
    assert "Otwarte pozycje" not in link
    assert ("Zlecenie bez odpowiedzi moglo otworzyc pozycje: EURUSD" in link) is doubt


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_the_last_words_know_what_was_closed_without_the_books(timeless, way):
    """The switch has closed it. Then the connection breaks, and the books still call it open."""
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(30)
    assert (timeless.held(), timeless.trade["state"]) == ([], "CLOSING")
    timeless.api.disconnect()
    timeless.wait(5)
    stop_or_fail(timeless, way)
    last = timeless.db.events(limit=1)[0]
    assert last.payload["message"].endswith("nic nie jest otwarte")
    assert (last.ref, last.payload["trades"]) == (board.CLOSED, [timeless.trade["id"]])


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_what_the_process_before_has_closed_is_not_called_open(timeless, way):
    """It ended by a mistake and closed everything. The next one has no connection from its start on."""
    timeless.trader.abandon(RuntimeError("proba"))
    assert (timeless.held(), timeless.trade["state"]) == ([], "CLOSING")
    timeless.api.disconnect()
    timeless.start()
    timeless.wait(1000, every=2)
    [link] = [m for m in timeless.alarms() if "nie ma polaczenia" in m]
    assert "Otwarte pozycje" not in link
    stop_or_fail(timeless, way)
    last = timeless.db.events(limit=1)[0]
    assert last.payload["message"].endswith("nic nie jest otwarte")
    assert last.payload["trades"] == [timeless.trade["id"]]


def test_a_position_that_was_called_closed_too_early_is_open_again(rig):
    """The terminal had just come back and showed no positions when the process before ended."""
    rig.until(T + timedelta(minutes=5))
    positions, rig.api.positions_get = rig.api.positions_get, lambda **_: ()
    rig.trader.abandon(RuntimeError("proba"))
    assert board.closed(rig.db) == {rig.trade["id"]}
    rig.api.positions_get = positions
    rig.start()
    rig.wait(10)
    assert (rig.held(), rig.trade["state"]) == (["XAUUSD"], "OPEN")
    assert board.closed(rig.db) == set()
    rig.api.disconnect()
    rig.trader.leave()
    assert "a pozycje zostaly otwarte: XAUUSD" in rig.alarms()[-1]


def test_only_what_is_shown_again_leaves_the_note(two):
    """The other one is really closed, whatever the books say of it."""
    trades = {row["symbol"]: row["id"] for row in two.trades()}
    positions, two.api.positions_get = two.api.positions_get, lambda **_: ()
    two.trader.abandon(RuntimeError("proba"))
    assert board.closed(two.db) == set(trades.values())
    two.api.positions_get = lambda **which: tuple(p for p in positions(**which) if p.symbol == "EURUSD")
    two.start()
    two.wait(10)
    assert board.closed(two.db) == {trades["XAUUSD"]}


@pytest.mark.parametrize("known", [True, False], ids=["the time is known", "no time"])
@pytest.mark.parametrize("way", ["the switch", "leaving", "a mistake"])
def test_a_position_that_was_called_closed_too_early_and_does_not_close_is_called_open(rig, way, known):
    """Now the broker shows it and refuses to close it. The supervisor believes the last note."""
    rig.until(T + timedelta(minutes=5))
    positions, rig.api.positions_get = rig.api.positions_get, lambda **_: ()
    rig.trader.abandon(RuntimeError("proba"))
    assert board.closed(rig.db) == {rig.trade["id"]}
    rig.api.positions_get = positions
    if not known:
        a_wrong_clock(rig)
        rig.api.kill()
    rig.trader = Trader(rig.ctx, rig.market())  # it has not looked around yet
    for _ in range(40):
        rig.api.script(retcode=10018)
    if way == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
        rig.wait(5)
    else:
        stop_or_fail(rig, way)
        assert "XAUUSD" in rig.alarms()[-1]
    assert rig.held() == ["XAUUSD"]
    assert board.closed(rig.db) == set()


def test_the_end_of_a_long_error_reaches_the_phone_too(rig):
    """A message is cut there, and how the positions have ended stands behind the error."""
    rig.until(T + timedelta(minutes=5))
    rig.trader.abandon(RuntimeError("x" * 5000))
    [text] = rig.alarms()
    assert text.index("nic nie jest otwarte") < 1000
    assert "x" * 5000 in rig.db.events(limit=1)[0].payload["traceback"]


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
def test_beside_an_open_position_that_the_books_do_not_know_nothing_is_noted_as_closed(timeless, way):
    """The supervisor knows only the books. It would say after the trader that everything is closed."""
    foreign(timeless, "EURUSD")
    timeless.api._open[-1].magic = timeless.ctx.settings.broker.magic
    send = timeless.api.order_send

    def refused(order):
        if order["symbol"] == "EURUSD":
            timeless.api.script(retcode=10018)
        return send(order)

    timeless.api.order_send = refused
    stop_or_fail(timeless, way)
    assert timeless.held() == ["EURUSD"]
    assert "NIE UDALO SIE zamknac pozycji: EURUSD" in timeless.alarms()[-1]
    assert board.closed(timeless.db) == set()


@pytest.mark.parametrize("closes", [True, False])
def test_the_last_words_name_the_markets_that_may_be_open_apart(make, closes):
    """By them the messenger tells old trouble from new trouble."""
    rig = gold_and_a_doubt(make)
    for _ in range(0 if closes else 40):
        rig.api.script(retcode=10018)
    rig.trader.abandon(RuntimeError("proba"))
    last = rig.db.events(limit=1)[0]
    assert last.payload["open"] == (["EURUSD"] if closes else ["EURUSD", "XAUUSD"])


@pytest.mark.parametrize("way", ["leaving without the time", "a mistake"])
def test_the_note_names_what_is_closed_also_beside_what_is_not(make, way):
    """The supervisor counts what is open by it, and its words must agree with these."""
    rig = make()
    rig.study(
        trial(Wish(at="10:00", hold="17:30"), name="a"),
        trial(Wish(at="10:15", stop=0.002, hold="17:30"), name="b", market="EURUSD"),
    )
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=16))
    assert sorted(rig.held()) == ["EURUSD", "XAUUSD"]
    if way == "leaving without the time":
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(3)
    send = rig.api.order_send

    def refused(order):
        if order["symbol"] == "XAUUSD":
            rig.api.script(retcode=10018)
        return send(order)

    rig.api.order_send = refused
    if way == "a mistake":
        rig.trader.abandon(RuntimeError("proba"))
    else:
        rig.trader.leave()
    assert rig.held() == ["XAUUSD"]
    assert "NIE UDALO SIE zamknac pozycji: XAUUSD" in rig.alarms()[-1]
    [euro] = [row["id"] for row in rig.trades() if row["symbol"] == "EURUSD"]
    assert board.closed(rig.db) == {euro}


def test_an_order_without_an_answer_is_no_position_that_does_not_close(make):
    """The switch is on, nobody knows the time of the server, and the terminal lists no positions."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012)
    rig.wait(3)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(5)
    rig.api.broken["positions_get"] = -1
    (rig.ctx.state_dir / "KILL").touch()
    rig.wait(900, every=2)
    assert "Zlecenie bez odpowiedzi moglo otworzyc pozycje: XAUUSD" in rig.alarms()[-1]
    assert not any("nie jest jeszcze zamknieta" in text for text in rig.alarms())


def test_a_position_that_is_closed_does_not_ring_when_the_list_fails_later(timeless):
    """The books do not know yet that it is closed."""
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(30)
    assert (timeless.held(), timeless.trade["state"]) == ([], "CLOSING")
    timeless.api.broken["positions_get"] = -1
    timeless.wait(300, every=5)
    assert not any("nie jest jeszcze zamknieta" in text for text in timeless.alarms())


def test_a_position_that_does_not_close_is_told_although_every_second_list_is_lacking(make):
    """The books know only an order without an answer. It has opened the position a moment later."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012, fills_after=10)
    rig.wait(3)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(30)
    assert (rig.held(), rig.trade["state"]) == (["XAUUSD"], "UNKNOWN")
    for _ in range(20):
        rig.api.script(retcode=10018)
    (rig.ctx.state_dir / "KILL").touch()
    for _ in range(60):
        rig.wait(1)
        rig.api.broken["positions_get"] = -1
        rig.wait(1)
        rig.api.broken.clear()
    assert any("nie jest jeszcze zamknieta" in text for text in rig.alarms())


def test_without_a_connection_an_order_without_an_answer_is_not_called_a_position(make):
    """Whether it has opened one is what nobody can know now."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012)
    rig.wait(3)
    rig.api.disconnect()
    rig.wait(150)
    [link] = [m for m in rig.alarms() if "nie ma polaczenia" in m]
    assert "Otwarte pozycje" not in link
    assert "Zlecenie bez odpowiedzi moglo otworzyc pozycje: XAUUSD" in link
    rig.trader.leave()
    why = "terminal nie ma polaczenia z serwerem brokera"
    text = f"trader zatrzymany, zlecenie bez odpowiedzi moglo otworzyc pozycje: XAUUSD ({why})"
    assert rig.alarms()[-1] == text


def test_an_order_without_an_answer_has_its_time_also_without_the_time_of_the_server(make):
    """It was carried out, and the books do not know the ticket of its position yet."""
    rig = make()
    rig.study(trial(Wish(at="10:00", hold="10:30")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.api.script(retcode=10012, fills_after=20)
    rig.wait(3)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(60)
    assert (rig.trade["state"], rig.held()) == ("UNKNOWN", ["XAUUSD"])
    rig.until(T + timedelta(minutes=32), every=5)
    assert rig.held() == []


def test_a_closing_that_had_begun_goes_on_without_the_time(make):
    """The strategy has told the trade to leave, the broker refused once, and then the terminal died."""
    rig = make()
    rig.study(trial(Wish(at="10:00", leave="10:15")))
    rig.demo()
    rig.start()
    rig.until(at("10:14"))
    rig.api.script(retcode=10021)
    while rig.trade["state"] != "CLOSING":
        rig.wait(1)
    a_wrong_clock(rig)
    rig.api.kill()
    rig.wait(60)
    assert rig.held() == []
    heal(rig)
    rig.wait(90)
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "SIGNAL")


def test_who_leaves_without_the_time_of_the_server_leaves_nothing_open(timeless):
    begun = timeless.clock.now()
    timeless.trader.leave()
    assert timeless.held() == []
    assert timeless.clock.now() - begun <= timedelta(seconds=12)
    assert "nic nie jest otwarte" in timeless.said("info")[-1]
    assert timeless.alarms() == []
    [note] = timeless.db.events(ref=board.CLOSED)  # the books do not know it before the next start
    assert note.payload["trades"] == [timeless.trade["id"]]


@pytest.mark.parametrize("why", ["no time", "no terminal"])
def test_a_simulated_trade_that_stays_open_is_no_alarm(make, why):
    """Nobody can close it in the terminal, and it goes on with the next start."""
    rig = dry(make, {})
    rig.until(T + timedelta(minutes=5))
    assert rig.trade["state"] == "OPEN"
    a_wrong_clock(rig)
    rig.api.kill()
    if why == "no terminal":
        rig.api.start_error = -10003
    rig.wait(60)
    rig.trader.leave()
    assert rig.said("info")[-1] == "trader zatrzymany, w symulacji zostaje otwarte: XAUUSD"
    assert rig.alarms() == []


def test_a_new_process_that_never_learned_the_time_knows_the_open_simulated_trade(make):
    rig = dry(make, {})
    rig.until(T + timedelta(minutes=5))
    a_wrong_clock(rig)
    rig.api.kill()
    rig.start()
    rig.trader.leave()
    assert rig.said("info")[-1] == "trader zatrzymany, w symulacji zostaje otwarte: XAUUSD"


def test_the_owner_hears_of_it_when_nothing_can_be_closed_on_leaving(timeless):
    timeless.api.terminal["trade_allowed"] = False
    timeless.trader.leave()
    [alarm] = timeless.alarms()
    assert "NIE UDALO SIE" in alarm
    assert "XAUUSD" in alarm


def test_a_halt_closes_everything(rig):
    rig.until(T + timedelta(minutes=5))
    book = RiskBook(rig.db, RiskLimits(), Mode.DEMO)
    book.halt("nierozpoznana odpowiedz brokera", now=rig.clock.now())
    rig.wait(2)
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "KILL"
    assert not rig.view(board.GateView).open


def test_a_day_that_has_lost_too_much_is_over_until_the_next(make):
    rig = make()
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    rig.api.account["balance"] -= 10.5  # more than one percent, however it was lost
    rig.wait(2)
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "KILL"
    [note] = [e for e in rig.db.events(kind="risk") if e.ref.startswith("phone:")]
    assert "limit" in note.payload["message"]
    assert "limit" in " ".join(rig.view(board.GateView).blocked_by)
    rig.until(T + timedelta(hours=2), every=300)
    assert rig.held() == []
    assert len([e for e in rig.db.events(kind="risk") if e.ref.startswith("phone:")]) == 1
    rig.until(at("03:00", day=12), every=900)
    rig.until(at("03:16", day=12))
    assert rig.held() == ["XAUUSD"]
    assert rig.view(board.GateView).blocked_by == []


def test_a_lost_day_does_not_open_again_when_the_price_comes_back(make):
    """The limit is touched by an open loss, the closing gets a requote, and the market turns."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN, stop=20.0)))
    rig.demo()
    rig.start()
    rig.api.account["balance"] -= 7.5
    rig.api.commission = 1.0  # with it the loss gets past the limit, which is counted without costs
    rig.until(T + timedelta(minutes=2), every=1)
    [position] = rig.api._open
    rig.api.script(retcode=10004)
    rig.api.price("XAUUSD", round(position.sl + 0.01, 2))
    rig.wait(1)
    rig.api.price("XAUUSD", 3609.0)
    rig.wait(20)
    assert rig.held() == []
    assert rig.api.account["balance"] > 992.5  # so the next trade would fit the limit of the day
    rig.until(at("14:50"))
    assert len(rig.trades()) == 1
    assert "strata dnia" in " ".join(rig.view(board.GateView).blocked_by)
    assert {tuple(reasons(d)) for d in rig.decisions()[1:]} == {("day",)}


@pytest.mark.parametrize("lag", [0.0, 0.05, 1.2, 5.0])
@pytest.mark.parametrize("end", ["by the desk", "at the target"])
def test_a_profit_is_no_payment(make, end, lag):
    """The terminal knows the new balance a moment before it knows that the trade has ended. Counted as a
    payment, every profit would raise the peak twice, until the desk stops for a loss that nobody has had."""
    rig = make()
    rig.study(trial(Wish(at="10:00", leave="11:00", target=10.0)))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.wait(5)
    assert rig.held() == ["XAUUSD"]
    rig.api.lag = lag
    if end == "by the desk":
        rig.api.price("XAUUSD", 3605.0)
        rig.until(at("11:00"), every=30)
    else:
        rig.api.price("XAUUSD", 3612.0)
    rig.wait(90)
    [trade] = rig.trades()
    assert trade["exit_reason"] == ("SIGNAL" if end == "by the desk" else "TARGET")
    risk, account = rig.view(board.RiskView), rig.view(board.AccountView)
    assert account.equity == pytest.approx(1000 + trade["net"])
    assert trade["net"] > 1
    assert (risk.day_start, risk.peak) == (1000.0, account.equity)
    assert not [text for text in rig.said("info") if "przybylo" in text]


@pytest.mark.parametrize("wish", [{"leave": "11:00"}, {"hold": "11:00"}, {"target": 10.0}])
def test_a_profit_is_no_payment_as_long_as_the_books_are_in_doubt(make, wish):
    """However long that takes: the calm minute counts only while books and broker agree."""
    rig = make()
    rig.study(trial(Wish(at="10:00", **wish)))
    rig.demo()
    rig.start()
    rig.until(at("10:30"))
    if "target" in wish:  # reached at the broker, while the terminal does not say what is open
        rig.api.broken["positions_get"] = -1
        rig.api.price("XAUUSD", 3612.0)
        rig.until(at("11:03"))
        rig.api.broken.clear()
    else:  # closed by the desk, and shown as open for minutes
        rig.api.price("XAUUSD", 3605.0)
        rig.api.lag = 200.0
        rig.until(at("11:03"))
    assert not [text for text in rig.said("info") if "przybylo" in text]
    rig.wait(180)
    [trade] = rig.trades()
    assert trade["state"] == "CLOSED"
    risk = rig.view(board.RiskView)
    assert (risk.day_start, risk.peak) == (1000.0, rig.view(board.AccountView).equity)


def test_the_profit_of_half_a_position_closed_by_hand_is_no_payment(make):
    """The books still hold all of it, so they do not agree with the broker."""
    rig = make()
    rig.study(trial(Wish(at="10:00", leave="11:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.wait(5)
    [position] = rig.api.positions_get()
    rig.api.price("XAUUSD", 3615.0)
    half = {"symbol": "XAUUSD", "volume": position.volume / 2, "position": position.ticket}
    order = {"action": 1, "type": 1, "type_filling": 0, "magic": 0, "comment": "", "sl": 0.0}
    assert rig.api.order_send(half | order).retcode == 10009
    rig.wait(90)
    risk, account = rig.view(board.RiskView), rig.view(board.AccountView)
    assert account.balance > 1003
    assert risk.day_start == 1000.0
    assert risk.peak == pytest.approx(account.balance)  # nobody has explained the money of that half yet
    rig.until(at("11:00"), every=30)
    rig.wait(90)
    risk, account = rig.view(board.RiskView), rig.view(board.AccountView)
    assert rig.trade["net"] == pytest.approx(account.balance - 1000)
    assert (risk.day_start, risk.peak) == (1000.0, account.equity)
    assert not [text for text in rig.said("info") if "przybylo" in text]


def test_a_payment_hides_no_loss_while_half_a_position_lives(make):
    """As long as the books do not agree with the broker, nobody can say whose money it is."""
    rig = make()
    rig.study(trial(Wish(at="10:00", hold="15:00")))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.wait(5)
    [position] = rig.api.positions_get()
    half = {"symbol": "XAUUSD", "volume": position.volume / 2, "position": position.ticket}
    order = {"action": 1, "type": 1, "type_filling": 0, "magic": 0, "comment": "", "sl": 0.0}
    assert rig.api.order_send(half | order).retcode == 10009
    rig.wait(60)
    rig.api.account["balance"] += 100
    rig.wait(60)
    intent(rig.db, rig.clock.now(), net=-60.0, mode="DEMO", strategy_id="x", symbol="DE40")
    rig.api.account["balance"] -= 60
    rig.wait(5 * 60, every=5)
    assert rig.held() == []
    [alarm] = rig.alarms()
    assert "obsuniecie" in alarm
    assert any("strata dnia" in text for text in rig.said("warning"))


def busy_for(rig: Rig, monkeypatch, seconds: float, *, reading: bool = False) -> None:
    """Another process holds the database, and everybody waits for it as long as the settings say.

    `reading` has to wait only while that one writes to the disk what it has changed.
    """
    over = rig.clock.now() + timedelta(seconds=seconds)

    def after(whole):
        def ask(self, *args, **more):
            if (left := (over - rig.clock.now()).total_seconds()) > 0:
                rig.clock.advance(seconds=min(left, self.patience))
                if left > self.patience:
                    raise sqlite3.OperationalError("database is locked")
            return whole(self, *args, **more)

        return ask

    for name in ("write", "query", "one") if reading else ("write",):
        monkeypatch.setattr(Database, name, after(getattr(Database, name)))


@pytest.mark.parametrize("fills", [0, 60], ids=["at once", "later"])
def test_the_simulation_does_not_begin_while_an_order_has_no_answer(make, fills):
    """The terminal dies in the middle of an entry, and the owner goes back to the simulation meanwhile."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T - timedelta(seconds=1))
    send = rig.api.order_send

    def dying(order):
        rig.api.order_send = send
        rig.api.script(error=-10005, fills_after=fills)
        answer = send(order)
        rig.api.start_error = -10003
        rig.api.kill()
        return answer

    rig.api.order_send = dying
    rig.wait(20)
    assert [row["state"] for row in rig.trades()] == ["UNKNOWN"]
    switches.set_mode(rig.db, Mode.DRY_RUN, actor="cli", now=rig.clock.now(), reason="koniec")
    rig.api.start_error = None
    rig.wait(300)
    assert rig.held() == []
    assert rig.trades()[0]["state"] == "CLOSED"
    assert rig.view(board.GateView).mode == "DRY_RUN"


@pytest.mark.parametrize("trouble", ["a slow answer", "a busy database"])
def test_a_profit_is_no_payment_when_nobody_looks_right_after_it(make, monkeypatch, trouble):
    """The balance has it and the lists not yet. Then more than a minute goes by before the next look."""
    rig = make()
    rig.study(trial(Wish(at="10:00", target=10.0)))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.wait(118)  # the next look begins a minute, so it has to write before it compares
    rig.api.lag = 3.0
    if trouble == "a slow answer":
        whole, compare = rig.api.symbol_info_tick, rig.trader._compare

        def slow(*args):
            rig.api.symbol_info_tick = whole
            rig.clock.advance(seconds=70)
            return whole(*args)

        def compared(books):
            compare(books)
            rig.trader._compare, rig.api.symbol_info_tick = compare, slow

        rig.trader._compare = compared
    rig.api.price("XAUUSD", 3612.0)
    rig.trader.step()
    rig.clock.advance(seconds=1)
    if trouble == "a busy database":
        busy_for(rig, monkeypatch, 70)
    rig.wait(240)
    assert rig.trade["exit_reason"] == "TARGET"
    risk, account = rig.view(board.RiskView), rig.view(board.AccountView)
    assert (risk.day_start, risk.peak) == (1000.0, account.equity)
    assert not [text for text in rig.said("info") if "przybylo" in text]


@pytest.mark.parametrize("trouble", ["no server", "no answer"])
def test_a_profit_is_no_payment_when_the_connection_breaks_right_after_it(make, trouble):
    """The balance has it, the lists not yet, and then nobody can compare them for two minutes."""
    rig = make()
    rig.study(trial(Wish(at="10:00", target=10.0)))
    rig.demo()
    rig.start()
    rig.until(T)
    rig.wait(60)
    rig.api.lag = 3.0
    rig.api.price("XAUUSD", 3612.0)
    rig.trader.step()
    rig.clock.advance(seconds=1)
    if trouble == "no server":
        rig.api.disconnect()
    else:
        rig.api.broken["account_info"] = -10005
    rig.wait(120)
    rig.api.reconnect()
    rig.api.broken.clear()
    rig.wait(150)
    [trade] = rig.trades()
    assert trade["exit_reason"] == "TARGET"
    risk, account = rig.view(board.RiskView), rig.view(board.AccountView)
    assert (risk.day_start, risk.peak) == (1000.0, account.equity)
    assert not [text for text in rig.said("info") if "przybylo" in text]


def test_a_payment_is_recognised_beside_a_slow_terminal(make):
    """Every question takes a second there, and one look a quarter of a minute."""
    rig = make()
    rig.study(trial(Wish(at="11:30", hold="12:00")))
    rig.demo()
    rig.start()
    rig.wait(30)

    def slow(answer):
        def ask(*args, **more):
            rig.clock.advance(seconds=1)
            return answer(*args, **more)

        return ask

    for name in ("terminal_info", "account_info", "symbol_info", "symbol_info_tick", "positions_get"):
        setattr(rig.api, name, slow(getattr(rig.api, name)))
    rig.wait(30)
    rig.api.account["balance"] += 500
    rig.wait(120)
    assert [text for text in rig.said("info", "risk") if "przybylo 500.00" in text]


def test_a_deposit_is_not_there_to_be_lost_on_the_same_day(make):
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    rig.start()
    lose(rig, OFTEN.split()[:2])
    rig.api.account["balance"] += 1000
    rig.wait(61)
    lose(rig, OFTEN.split()[2:])
    lost = -sum(t["net"] for t in rig.trades())
    assert 15 < lost <= 20  # one percent of 2000
    assert "daily_loss" in reasons(rig.decisions()[-1])
    assert any("przybylo 1000.00" in text for text in rig.said("info"))


@pytest.mark.parametrize("balance", [900.0, 985.0, 10_000.0])
def test_a_new_demo_account_starts_with_its_own_limits(make, balance):
    """The old one has expired, and its number in desk.toml has been replaced."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.api.account.update(login=7_000_001, balance=balance)
    chosen = rig.ctx.settings.model_copy(update={"broker": BrokerSettings(login=7_000_001, server=SERVER)})
    rig.ctx = replace(rig.ctx, settings=chosen)
    rig.demo()  # orders are allowed on one account, so they have to be allowed again
    rig.start()
    risk = rig.view(board.RiskView)
    assert (risk.day_start, risk.peak) == (balance, balance)
    rig.until(T + timedelta(minutes=2), every=5)
    assert len(rig.held()) == 1
    [message] = rig.said("info", kind="risk")
    assert "inny rachunek" in message


def test_the_last_step_before_the_drawdown_limit_asks_a_person(make):
    """A trade more could cross the limit, so none is made. Without a halt nobody would ever hear of it."""
    rig = make()
    rig.api.symbols["XAUUSD"]["trade_contract_size"] = 0.1
    rig.study(trial(Wish(at="10:00 11:00")))
    rig.demo()
    rig.start()
    owes(rig, 950.4, peak=1000.0)
    rig.until(T + timedelta(minutes=2), every=1)
    assert rig.trades() == []
    [alarm] = rig.alarms()
    assert "obsuniecie" in alarm
    assert "nie miesci" in alarm
    assert not rig.view(board.GateView).open
    riskbook.resume(rig.db, Mode.DEMO, actor="wlasciciel", now=rig.clock.now(), reason="gram dalej")
    rig.until(at("11:02"), every=5)
    assert len(rig.held()) == 1


@pytest.mark.parametrize("busy", ["halt", "gate"])
def test_the_owner_hears_of_it_also_when_the_first_note_about_it_fails(make, monkeypatch, busy_at, busy):
    rig = make()
    rig.api.symbols["XAUUSD"]["trade_contract_size"] = 0.1
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    owes(rig, 950.4, peak=1000.0)
    if busy == "gate":
        lost = busy_at('"checks"')
    else:
        halt, lost = RiskBook.halt, []

        def once(self, *args, **more):
            if not lost:
                lost.append("halt")
                raise sqlite3.OperationalError("database is locked")
            halt(self, *args, **more)

        monkeypatch.setattr(RiskBook, "halt", once)
    rig.until(T + timedelta(minutes=2), every=1)
    assert lost
    assert len(rig.alarms()) == 1
    assert "drawdown" in reasons(rig.decisions()[0])


def test_an_open_trade_may_still_win_it_back(make):
    rig = make()
    rig.api.symbols["XAUUSD"]["trade_contract_size"] = 0.1
    euro = trial(Wish(at="10:00", stop=0.0011), name="z", market="EURUSD")
    rig.study(trial(Wish(at="10:00"), name="a"), euro)
    rig.demo()
    rig.start()
    owes(rig, 951.5, peak=1000.0)
    rig.until(T + timedelta(minutes=2), every=1)
    assert rig.held() == ["XAUUSD"]
    assert reasons(rig.decisions()[-1]) == ["drawdown"]
    assert rig.alarms() == []


def test_going_back_to_a_dry_run_closes_what_is_open_at_the_broker(make):
    rig = make()
    rig.api.history("XAUUSD", still())
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    now = rig.clock.now()
    switches.set_mode(rig.db, Mode.DRY_RUN, actor="wlasciciel", now=now, reason="dosc")
    rig.wait(3)
    assert rig.held() == []
    assert (rig.trade["mode"], rig.trade["state"]) == ("DEMO", "CLOSED")
    sent = len(rig.api.sent)
    rig.until(T + timedelta(minutes=16))
    assert [t["mode"] for t in rig.trades()] == ["DEMO", "DRY_RUN"]
    assert len(rig.api.sent) == sent


def test_a_mode_changed_while_the_desk_was_off_is_cleaned_up_first(rig):
    rig.until(T + timedelta(minutes=5))
    now = rig.clock.now()
    switches.set_mode(rig.db, Mode.DRY_RUN, actor="wlasciciel", now=now, reason="dosc")
    rig.start()
    assert rig.held() == []
    assert rig.trade["state"] == "CLOSED"
    assert rig.view(board.GateView).mode == "DRY_RUN"


# -- restarts and history --------------------------------------------------------------------------


@pytest.mark.parametrize("server", ["there", "not there yet"])
def test_in_a_dry_run_the_owner_hears_of_positions_that_nobody_looks_after(rig, tmp_path, server):
    """The books were replaced by a copy that is older than the change to DEMO."""
    rig.until(T + timedelta(minutes=5))
    rig.db.close()
    (tmp_path / "var" / "desk.db").rename(tmp_path / "var" / "lost.db")
    rig.db = Database(tmp_path / "var" / "desk.db")
    rig.ctx = replace(rig.ctx, db=rig.db)
    if server == "not there yet":  # and until then the terminal shows no positions
        positions = rig.api.positions_get
        rig.api.disconnect()
        rig.api.positions_get = lambda **_: ()
        rig.start()
        rig.api.positions_get = positions
        rig.api.reconnect()
        rig.wait(30)
    else:
        rig.start()
    [alarm] = rig.alarms()
    assert "XAUUSD 0.5" in alarm
    rig.until(T + timedelta(hours=2), every=120)
    assert (len(rig.alarms()), len(rig.api.sent)) == (1, 1)  # told once, and in a dry run nothing is sent


def test_a_position_of_somebody_else_does_not_matter_in_a_dry_run(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.market().connect()
    order = {"action": 1, "symbol": "XAUUSD", "type": 0, "volume": 0.02, "type_filling": 0, "sl": 0.0}
    assert rig.api.order_send(order | {"magic": 7, "comment": ""}).retcode == 10009
    rig.start()
    assert (rig.held(), rig.alarms()) == (["XAUUSD"], [])


def test_a_restart_finds_its_position_again(make):
    rig = make()
    rig.study(trial(Wish()))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    rig.start()
    rig.until(at("15:59"), every=600)
    assert rig.held() == ["XAUUSD"]
    rig.until(at("16:00"))
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "TIME"
    assert rig.alarms() == []


def test_a_position_from_yesterday_goes_at_once(rig):
    rig.until(T + timedelta(minutes=5))
    rig.clock.time = at("20:00")  # the desk was off all afternoon
    rig.start()
    assert rig.held() == []
    assert rig.trade["exit_reason"] in ("TIME", "END_OF_DAY")


def test_positions_are_looked_after_while_the_history_is_being_read(make):
    rig = make()
    rig.study(trial(Wish(at="10:00", memory=300)))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    switches.kill(rig.db, rig.ctx.state_dir, actor="wlasciciel", now=rig.clock.now(), reason="juz")
    rig.trader = Trader(rig.ctx, rig.market())
    rig.trader.step()
    assert rig.held() == []


def test_a_new_day_begins_with_a_new_choice_of_symbols(make):
    """The broker has added a smaller gold contract, and yesterday's choice is not for ever."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=5))
    rig.api.add("GOLDmicro", 3600.0, contract=0.1)
    rig.until(at("16:30"), every=300)
    assert {r.symbol for r in rig.view(board.SymbolsView).rows if r.market == "XAUUSD"} == {"XAUUSD"}
    rig.until(at("18:30"), every=300)
    assert {r.symbol for r in rig.view(board.SymbolsView).rows if r.market == "XAUUSD"} == {"GOLDmicro"}
    rig.until(at("10:01", day=12), every=300)
    assert rig.held() == ["GOLDmicro"]


# -- no connection ---------------------------------------------------------------------------------


def test_without_the_server_nothing_is_decided_and_the_owner_hears_of_open_positions(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.disconnect()
    rig.wait(60)
    assert rig.beat.status == "degraded"
    assert not rig.view(board.TerminalView).connected
    assert not rig.view(board.GateView).open
    assert rig.alarms() == []
    rig.wait(90)
    [alarm] = rig.alarms()
    assert "XAUUSD" in alarm
    rig.wait(300, every=10)
    assert len(rig.alarms()) == 1
    rig.api.reconnect()
    rig.wait(10)
    assert rig.beat.status == "ok"
    [back] = [e for e in rig.db.events(kind="error") if e.ref.startswith("phone:")]
    assert "polaczenie" in back.payload["message"]
    rig.until(at("16:00"))
    assert rig.trade["exit_reason"] == "TIME"


def test_without_positions_the_owner_hears_of_it_later(rig):
    rig.api.disconnect()
    rig.wait(14 * 60, every=10)
    assert rig.alarms() == []
    rig.wait(2 * 60, every=10)
    assert len(rig.alarms()) == 1


def test_at_the_weekend_a_silent_broker_is_no_alarm(rig):
    rig.clock.time = datetime(2026, 11, 14, 12, tzinfo=UTC)  # Saturday
    rig.api.disconnect()
    rig.wait(3600, every=60)
    assert rig.alarms() == []
    assert rig.beat.status == "degraded"


def test_on_christmas_a_silent_broker_wakes_nobody_who_holds_nothing(make):
    """Many of them switch their servers off on a day on which nothing is traded."""
    rig = make()
    rig.clock.time = datetime(2026, 12, 25, 9, tzinfo=UTC)
    rig.start()
    rig.wait(60, every=5)
    rig.api.disconnect()
    rig.wait(3600, every=60)
    assert rig.alarms() == []
    assert rig.beat.status == "degraded"


def test_a_position_that_was_left_over_is_worth_an_alarm_on_christmas_too(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.disconnect()
    rig.clock.time = datetime(2026, 12, 25, 9, tzinfo=UTC)
    rig.wait(180, every=10)
    [alarm] = rig.alarms()
    assert "XAUUSD" in alarm


def test_a_terminal_that_died_is_started_again(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.kill()
    rig.api.start_error = -10003
    calls = 0
    begin = rig.api.initialize

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return begin(*args, **kwargs)

    rig.api.initialize = counted
    rig.wait(7)
    assert calls == 1  # soon, because it may already be back
    rig.wait(53)
    assert 3 <= calls <= 6  # with growing pauses
    assert rig.beat.status == "degraded"
    assert "terminal" in rig.beat.detail
    rig.api.start_error = None
    rig.wait(90)
    assert rig.beat.status == "ok"
    rig.until(at("16:00"))
    assert rig.trade["exit_reason"] == "TIME"


def test_the_desk_starts_without_a_terminal_and_waits_for_it(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.api.start_error = -10003
    rig.start()
    assert rig.beat.status == "degraded"
    assert rig.view(board.GateView).blocked_by
    rig.api.start_error = None
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]


@pytest.fixture
def fast(make) -> Rig:
    """A position is open, and the computer starts again with a clock that is four hours fast."""
    rig: Rig = make()
    rig.study(trial(Wish(at="10:00", hold="16:55")))
    rig.demo()
    rig.start()
    rig.until(at("14:00"), every=600)
    rig.clock.time += timedelta(hours=4)
    rig.api.skew = -timedelta(hours=4)
    rig.trader = Trader(rig.ctx, rig.market())
    return rig


def right(rig: Rig) -> None:
    """The time service has set the clock."""
    rig.clock.time -= timedelta(hours=4)
    rig.api.skew = timedelta(0)


def test_a_clock_that_was_fast_does_not_stretch_the_pause_before_the_next_attempt(fast):
    fast.wait(60)
    assert "zegar" in fast.beat.detail
    right(fast)
    fast.wait(10)
    assert fast.beat.status == "ok"


def test_in_doubt_a_position_goes_too_early_rather_than_too_late(fast):
    """By this clock its time is over, and nobody can say whether the clock is wrong or the quotes are."""
    fast.wait(5)
    assert fast.held() == []
    assert "minal czas pozycji" in fast.said("warning")[-1]
    right(fast)
    fast.wait(90)
    assert fast.trade["state"] == "CLOSED"
    assert len(fast.api.sent) == 2


@pytest.mark.parametrize("wrong", [1, 4])
def test_a_clock_that_was_fast_does_not_silence_the_alarms(fast, wrong):
    """The terminal has been out of reach since the start, and the clock was wrong for the first minutes."""
    collected(fast)
    fast.api.start_error = -10005
    fast.wait(60 * wrong, every=5)
    right(fast)
    fast.wait(3 * 60 + 10, every=5)
    assert len(requests(fast)) == 1
    [alarm] = fast.alarms()
    assert "XAUUSD" in alarm
    fast.wait(3600 + 60, every=20)
    assert len(requests(fast)) == 2


def test_a_clock_that_was_fast_does_not_put_off_a_market(make):
    rig = make()
    rig.study(trial(Wish(at="14:30")), trial(Wish(at="14:30", stop=20.0), market="GRXEUR", name="a"))
    rig.start()
    rig.until(at("11:00"), every=300)
    rig.clock.time += timedelta(hours=4)
    rig.wait(15 * 60, every=30)
    right(rig)
    rig.api.add("GER40", 24000.0, spread=10, digits=1, contract=0.1)
    rig.wait(10)
    assert "rynek GRXEUR ma juz instrument: GER40" in rig.said("info")


def test_a_clock_that_was_fast_does_not_stretch_an_outage_of_the_database(fast, monkeypatch):
    fast.api.start_error = -10005
    broken = sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(fast.db, "_connection", lambda: (_ for _ in ()).throw(broken))
    fast.wait(60)
    right(fast)
    with pytest.raises(sqlite3.OperationalError):
        fast.wait(130)


def mute(rig, code=-10005) -> None:
    """The program runs and nobody gets an answer from it."""
    rig.api.kill()
    rig.api.start_error = code


def collected(rig) -> None:
    """The terminal has worked before: the collector has written down what the broker offers."""
    rig.db.insert("instruments", {"symbol": "GOLD", "hash": "1", "ts": "", "spec": "{}"})


def requests(rig) -> list[str]:
    """What the trader has asked of the supervisor."""
    return [e.payload["message"] for e in reversed(rig.db.events(ref=board.MUTE))]


def test_a_terminal_that_stays_mute_has_to_be_started_anew(rig):
    mute(rig)
    rig.wait(9 * 60, every=10)
    assert requests(rig) == []
    rig.wait(2 * 60, every=10)
    [asked] = requests(rig)
    assert rig.db.events(ref=board.MUTE)[0].severity == "warning"  # the owner is woken later, and only once
    assert "10 min" in asked
    assert "-10005" in asked
    rig.wait(50 * 60, every=10)
    assert len(requests(rig)) == 1
    rig.wait(10 * 60, every=10)
    assert len(requests(rig)) == 2


def test_a_new_trader_does_not_ask_for_the_same_within_the_hour(rig):
    """It has no memory of its own, and every start of the terminal costs the desk a minute or two."""
    collected(rig)
    mute(rig)
    rig.wait(11 * 60, every=10)
    assert len(requests(rig)) == 1
    rig.start()
    rig.wait(45 * 60, every=10)
    assert len(requests(rig)) == 1
    rig.wait(17 * 60, every=10)
    assert len(requests(rig)) == 2


def test_with_an_open_position_there_is_less_patience(rig):
    rig.until(T + timedelta(minutes=5))
    mute(rig, code=-10001)
    rig.wait(2.5 * 60, every=5)
    assert requests(rig) == []
    rig.wait(1.5 * 60, every=5)
    assert len(requests(rig)) == 1


@pytest.mark.parametrize(
    ("function", "code"),
    [("positions_get", -10005), ("terminal_info", -10002), ("account_info", -10005), ("positions_get", -1)],
)
def test_a_terminal_that_lets_the_program_in_and_then_says_nothing_is_mute_too(rig, function, code):
    rig.until(T + timedelta(minutes=5))
    rig.api.broken[function] = code
    rig.wait(2.5 * 60, every=5)
    assert requests(rig) == []
    rig.wait(30 * 60, every=5)
    assert len(requests(rig)) == 1
    rig.api.broken.clear()
    rig.wait(3600, every=30)
    assert rig.beat.status == "ok"
    assert len(requests(rig)) == 1


@pytest.mark.parametrize(
    "words", ["trzeba go uruchomic od nowa", "nie ma polaczenia z brokerem", "polaczenie z brokerem wrocilo"]
)
def test_what_others_have_to_hear_about_the_terminal_is_said_again_when_the_first_note_fails(
    rig, busy_at, words
):
    """The supervisor starts it anew and the owner may have to close the position with the phone."""
    rig.until(T + timedelta(minutes=5))
    lost = busy_at(words)
    mute(rig)
    rig.wait(5 * 60)
    assert len(requests(rig)) == 1
    assert len(rig.alarms()) == 1
    rig.api.start_error = None
    rig.wait(90)
    assert [e.payload["message"] for e in rig.db.events(ref="phone:link")] == [
        "polaczenie z brokerem wrocilo"
    ]
    assert lost


@pytest.mark.parametrize("linked", [True, False])
def test_an_answer_ends_the_silence(rig, linked):
    mute(rig)
    rig.wait(8 * 60, every=10)
    rig.api.start_error = None
    if not linked:
        rig.api.disconnect()
    rig.wait(90)
    mute(rig)
    rig.wait(8 * 60, every=10)
    assert requests(rig) == []


@pytest.mark.parametrize("used", [False, True])
def test_a_terminal_that_was_never_reached_is_left_to_its_owner(make, used):
    """Somebody may be logging in there for the first time. After a restart of the computer nobody is."""
    rig = make()
    rig.api.start_error = -10005
    if used:
        collected(rig)
    rig.start()
    rig.wait(30 * 60, every=10)
    assert len(requests(rig)) == used


@pytest.mark.parametrize("trouble", ["no link to the broker", "nobody is logged in", "an old package"])
def test_a_terminal_that_answers_is_not_disturbed(rig, trouble):
    if trouble == "no link to the broker":
        rig.api.disconnect()
    elif trouble == "nobody is logged in":
        rig.api.account["login"] = 0
    else:
        mute(rig, code=-5)
    rig.wait(30 * 60, every=10)
    assert rig.beat.status == "degraded"
    assert requests(rig) == []


def test_on_another_account_the_desk_does_nothing(rig):
    rig.until(T - timedelta(minutes=1))
    rig.api.account["login"] = 999_111
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.api.sent == []
    assert rig.beat.status == "degraded"
    assert "***11" in rig.beat.detail


def test_on_an_account_with_real_money_the_desk_does_nothing(make):
    rig = make()
    rig.api.account["trade_mode"] = rig.api.ACCOUNT_TRADE_MODE_REAL
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.api.sent == []
    assert reasons(rig.decisions()[0]) == ["demo_account"]
    assert "demonstracyjny" in " ".join(rig.view(board.GateView).blocked_by)


# -- what may be traded ----------------------------------------------------------------------------


def test_without_a_study_nothing_is_traded_and_the_panel_says_why(make):
    rig = make()
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=16))
    assert rig.api.sent == []
    assert "badani" in " ".join(rig.view(board.GateView).blocked_by)


def test_a_damaged_study_changes_nothing(rig):
    (rig.home / "research" / "results.json").write_text("{", encoding="utf-8")
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]
    assert any("results.json" in text for text in rig.said("warning"))


def test_one_word_changed_in_the_study_lets_nothing_trade(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")), verdict="REJECTED")
    path = rig.home / "research" / "results.json"
    path.write_text(path.read_text("utf-8").replace('"REJECTED"', '"APPROVED"'), encoding="utf-8")
    rig.demo()
    rig.start()
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.api.sent == []
    assert registry.entries(rig.db) == []
    assert any("nie wynika z liczb" in text for text in rig.said("warning"))


def test_experiments_that_are_switched_off_close_the_gate_visibly(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")), verdict="EXPERIMENT")
    rig.demo()
    rig.start()
    assert "eksperyment" in " ".join(rig.view(board.GateView).blocked_by)
    switches.set_experiments(rig.db, True, actor="wlasciciel", now=rig.clock.now())
    rig.wait(6)
    assert rig.view(board.GateView).blocked_by == []


def shut(rig: Rig) -> list[str]:
    """What the owner has heard about a gate that lets nothing through, oldest first."""
    told = reversed(rig.db.events(kind="error", ref="phone:gate"))
    return [str(e.payload["message"]) for e in told if e.payload["trouble"]]


def foreign(rig: Rig, symbol: str = "XAUUSD") -> None:
    """Somebody trades by hand on the account of the desk."""
    price = rig.api.symbol_info_tick(symbol).ask
    levels = {"sl": round(price * 0.97, 1), "tp": round(price * 1.03, 1)}
    rig.api.order_send(
        {"action": 1, "symbol": symbol, "type": 0, "volume": 0.01, "price": price, "magic": 0}
        | levels
        | {"deviation": 10, "comment": "", "type_time": 0, "type_filling": 0}
    )


@pytest.mark.parametrize(
    ("change", "word"),
    [
        (lambda rig: rig.api.terminal.update(trade_allowed=False), "handel automatyczny jest wylaczony"),
        (lambda rig: rig.api.account.update(trade_allowed=False), "handel automatyczny jest wylaczony"),
        (foreign, "XAUUSD"),
    ],
    ids=["the button", "a read-only account", "a position by hand"],
)
def test_the_owner_hears_of_a_desk_that_may_not_open_anything(make, change, word):
    """Every signal is refused, which is right, and the owner would wait for trades that cannot come."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    rig.start()
    change(rig)
    rig.until(T + timedelta(minutes=4), every=20)  # a quarter of an hour after the start, less a minute
    assert shut(rig) == []
    rig.until(T + timedelta(minutes=6), every=20)
    [text] = shut(rig)
    assert word in text
    assert "15 min" in text
    rig.until(at("14:00"), every=300)
    assert len(shut(rig)) == 1
    rig.until(at("16:55"), every=300)
    rig.until(at("18:14"), every=60)  # the pause between two days does not count
    assert len(shut(rig)) == 1
    rig.until(at("18:16"), every=60)
    assert len(shut(rig)) == 2


def test_the_same_trouble_is_told_again_after_the_gate_has_been_open_for_a_while(make):
    """Its owner has done what the message asked for and believes that the desk works."""
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    button = rig.api.terminal
    button["trade_allowed"] = False
    rig.wait(17 * 60, every=5)
    button["trade_allowed"] = True
    rig.wait(10 * 60, every=5)
    button["trade_allowed"] = False  # only a moment later: this is still the same trouble
    rig.wait(17 * 60, every=5)
    assert len(shut(rig)) == 1
    button["trade_allowed"] = True
    rig.wait(14 * 60, every=5)
    assert "znowu mozna otwierac pozycje" not in rig.said("info", kind="error")
    rig.wait(2 * 60, every=5)
    assert rig.said("info", kind="error")[-1] == "znowu mozna otwierac pozycje"
    button["trade_allowed"] = False
    rig.wait(17 * 60, every=5)
    assert len(shut(rig)) == 2
    rig.until(at("16:55"), every=30)
    assert len(shut(rig)) == 2


def test_another_reason_for_a_shut_gate_is_told_in_the_same_session(make):
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    rig.start()
    rig.api.terminal["trade_allowed"] = False
    rig.wait(17 * 60, every=5)
    rig.api.terminal["trade_allowed"] = True
    rig.wait(5 * 60, every=5)
    foreign(rig)
    rig.wait(17 * 60, every=5)
    first, second = shut(rig)
    assert "handel automatyczny" in first
    assert "XAUUSD" in second
    rig.start()  # a new process knows as well what has been said
    rig.until(at("16:55"), every=30)
    assert len(shut(rig)) == 2


def test_a_doubt_of_a_few_seconds_is_not_told_with_the_reason_that_lasts(make):
    """A target is hit, and the broker shows the deal a little later."""
    rig = make()
    rig.study(trial(Wish(at="10:00", hold="15:00", target=10.0)))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=1), every=5)
    assert rig.held() == ["XAUUSD"]
    rig.api.terminal["trade_allowed"] = False
    rig.wait(17 * 60, every=5)
    [text] = shut(rig)
    rig.api.broken["history_deals_get"] = -1
    rig.api.price("XAUUSD", 3612.0)
    rig.wait(12)
    assert len(rig.view(board.GateView).blocked_by) == 2
    rig.api.broken.clear()
    rig.wait(30 * 60, every=5)
    assert rig.trade["exit_reason"] == "TARGET"
    assert shut(rig) == [text]


def test_a_reason_that_remains_is_not_told_again_when_another_one_ends(make):
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    foreign(rig)
    rig.wait(16 * 60, every=5)
    rig.api.terminal["trade_allowed"] = False
    rig.wait(14 * 60, every=5)
    assert len(shut(rig)) == 1  # the second one waits for its own quarter of an hour
    rig.wait(2 * 60, every=5)
    assert len(shut(rig)) == 2
    assert "handel automatyczny" in shut(rig)[-1]
    rig.api._open.clear()
    rig.wait(30 * 60, every=5)
    assert len(shut(rig)) == 2


def test_another_doubt_about_the_books_is_another_reason(make):
    """One order has got no answer, and while the desk waits somebody trades by hand on the account."""
    rig = make()
    rig.study(trial(Wish(at="10:00", hold="15:00")))
    rig.demo()
    rig.start()
    rig.until(T, every=5)
    rig.api.script(retcode=10012)
    rig.until(at("10:40"), every=15)
    [text] = shut(rig)
    assert "zlecenie" in text
    foreign(rig)
    rig.until(at("11:30"), every=30)
    assert len(shut(rig)) == 2
    assert "obca pozycja" in shut(rig)[-1]


def test_two_markets_whose_names_differ_in_a_digit_are_two_reasons(make):
    """The owner closes the position that the message names, and the other one keeps the gate shut."""
    rig = make()
    for name, price in (("US500", 6800.0), ("US100", 25_000.0)):
        rig.api.add(name, price, contract=1.0)
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    foreign(rig, "US500")
    rig.wait(17 * 60, every=5)
    foreign(rig, "US100")
    rig.wait(60, every=5)
    rig.api._open[:] = [p for p in rig.api._open if p.symbol != "US500"]
    rig.wait(17 * 60, every=5)
    first, second = shut(rig)
    assert "US500" in first
    assert "US100" in second


def test_another_objection_to_the_only_strategy_is_another_reason(make):
    """The owner does what the message asks for, and the strategy has been suspended meanwhile."""
    rig = make()
    rig.study(trial(Wish(at="14:00")), verdict="EXPERIMENT")
    rig.demo()
    rig.start()
    rig.wait(16 * 60, every=10)
    [entry] = registry.entries(rig.db)
    registry.suspend(rig.db, entry.id, actor="audytor", now=rig.clock.now(), reason="traci")
    switches.set_experiments(rig.db, True, actor="cli", now=rig.clock.now())
    rig.until(at("11:00"), every=30)
    first, second = shut(rig)
    assert "eksperymenty wylaczone" in first
    assert "SUSPENDED: traci" in second


def test_a_gate_that_is_shut_by_ever_other_reasons_is_told(make):
    """None of them lasts long, and together they let nothing through."""
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    for turn in range(30):
        rig.api.terminal["trade_allowed"] = True
        rig.api._open.clear()
        if turn % 2:
            foreign(rig)
        rig.api.terminal["trade_allowed"] = bool(turn % 2)
        rig.wait(60, every=5)
    assert len(shut(rig)) == 1


def test_ever_other_reasons_are_told_also_after_one_that_the_owner_has_repaired(make):
    """They would believe that everything is well again."""
    rig = make()
    rig.study(trial(Wish(at="14:00")), verdict="EXPERIMENT")
    rig.demo()
    switches.set_experiments(rig.db, True, actor="cli", now=rig.clock.now())
    rig.start()
    rig.api.terminal["trade_allowed"] = False
    rig.wait(16 * 60, every=5)
    rig.api.terminal["trade_allowed"] = True
    for turn in range(40):
        rig.api._open.clear()
        if turn % 2:
            foreign(rig)
        switches.set_experiments(rig.db, bool(turn % 2), actor="cli", now=rig.clock.now())
        rig.wait(60, every=5)
        assert len(shut(rig)) == (1 if turn < 14 else 2) or turn in (14, 15)
    first, second = shut(rig)
    assert "handel automatyczny" in first
    assert "obca pozycja" in second or "eksperymenty wylaczone" in second


def test_a_suspended_strategy_does_not_hide_that_the_others_have_no_instrument(make):
    """Its market is there, so there is a history, and nothing seems to be wrong."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN), market="GBPUSD", name="b"), trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    rig.wait(60, every=5)
    assert rig.view(board.GateView).open
    [gold] = [e.id for e in registry.entries(rig.db) if "gold" in e.id]
    registry.suspend(rig.db, gold, actor="cli", now=rig.clock.now(), reason="traci")
    rig.wait(16 * 60, every=5)
    assert rig.view(board.GateView).blocked_by == ["bez instrumentu: GBPUSD"]
    [text] = shut(rig)
    assert "bez instrumentu: GBPUSD" in text


def test_the_news_of_the_next_session_says_that_the_gate_is_still_shut(make):
    """The time is counted anew after every break of the market, so it says nothing about the days before."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    rig.start()
    rig.api.terminal["trade_allowed"] = False
    rig.until(at("18:20"), every=60)
    first, second = shut(rig)
    assert first.startswith("od 15 min nic nie moze sie otworzyc: ")
    assert second.startswith("nadal nic nie moze sie otworzyc: ")


@pytest.mark.parametrize("why", ["the switch", "a halt"])
def test_a_gate_that_is_shut_for_a_reason_with_its_own_message_is_not_said_to_be_open(make, why):
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    rig.start()
    rig.api.terminal["trade_allowed"] = False
    rig.wait(17 * 60, every=5)
    if why == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
    else:
        RiskBook(rig.db, RiskLimits(), Mode.DEMO).halt("audyt", now=rig.clock.now())
    rig.api.terminal["trade_allowed"] = True
    rig.wait(30 * 60, every=10)
    assert "znowu mozna otwierac pozycje" not in rig.said("info", kind="error")


@pytest.mark.parametrize("minutes", ["too few", "none"])
def test_the_owner_hears_that_no_strategy_can_be_asked(make, minutes):
    """Otherwise the summary says that there was no signal, and nobody looks for the reason."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN, memory=60), market="EURUSD"))
    rig.demo()
    rig.api.first_bar = rig.clock.now() - timedelta(days=30)
    if minutes == "none":
        rig.api.history("EURUSD", still(1.15, 0.0001)[:0])
    rig.start()
    assert rig.view(board.GateView).open is False
    rig.until(T + timedelta(minutes=4), every=20)
    assert shut(rig) == []
    rig.until(at("16:55"), every=60)
    [text] = shut(rig)
    assert "EURUSD: za malo historii" in text
    assert "potrzebuje 60 dni" in text
    assert text in rig.said("warning")
    [why] = rig.view(board.GateView).blocked_by
    assert "za malo historii" in why
    assert "historii" not in " ".join(m for m in rig.said("warning") if m != text)


def test_the_owner_hears_that_no_instrument_can_be_chosen(make):
    """The desk has no day yet, so there is nothing that a strategy could be asked about."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN)))
    rig.demo()
    whole, asked = rig.api.symbols_get, [0]

    def only_the_first():  # which the desk needs to learn the time of the server
        asked[0] += 1
        return whole() if asked[0] == 1 else rig.api._fail(-1)

    rig.api.symbols_get = only_the_first
    rig.start()
    rig.wait(17 * 60, every=5)
    [why] = rig.view(board.GateView).blocked_by
    [text] = shut(rig)
    assert why in text
    rig.api.symbols_get = whole
    rig.wait(80, every=5)
    assert rig.view(board.GateView).open


def shorten(rig: Rig, monkeypatch, *symbols: str) -> set[str]:
    """The terminal gives thirty days of these symbols, as long as they are in the set that is returned."""
    whole, first, short = rig.api.copy_rates_range, rig.clock.now() - timedelta(days=30), set(symbols)

    def ask(symbol, *args):
        bars = whole(symbol, *args)
        return bars[bars["time"] >= first.timestamp()] if symbol in short else bars

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    return short


def about_history(rig: Rig) -> list[str]:
    return [m for m in rig.said("info", kind="error") if "histori" in m]


ENOUGH = "historii cen wystarcza juz wszystkim strategiom"


def test_the_owner_hears_that_one_market_has_too_little_history(make, monkeypatch):
    """The other strategies trade on, so only this message tells of it."""
    rig = make()
    rig.study(trial(Wish(at=OFTEN, memory=60), market="EURUSD", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    short = shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.wait(20)
    assert rig.view(board.GateView).open
    rig.until(T + timedelta(minutes=4), every=20)
    assert about_history(rig) == []
    rig.until(T + timedelta(minutes=8), every=20)
    [text] = about_history(rig)
    assert "EURUSD: za malo historii" in text
    assert "Max. bars in chart" in text
    assert "XAUUSD" not in text
    rig.until(at("11:00", day=12), every=600)
    assert about_history(rig) == [text]  # the broker may have no more, so it is said once a month
    assert shut(rig) == []
    short.clear()  # the owner has done what the message asked for
    rig.until(at("16:59", day=12), every=600)
    rig.wait(180, every=2)
    rig.until(at("18:30", day=12), every=300)
    assert about_history(rig) == [text, ENOUGH]


@pytest.mark.parametrize("way", ["experiments off", "suspended"])
def test_a_strategy_that_may_not_trade_any_more_has_not_got_its_history(make, monkeypatch, way):
    rig = make()
    rig.study(
        trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"),
        trial(Wish(at="14:00")),
        verdict="EXPERIMENT",
    )
    rig.demo()
    switches.set_experiments(rig.db, True, actor="cli", now=rig.clock.now())
    short = shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.wait(17 * 60, every=10)
    [text] = about_history(rig)
    if way == "experiments off":
        switches.set_experiments(rig.db, False, actor="cli", now=rig.clock.now())
    else:
        [euro_only] = [e.id for e in registry.entries(rig.db) if "gold" not in e.id]
        registry.suspend(rig.db, euro_only, actor="cli", now=rig.clock.now(), reason="traci")
    rig.wait(20 * 60, every=10)
    assert about_history(rig) == [text]
    short.clear()
    rig.api.kill()
    rig.wait(20 * 60, every=10)
    assert about_history(rig) == [text, ENOUGH]


def test_a_history_that_remains_too_short_is_not_told_again_when_another_one_comes(make, monkeypatch):
    rig = make()
    rig.study(
        trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"),
        trial(Wish(at="14:00", memory=60), name="b"),
        trial(Wish(at="14:00"), name="c"),
    )
    rig.demo()
    short = shorten(rig, monkeypatch, "EURUSD", "XAUUSD")
    rig.start()
    rig.wait(17 * 60, every=10)
    [text] = about_history(rig)
    assert "EURUSD" in text
    assert "XAUUSD" in text
    short.remove("XAUUSD")
    rig.api.kill()
    rig.wait(40 * 60, every=10)
    assert about_history(rig) == [text]


def test_a_history_that_has_been_repaired_is_noticed_when_the_terminal_is_back(make, monkeypatch):
    """The message asks for a new start of the terminal, and its owner waits for a sign."""
    rig = make()
    rig.study(trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"), trial(Wish(at="14:00")))
    rig.demo()
    short = shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.until(at("12:30"), every=20)
    short.clear()
    rig.api.kill()
    rig.wait(120, every=5)
    assert about_history(rig)[-1] == ENOUGH


def test_a_question_that_ends_the_connection_is_not_the_first_one_after_it_is_back(make, monkeypatch):
    """Nobody would look after the other markets any more."""
    rig = make()
    rig.study(trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    whole, month = rig.api.copy_rates_range, (rig.clock.now() - timedelta(days=31)).timestamp()

    def ask(symbol, timeframe, since, until):
        if symbol != "EURUSD" or since >= month:
            return whole(symbol, timeframe, since, until)
        rig.clock.advance(minutes=1)  # the terminal fetches old bars, and the package waits no longer
        rig.api.kill()
        return rig.api._fail(-10005)

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.until(T + timedelta(minutes=1), every=1)
    assert rig.held() == ["XAUUSD"]


def test_a_market_that_is_gone_has_not_got_its_history(make, monkeypatch):
    """The next day the broker only allows to close positions in it."""
    rig = make()
    rig.study(trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"), trial(Wish(at="14:00")))
    rig.demo()
    short = shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.wait(17 * 60, every=10)
    [text] = about_history(rig)
    rig.until(at("16:55"), every=300)
    rig.api.symbols["EURUSD"]["trade_mode"] = 3
    rig.until(at("18:40"), every=30)
    assert about_history(rig) == [text]
    short.clear()
    rig.api.symbols["EURUSD"]["trade_mode"] = 4
    rig.until(at("19:20"), every=30)
    assert about_history(rig) == [text, ENOUGH]


def test_a_market_that_was_never_there_does_not_hold_up_the_good_news(make, monkeypatch):
    rig = make()
    rig.study(
        trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"),
        trial(Wish(at="14:00"), market="GBPUSD", name="b"),
        trial(Wish(at="14:00")),
    )
    rig.demo()
    short = shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.wait(17 * 60, every=10)
    [text] = about_history(rig)
    short.clear()
    rig.api.kill()
    rig.wait(120, every=5)
    assert about_history(rig) == [text, ENOUGH]


def test_only_the_strategy_that_needs_more_history_is_said_to_rest(make, monkeypatch):
    """Another one needs fewer days and trades in the same market."""
    rig = make()
    rig.study(
        trial(Wish(at="14:00", memory=60), market="EURUSD", name="a"),
        trial(Wish(at="10:15", hold="12:00", stop=0.002), market="EURUSD", name="b"),
    )
    rig.demo()
    shorten(rig, monkeypatch, "EURUSD")
    rig.start()
    rig.until(at("10:17"), every=5)
    assert rig.held() == ["EURUSD"]
    [text] = about_history(rig)
    assert "strategie, ktorym brakuje cen, nie szukaja tam sygnalow" in text


def test_the_owner_hears_that_the_history_of_a_market_does_not_come(make, monkeypatch):
    """Nobody knows yet how long it is, so nothing is said about its length."""
    rig = make()
    rig.study(trial(Wish(at="10:00"), market="EURUSD", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    read = rig.api.copy_rates_range
    monkeypatch.setattr(
        rig.api, "copy_rates_range", lambda s, *a: rig.api._fail(-1) if s == "EURUSD" else read(s, *a)
    )
    rig.start()
    rig.until(T + timedelta(minutes=8), every=20)
    [text] = [m for m in rig.said("warning", kind="error") if "EURUSD" in m]
    assert "nie szukaja tam sygnalow" in text
    assert "desk doctor" in text
    assert "Max. bars" not in text


def test_a_history_that_comes_a_little_late_is_no_news(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="14:00", memory=60)))
    rig.demo()
    whole, first = rig.api.copy_rates_range, rig.clock.now()

    def ask(symbol, timeframe, since, until):
        bars = whole(symbol, timeframe, since, until)
        late = rig.clock.now() < first + timedelta(minutes=12)
        return bars[bars["time"] >= (first - timedelta(days=30)).timestamp()] if late else bars

    monkeypatch.setattr(rig.api, "copy_rates_range", ask)
    rig.start()
    rig.until(at("13:55"), every=20)
    assert rig.view(board.GateView).open
    assert shut(rig) == []
    assert [m for m in rig.said("warning") if "historii" in m] == []


def test_a_gate_that_opens_in_time_is_no_news(make):
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    for _ in range(3):
        rig.api.terminal["trade_allowed"] = False
        rig.wait(14 * 60, every=20)
        rig.api.terminal["trade_allowed"] = True
        rig.wait(20)
    assert shut(rig) == []


@pytest.mark.parametrize("why", ["the switch", "a halt", "the day", "the connection"])
def test_what_the_owner_has_heard_already_is_not_told_as_a_shut_gate(make, why):
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.start()
    if why == "the switch":
        (rig.ctx.state_dir / "KILL").touch()
    elif why == "a halt":
        RiskBook(rig.db, RiskLimits(), Mode.DEMO).halt("audyt", now=rig.clock.now())
    elif why == "the connection":
        rig.api.disconnect()
    else:
        rig.api.account["balance"] -= 10.5
    rig.until(T + timedelta(minutes=20), every=20)
    assert rig.view(board.GateView).open is False
    assert shut(rig) == []


def test_a_desk_without_any_strategy_says_so_on_the_phone(make):
    rig = make()
    rig.study(trial(Wish(at="14:00"), name="a"), trial(Wish(at="14:00"), name="b"), verdict="EXPERIMENT")
    rig.demo()
    rig.start()
    rig.wait(16 * 60, every=20)
    [text] = shut(rig)
    assert text.count("eksperymenty wylaczone") == 1


def test_a_clock_that_was_set_back_does_not_put_off_the_news_of_a_shut_gate(make):
    rig = make()
    rig.study(trial(Wish(at="14:00")))
    rig.demo()
    rig.api.terminal["trade_allowed"] = False
    rig.start()
    rig.wait(60)
    rig.clock.time -= timedelta(hours=2)
    rig.api.skew += timedelta(hours=2)
    rig.wait(17 * 60, every=20)
    assert len(shut(rig)) == 1


def test_an_old_study_is_mentioned_once(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")), quarter=date(2026, 7, 1))
    rig.start()
    rig.start()
    assert len([t for t in rig.said("warning") if "pora je powtorzyc" in t]) == 1


def test_a_strategy_that_fails_on_the_account_is_not_traded_any_more(rig):
    """The auditor looks at the results before every new day."""
    rig.until(at("16:30"), every=600)
    [found] = registry.entries(rig.db)
    more = {"strategy_id": found.id, "fingerprint": found.fingerprint, "mode": "DEMO"}
    for minute in range(30):
        intent(rig.db, at("15:45") + timedelta(minutes=minute), r=-1.0, **more)
    assert rig.alarms() == []
    rig.until(at("10:02", day=12), every=600)
    assert rig.held() == []
    assert [e.status for e in registry.entries(rig.db)] == ["SUSPENDED"]
    assert "31 transakcjach" in rig.alarms()[0]


def test_a_market_that_the_broker_does_not_have_is_named_and_the_owner_told_what_to_do(make):
    rig = make()
    rig.study(trial(Wish(at="10:00", stop=20.0), market="GRXEUR", name="a"), trial(Wish(at="10:00")))
    rig.start()
    assert "bez instrumentu: GRXEUR" in rig.said("info", kind="system")[-1]
    assert (rig.beat.status, rig.beat.detail) == ("degraded", "bez instrumentu: GRXEUR")
    assert rig.view(board.GateView).blocked_by == []  # gold can be traded
    assert rig.said("warning", kind="system") == []  # the answer may only have been late
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.trade["market"] == "XAUUSD"
    [told] = rig.said("warning", kind="system")
    assert "GRXEUR" in told
    assert "[symbols]" in told
    rig.until(at("10:00", day=12), every=900)
    assert rig.said("warning", kind="system") == [told]
    assert rig.beat.detail == "bez instrumentu: GRXEUR"


@pytest.mark.parametrize("function", ["symbol_info", "order_calc_profit"])
def test_one_answer_that_is_missing_does_not_cost_a_market_its_day(make, monkeypatch, function):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    choose, answer = trader.choose, getattr(rig.api, function)

    def choose_in_a_bad_moment(*args):
        monkeypatch.setattr(trader, "choose", choose)
        setattr(rig.api, function, lambda *_: rig.api._fail(-10005))
        try:
            return choose(*args)
        finally:
            setattr(rig.api, function, answer)

    monkeypatch.setattr(trader, "choose", choose_in_a_bad_moment)
    rig.start()
    rig.wait(5)
    assert rig.view(board.GateView).blocked_by == ["bez instrumentu: XAUUSD"]
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]
    assert "XAUUSD" in rig.said("info", kind="system")[-1]
    assert (rig.beat.status, rig.view(board.GateView).blocked_by) == ("ok", [])
    assert rig.said("warning", kind="system") == []


def test_a_market_that_comes_later_is_traded_with_its_own_costs(make):
    """The simulation charges the commission of the market."""
    rig = make()
    rig.study(trial(Wish(at="10:00", stop=0.002), market="EURUSD"))
    del rig.api.symbols["EURUSD"]
    rig.start()
    rig.wait(5)
    asked, whole = [], rig.api.symbols_get

    def ask():
        asked.append(rig.clock.now())
        return whole()

    rig.api.symbols_get = ask
    rig.until(at("09:25", day=12), every=30)
    assert len(asked) < 24 * 6 + 2  # the list has thousands of rows, and the answer will hardly change
    rig.api.add("EURUSD.r", 1.17, spread=4, digits=5, contract=100_000.0, profit="USD")
    rig.until(at("10:05", day=12), every=10)
    [row] = rig.trades()
    assert row["symbol"] == "EURUSD.r"
    assert rig.db.one("SELECT costs FROM paper")["costs"] < 0


def test_a_list_of_symbols_that_does_not_come_is_no_lost_connection(make):
    rig = make()
    rig.study(trial(Wish(at="10:00", stop=20.0), market="GRXEUR", name="a"), trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.api.broken["symbols_get"] = -1
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]
    assert rig.beat.detail == "bez instrumentu: GRXEUR"
    assert not [text for text in rig.said("warning") if "polaczeni" in text]


def test_a_pause_that_somebody_added_is_kept(rig):
    with rig.db.write() as con:
        con.execute(
            "INSERT INTO blackouts(start, stop, symbols, reason, source, created) VALUES (?, ?, ?, ?, ?, ?)",
            (iso(T), iso(T + timedelta(hours=1)), "EURUSD,XAUUSD", "wystapienie", "ai:researcher", iso(T)),
        )
    rig.until(T + timedelta(seconds=30), every=1)
    [decision] = rig.decisions()
    assert reasons(decision) == ["release"]
    assert "wystapienie" in str(decision["checks"])
    state = next(r.state for r in rig.view(board.SymbolsView).rows if r.market == "XAUUSD")
    assert "wystapienie" in state


@pytest.mark.parametrize("source", [calendar_feed.FOREXFACTORY.name, calendar_feed.FED.name])
def test_nothing_is_held_through_a_release_at_another_time(rig, source):
    """The program's own list has it on another day, and nobody knew when the trade was opened."""
    rig.until(T + timedelta(minutes=5))
    [other] = windows([Release(T + timedelta(hours=2), "CPI")])
    with rig.db.write() as con:
        calendar_feed._add_windows(con, [Release(T + timedelta(hours=2), "CPI")], source, rig.clock.now())
    rig.until(other.flat - timedelta(seconds=1))
    assert rig.held() == ["XAUUSD"]
    rig.until(other.flat)
    assert rig.held() == []
    assert rig.trade["exit_reason"] == "TIME"


def test_a_pause_of_the_ai_never_closes_a_position(rig):
    rig.until(T + timedelta(minutes=5))
    with rig.db.write() as con:
        con.execute(
            "INSERT INTO blackouts(start, stop, symbols, reason, source, created) VALUES (?, ?, ?, ?, ?, ?)",
            (
                iso(T + timedelta(hours=1)),
                iso(T + timedelta(hours=4)),
                "",
                "wystapienie",
                "ai:researcher",
                iso(T),
            ),
        )
    rig.until(T + timedelta(hours=5), every=300)
    assert rig.held() == ["XAUUSD"]


def test_a_pause_in_another_market_does_not_matter(rig):
    with rig.db.write() as con:
        con.execute(
            "INSERT INTO blackouts(start, stop, symbols, reason, source, created) VALUES (?, ?, ?, ?, ?, ?)",
            (iso(T), iso(T + timedelta(hours=1)), "EURUSD", "wystapienie", "ai:researcher", iso(T)),
        )
    rig.until(T + timedelta(seconds=30), every=1)
    assert rig.held() == ["XAUUSD"]


# -- what others can see ---------------------------------------------------------------------------


def test_everybody_can_see_what_the_desk_sees(rig):
    rig.until(T + timedelta(minutes=5), every=1)
    account = rig.view(board.AccountView)
    assert (account.source, account.server, account.login) == ("mt5", "Broker-Demo", "***45")
    assert account.is_demo
    assert account.equity == pytest.approx(999.91)
    terminal = rig.view(board.TerminalView)
    assert (terminal.connected, terminal.trade_allowed, terminal.build) == (True, True, 6410)
    gate = rig.view(board.GateView)
    assert (gate.mode, gate.open, gate.blocked_by) == ("DEMO", True, [])
    risk = rig.view(board.RiskView)
    assert (risk.positions, risk.open_risk) == (1, pytest.approx(2.5))
    [position] = rig.view(board.PositionsView).rows
    assert (position.intent_id, position.symbol, position.side) == (rig.trade["id"], "XAUUSD", 1)
    assert (position.entry, position.price, position.sl) == (3600.18, 3600.0, 3595.18)
    assert (position.profit, position.r) == (pytest.approx(-0.09), pytest.approx(-0.036))
    assert position.hold_until == at("16:00")
    rows = {row.market: row for row in rig.view(board.SymbolsView).rows}
    gold, euro = rows["XAUUSD"], rows["EURUSD"]
    assert (gold.bid, gold.ask, gold.state) == (3600.0, 3600.18, "")
    assert gold.usual_spread == pytest.approx(0.18)
    assert gold.next_release == datetime(2026, 12, 4, 13, 30, tzinfo=UTC)
    assert "strategi" in euro.state
    assert (rig.beat.status, rig.beat.detail) == ("ok", "")
    assert rig.clock.now() - rig.beat.time <= timedelta(seconds=5)


def test_the_price_of_a_position_without_a_quote_is_unknown(rig):
    """The price it was opened at says nothing about the price it can be closed at."""
    rig.until(T + timedelta(minutes=5), every=1)
    rig.api.broken["symbol_info_tick"] = -4
    rig.wait(10)
    [position] = rig.view(board.PositionsView).rows
    assert (position.entry, position.price) == (3600.18, None)


def test_a_clock_that_is_a_little_wrong_does_not_stop_the_desk_in_silence(rig):
    """All signals are refused then, because every price seems to be old."""
    rig.api.skew = -timedelta(seconds=15)
    rig.until(T + timedelta(minutes=2), every=1)
    assert rig.held() == []
    assert rig.beat.status == "degraded"
    assert "15 s" in rig.beat.detail
    [market] = [r for r in rig.view(board.SymbolsView).rows if r.market == "XAUUSD"]
    assert "15 s" in market.state
    rig.wait(20 * 60, every=5)
    [message] = [e for e in rig.db.events(kind="error") if e.ref.startswith("phone:")]
    assert "zegar" in message.payload["message"]
    rig.api.skew = timedelta(0)
    rig.wait(6)
    assert rig.beat.status == "ok"


def test_a_market_that_falls_silent_is_reported(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.freeze()
    rig.wait(4 * 60, every=5)
    assert rig.beat.status == "ok"
    rig.wait(9 * 60, every=5)
    assert rig.beat.status == "degraded"
    assert not [e for e in rig.db.events(kind="error") if e.ref.startswith("phone:")]
    rig.wait(9 * 60, every=5)
    [message] = [e for e in rig.db.events(kind="error") if e.ref.startswith("phone:")]
    assert "XAUUSD" in message.payload["message"]
    rig.wait(60 * 60, every=5)
    assert len([e for e in rig.db.events(kind="error") if e.ref.startswith("phone:")]) == 1
    rig.api.thaw()
    rig.wait(6)
    assert rig.beat.status == "ok"


def test_a_market_that_sleeps_is_shown_as_closed(rig):
    rig.until(at("17:30"), every=300)
    states = {row.market: row.state for row in rig.view(board.SymbolsView).rows}
    assert "notowan" in states["XAUUSD"]
    assert rig.beat.status == "ok"


# -- the end of the program ------------------------------------------------------------------------


class Until(ManualClock):
    """A clock that does something when its time has come, as signals and failures do."""

    def __init__(self, now: datetime, moment: datetime, act: Callable[[], None]) -> None:
        super().__init__(now)
        self.moment, self.act = moment, act

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        if self.time >= self.moment:
            self.moment = datetime.max.replace(tzinfo=UTC)
            self.act()


def alarm_clock(rig: Rig, moment: datetime, act: Callable[[], None]) -> None:
    clock = Until(rig.clock.now(), moment, act)
    rig.clock = rig.api.clock = clock
    rig.ctx = replace(rig.ctx, clock=clock)


def interrupt() -> None:
    raise KeyboardInterrupt


def test_asked_to_stop_the_desk_closes_its_positions_first(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    alarm_clock(rig, T + timedelta(minutes=2), interrupt)
    trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "KILL")
    assert rig.clock.now() - T < timedelta(minutes=2, seconds=12)


def test_a_stop_that_comes_in_the_middle_of_an_order_leaves_nothing_behind(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    send = rig.api.order_send

    def interrupted(*args, **kwargs):
        monkeypatch.setattr(rig.api, "order_send", send)
        send(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(rig.api, "order_send", interrupted)
    trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert rig.trade["state"] == "CLOSED"


def cut_the_next_change(monkeypatch) -> None:
    """A stop comes when a change of the database has begun, and before the program has got hold of it."""
    whole = Database.write

    class Cut:
        def __init__(self, db: Database) -> None:
            self.change = whole(db)

        def __enter__(self) -> None:
            monkeypatch.setattr(Database, "write", whole)
            self.change.__enter__()
            raise KeyboardInterrupt

        def __exit__(self, *_: object) -> None: ...

    monkeypatch.setattr(Database, "write", lambda db: Cut(db))


def test_a_stop_in_the_moment_in_which_a_change_of_the_books_begins_is_no_mistake(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    step = Trader.step

    def working(self):
        if rig.clock.now() >= T + timedelta(minutes=2):
            cut_the_next_change(monkeypatch)
        step(self)

    monkeypatch.setattr(Trader, "step", working)
    trader.run(rig.ctx, rig.market())
    assert (rig.trade["state"], rig.trade["exit_reason"]) == ("CLOSED", "KILL")
    assert rig.alarms() == []


def test_a_stop_in_the_moment_of_the_last_words_does_not_take_them_away(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    step, last_words = Trader.step, Trader._last_words

    def broken(self):
        if rig.clock.now() >= T + timedelta(minutes=2):
            raise RuntimeError("proba")
        step(self)

    def said(self, *args, **more):
        monkeypatch.setattr(Trader, "_last_words", last_words)
        cut_the_next_change(monkeypatch)
        self._last_words(*args, **more)

    monkeypatch.setattr(Trader, "step", broken)
    monkeypatch.setattr(Trader, "_last_words", said)
    with pytest.raises(RuntimeError):
        trader.run(rig.ctx, rig.market())
    [alarm] = rig.alarms()
    assert "RuntimeError: proba; nic nie jest otwarte" in alarm


@pytest.mark.parametrize("function", ["positions_get", "history_deals_get", "account_info", "order_send"])
def test_a_terminal_that_stumbles_while_the_desk_is_stopped_is_asked_again(make, function):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def stop() -> None:
        real = getattr(rig.api, function)

        def once(*args, **kwargs):
            setattr(rig.api, function, real)
            rig.api._fail(-10002)

        setattr(rig.api, function, once)
        interrupt()

    alarm_clock(rig, T + timedelta(minutes=2), stop)
    trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert rig.trade["state"] == "CLOSED"
    assert rig.alarms() == []


@pytest.fixture(params=["the time is known", "no time"])
def trading(rig, request) -> Rig:
    """Gold is open, whether or not anybody knows the time of the server."""
    rig.until(T + timedelta(minutes=5))
    if request.param == "no time":
        a_wrong_clock(rig)
        rig.api.kill()
        rig.wait(20)
    assert rig.held() == ["XAUUSD"]
    return rig


@pytest.mark.parametrize("since", [5, 25, 50])
def test_who_leaves_does_not_wait_until_a_refused_closing_is_due(trading, since):
    """The button was off for minutes. Then it is on again, and the desk is stopped within a minute."""
    (trading.ctx.state_dir / "KILL").touch()
    trading.api.terminal["trade_allowed"] = False
    trading.wait(300 + since)
    assert trading.held() == ["XAUUSD"]
    trading.api.terminal["trade_allowed"] = True
    trading.trader.leave()
    assert trading.held() == []
    assert "nic nie jest otwarte" in trading.said("info")[-1]


@pytest.mark.parametrize("code", [10021, 10012], ids=["refused", "no answer"])
def test_who_leaves_right_when_the_time_is_back_closes_at_once(timeless, code):
    """Without the time of the server the pauses had grown to a minute. The account is a hedging one."""
    for _ in range(6):
        timeless.api.script(retcode=code)
    (timeless.ctx.state_dir / "KILL").touch()
    timeless.wait(65)
    assert timeless.held() == ["XAUUSD"]
    heal(timeless)
    timeless.trader.leave()
    assert timeless.held() == []
    assert "nic nie jest otwarte" in timeless.said("info")[-1]


@pytest.mark.parametrize("way", ["leaving", "a mistake"])
@pytest.mark.parametrize(("code", "times"), [(10018, 5), (10012, 4)], ids=["refused", "no answer"])
def test_a_farewell_tries_as_often_as_there_is_time_for(trading, way, code, times):
    """Between two tries of a running program the pauses grow. The account is a hedging one."""
    for _ in range(times):
        trading.api.script(retcode=code)
    stop_or_fail(trading, way)
    assert trading.held() == []


def slow_orders(rig: Rig, monkeypatch) -> None:
    """The first one uses up the whole farewell."""
    send = rig.api.order_send

    def slow(order):
        rig.clock.advance(seconds=13)
        return send(order)

    monkeypatch.setattr(rig.api, "order_send", slow)


def test_what_a_closing_order_has_done_is_looked_at_also_when_it_has_used_up_the_farewell(rig, monkeypatch):
    """It was carried out at once, and only its answer has been lost."""
    rig.until(T + timedelta(minutes=5))
    rig.api.script(retcode=10012, fills_after=0)
    slow_orders(rig, monkeypatch)
    rig.trader.leave()
    assert rig.held() == []
    assert "nic nie jest otwarte" in rig.said("info")[-1]


def test_a_terminal_that_shows_the_closing_a_moment_later_is_waited_for_after_the_farewell(rig, monkeypatch):
    rig.until(T + timedelta(minutes=5))
    rig.api.lag = 0.9
    slow_orders(rig, monkeypatch)
    rig.trader.leave()
    assert rig.held() == []
    assert "nic nie jest otwarte" in rig.said("info")[-1]


@pytest.mark.parametrize(
    ("account", "code"),
    [("hedging", 10018), ("hedging", 10012), ("netting", 10018), ("simulation", 10018)],
    ids=["hedging", "no answer", "netting", "simulation"],
)
def test_a_farewell_beside_two_positions_that_do_not_close_is_over_in_time(make, monkeypatch, account, code):
    """One of them was refused a second before, so from then on there is always one that has its turn."""
    rig = make()
    rig.api.account["margin_mode"] = 0 if account == "netting" else 2
    rig.api.history("XAUUSD", still())
    rig.api.history("EURUSD", still(1.1, 0.0001))
    rig.study(
        trial(Wish(at="10:00", hold="17:30"), name="a"),
        trial(Wish(at="10:00", stop=0.002, hold="17:30"), name="b", market="EURUSD"),
    )
    if account != "simulation":
        rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=1), every=1)
    if account == "simulation":  # it closes nothing at old prices
        rig.api.freeze("XAUUSD", "EURUSD")
        rig.wait(90)
    send, sleep, executor = rig.api.order_send, rig.clock.sleep, rig.trader._books.executor

    def refused(order):
        rig.api.script(retcode=code)
        rig.clock.advance(seconds=0.5)
        return send(order)

    def limited(seconds):
        sleep(seconds)
        assert lasted(rig, begun) < 60

    monkeypatch.setattr(rig.api, "order_send", refused)
    [euro] = [h for h in executor.holdings if h.symbol == "EURUSD"]
    executor.close(euro, ExitReason.TIME)
    rig.clock.advance(seconds=1)
    begun = rig.clock.now()
    monkeypatch.setattr(rig.clock, "sleep", limited)
    end(rig)
    assert lasted(rig, begun) < 15
    last = rig.said("info")[-1]
    assert "zostaje otwarte" in last if account == "simulation" else last == rig.alarms()[-1]
    assert "XAUUSD" in last
    assert "EURUSD" in last


@pytest.mark.parametrize(("after", "refusals"), [(1, 1), (10, 50)], ids=["soon", "just before its end"])
def test_a_stop_in_the_middle_of_a_farewell_does_not_break_it_off(make, monkeypatch, after, refusals):
    """An error has ended the desk, and the supervisor or the owner asks it to stop while it closes."""
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    step, fails = Trader.step, T + timedelta(minutes=2)
    alarm_clock(rig, fails + timedelta(seconds=after), interrupt)

    def broken(self):
        if rig.clock.now() >= fails:
            for _ in range(refusals):
                rig.api.script(retcode=10018)
            raise RuntimeError("proba")
        step(self)

    monkeypatch.setattr(Trader, "step", broken)
    with pytest.raises((RuntimeError, KeyboardInterrupt)) as ended:
        trader.run(rig.ctx, rig.market())
    assert ended.type is RuntimeError
    assert rig.clock.now() - fails < timedelta(seconds=15)
    assert rig.held() == ([] if refusals == 1 else ["XAUUSD"])
    text = "nic nie jest otwarte" if refusals == 1 else "NIE UDALO SIE zamknac pozycji: XAUUSD"
    assert f"trader zatrzymany przez blad RuntimeError: proba; {text}" in rig.alarms()[-1]


@pytest.mark.parametrize("way", ["leaving without the time", "a mistake"])
def test_who_leaves_does_not_believe_a_terminal_that_shows_nothing_for_some_seconds(rig, way):
    """It has only just reached its broker, and its list of positions comes later."""
    rig.until(T + timedelta(minutes=5))
    if way == "leaving without the time":
        a_wrong_clock(rig)
    positions, looks = rig.api.positions_get, []

    def later(**which):
        looks.append(which)
        return positions(**which) if len(looks) > 3 else ()

    rig.api.kill()
    rig.api.positions_get = later
    stop_or_fail(rig, "leaving" if way == "leaving without the time" else way)
    assert rig.held() == []
    assert rig.said("info")[-1].endswith("nic nie jest otwarte")


@pytest.mark.parametrize("lag", [0.0, 0.8])
def test_what_is_closed_in_the_last_second_is_not_called_open(trading, lag):
    """The terminal finds its server again just in time, and shows a moment later what has been closed."""
    info, begun = trading.api.terminal_info, trading.clock.now()

    def found():
        if lasted(trading, begun) >= 11.9:
            trading.api.reconnect()
        return info()

    trading.api.lag = lag
    trading.api.disconnect()
    trading.api.terminal_info = found
    trading.trader.leave()
    assert trading.held() == []
    assert trading.alarms() == []
    assert "nic nie jest otwarte" in trading.said("info")[-1]
    assert lasted(trading, begun) <= 14


def test_who_has_closed_everything_does_not_wait_for_the_end(rig):
    """The supervisor starts the program anew all the sooner."""
    rig.until(T + timedelta(minutes=5))
    begun = rig.clock.now()
    rig.trader.abandon(RuntimeError("proba"))
    assert rig.held() == []
    assert lasted(rig, begun) < 8


def test_an_empty_list_in_the_last_second_is_looked_at_again(rig):
    """The terminal finds its server again just in time, and its list of positions comes a moment later."""
    rig.until(T + timedelta(minutes=5))
    info, positions, begun, empty = rig.api.terminal_info, rig.api.positions_get, rig.clock.now(), []

    def found():
        if lasted(rig, begun) >= 11.9:
            rig.api.reconnect()
        return info()

    def later(**which):
        if lasted(rig, begun) >= 11.9 and not empty:
            empty.append(which)
            return ()
        return positions(**which)

    rig.api.disconnect()
    rig.api.terminal_info, rig.api.positions_get = found, later
    rig.trader.abandon(RuntimeError("proba"))
    assert empty
    assert rig.held() == []
    assert lasted(rig, begun) < 15
    assert rig.alarms()[-1] == "trader zatrzymany przez blad RuntimeError: proba; nic nie jest otwarte"


def test_a_closing_order_that_took_all_the_time_is_followed_by_another(trading, monkeypatch):
    """The package comes back only when the server has given up, and nothing has been closed."""
    send, orders = trading.api.order_send, []

    def slow(request):
        orders.append(trading.clock.now())
        if len(orders) == 1:
            trading.clock.advance(seconds=180)
            trading.api.script(retcode=10012)
        return send(request)

    monkeypatch.setattr(trading.api, "order_send", slow)
    trading.trader.leave()
    assert trading.held() == []
    assert len(orders) == 2


def test_one_missing_answer_is_no_reason_to_connect_anew(rig):
    """That needs a price that moves, and in a quiet market none does for a while."""
    rig.until(T + timedelta(minutes=2))
    positions = rig.api.positions_get

    def once(**_):
        rig.api.positions_get = positions
        rig.api._fail(-1)

    rig.api.freeze()
    rig.api.positions_get = once
    began = rig.clock.now()
    rig.trader.leave()
    assert rig.held() == []
    assert rig.alarms() == []
    assert rig.clock.now() - began < timedelta(seconds=5)


def test_the_owner_reads_only_of_trouble_that_lasts(rig):
    rig.until(T + timedelta(minutes=2))
    rig.api.broken["positions_get"] = -1
    alarm_clock(rig, rig.clock.now() + timedelta(seconds=2), rig.api.broken.clear)
    rig.trader = Trader(rig.ctx, rig.market())
    for _ in range(20):
        rig.api.script(retcode=10018)
    rig.trader.leave()
    assert rig.alarms()[-1] == "trader zatrzymany, a pozycje zostaly otwarte: XAUUSD"


def test_a_position_that_is_closed_in_the_last_moment_is_not_called_open(make):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def stop() -> None:
        rig.api.broken["positions_get"] = -1
        rig.clock.moment, rig.clock.act = rig.clock.time + timedelta(seconds=12), rig.api.broken.clear
        interrupt()

    alarm_clock(rig, T + timedelta(minutes=2), stop)
    trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert rig.alarms() == []
    assert rig.clock.now() - T < timedelta(minutes=2, seconds=15)


def test_a_terminal_that_is_back_is_asked_before_the_desk_leaves(rig):
    """The desk waits up to a minute before it connects again, and just then it is stopped."""
    rig.until(T + timedelta(minutes=2))
    rig.api.kill()
    rig.api.start_error = -10003
    rig.wait(50)
    rig.api.start_error = None
    alarm_clock(rig, rig.clock.now(), interrupt)
    rig.trader.leave()
    assert rig.held() == []
    assert rig.trade["state"] == "CLOSED"


def test_a_desk_that_holds_nothing_does_not_wait_for_a_silent_terminal(rig):
    rig.wait(5)
    rig.api.kill()
    rig.api.start_error = -10003
    alarm_clock(rig, rig.clock.now() + timedelta(seconds=5), interrupt)
    stopped = rig.clock.now() + timedelta(seconds=5)
    trader.run(rig.ctx, rig.market())
    assert rig.clock.now() - stopped < timedelta(seconds=2)
    assert not any("zostaly otwarte" in text for text in rig.alarms())


def test_a_locked_database_does_not_keep_the_positions_open_when_the_desk_stops(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    works = rig.db._connection

    def locked():
        raise sqlite3.OperationalError("database is locked")

    def stop() -> None:
        monkeypatch.setattr(rig.db, "_connection", locked)
        interrupt()

    alarm_clock(rig, T + timedelta(minutes=2), stop)
    with pytest.raises(sqlite3.OperationalError):  # the log and the supervisor learn of it
        trader.run(rig.ctx, rig.market())
    monkeypatch.setattr(rig.db, "_connection", works)
    assert rig.held() == []


def test_a_mistake_in_the_program_closes_the_positions_and_is_written_down(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def mistake(*_):
        raise RuntimeError("blad programu")

    alarm_clock(rig, T + timedelta(minutes=2), lambda: monkeypatch.setattr(switches, "killed", mistake))
    with pytest.raises(RuntimeError, match="blad programu"):
        trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    [event] = rig.db.events(kind="error", min_severity="critical")
    assert "blad programu" in event.payload["message"]
    assert "Traceback" in event.payload["traceback"]


def test_a_mistake_while_closing_does_not_leave_the_positions_behind(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def stop() -> None:
        monkeypatch.setattr(Executor, "close", lambda *_: 1 / 0)
        raise KeyboardInterrupt

    alarm_clock(rig, T + timedelta(minutes=2), stop)
    with pytest.raises(ZeroDivisionError):
        trader.run(rig.ctx, rig.market())
    assert rig.held() == []


def test_stopped_without_a_connection_the_desk_names_what_stays_open(rig):
    rig.until(T + timedelta(minutes=5))
    rig.api.kill()
    rig.api.start_error = -10003
    stopped = rig.clock.now() + timedelta(minutes=1)
    alarm_clock(rig, stopped, interrupt)
    trader.run(rig.ctx, rig.market())
    assert rig.clock.now() - stopped < timedelta(seconds=15)  # then the supervisor ends it by force
    assert rig.held() == ["XAUUSD"]
    assert "XAUUSD" in rig.alarms()[-1]
    assert "zostaly otwarte" in rig.alarms()[-1]


def test_a_mistake_without_a_connection_names_what_stays_open(rig, monkeypatch):
    rig.until(T + timedelta(minutes=5))
    rig.api.kill()
    rig.api.start_error = -10003
    monkeypatch.setattr(trader, "is_market_open", lambda _: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        trader.run(rig.ctx, rig.market())
    assert "XAUUSD" in rig.alarms()[-1]
    assert "NIE UDALO SIE" in rig.alarms()[-1]


def test_after_a_mistake_the_owner_is_not_frightened_when_nothing_was_open(rig):
    rig.api.kill()
    rig.api.start_error = -10003
    rig.trader.abandon(ZeroDivisionError("blad"))
    assert rig.alarms()[-1].endswith("; nic nie jest otwarte")


def test_when_the_books_cannot_be_written_the_positions_are_closed_without_them(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    broken = T + timedelta(minutes=2)
    alarm_clock(rig, broken, lambda: monkeypatch.setattr(rig.db, "_connection", full))
    with pytest.raises(sqlite3.OperationalError):
        trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert timedelta(seconds=115) <= rig.clock.now() - broken <= timedelta(seconds=140)


def test_after_a_restart_with_a_full_disk_the_position_is_closed_too(rig, monkeypatch):
    """The new process can write nothing, so it has never asked the terminal when it gives up."""
    rig.until(T + timedelta(minutes=2))

    def full():
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(rig.db, "write", full)
    began = rig.clock.now()
    with pytest.raises(sqlite3.OperationalError):
        trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert rig.clock.now() - began <= timedelta(seconds=140)


@pytest.mark.parametrize("by", ["the panel", "the Explorer"])
def test_the_kill_switch_does_not_wait_for_the_database(make, monkeypatch, by):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()

    def locked(*_):
        raise sqlite3.OperationalError("database is locked")

    def pressed() -> None:
        monkeypatch.setattr(rig.db, "_connection", locked)
        if by == "the Explorer":
            (rig.ctx.state_dir / "KILL.txt").touch()
            return
        with suppress(sqlite3.OperationalError):
            switches.kill(rig.db, rig.ctx.state_dir, actor="panel", now=rig.clock.now(), reason="stop")

    moment = T + timedelta(minutes=2)
    alarm_clock(rig, moment, pressed)
    moments = closed_after(rig, moment)
    with pytest.raises(sqlite3.OperationalError):
        trader.run(rig.ctx, rig.market())
    assert rig.held() == []
    assert 0 <= moments[-1] <= 5
    assert lasted(rig, moment) <= 15  # nobody can say whether an order has had no answer


def test_a_short_outage_of_the_database_is_waited_out(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    rig.until(T + timedelta(minutes=2))
    works = rig.db._connection
    monkeypatch.setattr(
        rig.db, "_connection", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("locked"))
    )
    rig.wait(60)
    monkeypatch.setattr(rig.db, "_connection", works)
    rig.wait(10)
    assert rig.held() == ["XAUUSD"]
    assert rig.beat.status == "ok"


def test_in_a_dry_run_a_mistake_does_not_touch_the_broker(make, monkeypatch):
    rig = make()
    rig.study(trial(Wish(at="10:00")))
    alarm_clock(rig, T + timedelta(minutes=2), lambda: monkeypatch.setattr(switches, "killed", None))
    with suppress(TypeError):
        trader.run(rig.ctx, rig.market())
    assert rig.api.sent == []


# -- recorded prices -------------------------------------------------------------------------------


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    """Ten weeks of made-up gold in the store, quoted in cents, and an empty desk to play them to."""
    store = BarStore(tmp_path / "bars")
    prices = random_market(75, seed=5, start=datetime(2026, 8, 9, tzinfo=UTC))
    store.write("histdata", "XAUUSD", prices.with_columns(pl.col("^[ab][ohlc]$").round(2)))
    db = Database(tmp_path / "replay" / "desk.db")
    settings = Settings(
        home=tmp_path,
        risk=RiskLimits(capital=100_000, per_trade=0.0001, trades_per_day=40),  # no limit shall come between
    )
    yield Context(settings, Secrets(), db, store, ManualClock(T), tmp_path / "replay")
    db.close()


def euro(store: BarStore, *filters: pl.Expr) -> None:
    """The same ten weeks as euros, so that there is a second market."""
    prices = store.load("histdata", "XAUUSD").with_columns(pl.col("^[ab][ohlc]$") / 3000)
    store.write(MARKETS["EURUSD"].feed, "EURUSD", prices.filter(*filters))


def play(ctx, start, days):
    recording = trader.prepare(ctx, start=start, days=days)
    trader.replay(ctx, recording, speed=0)
    return recording


def test_the_desk_makes_exactly_the_trades_of_the_lab(recorded, monkeypatch):
    """The same prices give the same trades, whether the lab counts or the whole desk trades.

    One case is left out by the choice of the prices: a stop that is hit in the very minute in which the
    next signal arrives. The lab takes that signal, while a replay looks once a minute and is late for it.
    """
    coin = trial(Coin())
    monkeypatch.setattr(registry, "trials", lambda: (coin,))
    published({coin: "APPROVED"}, recorded.settings.home)
    # an order cannot carry a stop measured from a fill that nobody knows yet, so no slippage here
    monkeypatch.setattr(paper, "FillModel", lambda: FillModel(entry_slippage=0.0))
    first, last = date(2026, 10, 13), date(2026, 10, 15)
    play(recorded, first, 3)

    m1 = recorded.store.load("histdata", "XAUUSD")
    bars = resample(m1, "XAUUSD", 15)
    plan = avoid(bars, Coin().decide(bars), windows(official()))  # with an inflation report on the 14th
    fills = FillModel(entry_slippage=0.0, commission_bp=MARKETS["XAUUSD"].commission_bp)
    trades = simulate(Minutes.of(m1), bars, plan, fills)
    trades = trades.where((trades.day >= first.toordinal()) & (trades.day <= last.toordinal()))
    expected = [
        (iso(from_micros(t.item())), int(side), round(entry, 6), iso(from_micros(e.item())), str(reason))
        for t, side, entry, e, reason in zip(
            trades.signal_time, trades.side, trades.entry, trades.exit_time, trades.reason, strict=True
        )
    ]
    made = recorded.db.query("SELECT * FROM intents ORDER BY signal_time")
    found = [
        (r["signal_time"], r["side"], round(r["fill_price"], 6), r["close_time"][:16], r["exit_reason"])
        for r in made
    ]
    assert found == [(*row[:3], row[3][:16], row[4]) for row in expected]
    assert len(made) > 40
    assert {r["exit_reason"] for r in made} == {"STOP", "TARGET", "TIME", "SIGNAL", "END_OF_DAY"}
    assert [r["close_price"] for r in made] == pytest.approx(trades.exit.tolist())
    assert [r["net"] / r["risk_money"] for r in made] == pytest.approx(trades.r.tolist(), abs=0.01)
    seen = board.read(recorded.db, board.AccountView)
    assert seen is not None
    assert seen.value.server == "symulacja 100000.00 USD"


def test_a_short_hole_in_one_market_costs_a_replay_no_signal_of_another(recorded, monkeypatch):
    """The desk waits some seconds for what a held market says of the same bar. A replay looks once a minute,
    and by then the signal would be too old.
    """
    early = trial(Wish(at="10:00", hold="15:00", stop=0.05), name="early", market="EURUSD")
    late = trial(Wish(at="11:00", hold="15:00"), name="late")
    monkeypatch.setattr(registry, "trials", lambda: (early, late))
    published(dict.fromkeys((early, late), "APPROVED"), recorded.settings.home)
    eleven = datetime(2026, 10, 13, 15, tzinfo=UTC)  # by the clocks of New York
    hole = pl.col("t").is_between(eleven - timedelta(minutes=2), eleven + timedelta(minutes=2))
    euro(recorded.store, ~hole)
    limits = RiskLimits(capital=100_000, per_trade=0.001)  # room for both of them at once
    settings = recorded.settings.model_copy(update={"risk": limits})
    play(replace(recorded, settings=settings), eleven.date(), 1)
    taken = recorded.db.query("SELECT market, signal_time FROM intents ORDER BY signal_time")
    assert [(r["market"], r["signal_time"][11:16]) for r in taken] == [
        ("EURUSD", "14:00"),
        ("XAUUSD", "15:00"),
    ]


def test_a_replay_has_its_whole_history_at_once(recorded, monkeypatch):
    """A terminal may need a minute for each piece of it. The looks of a replay are further apart."""
    monkeypatch.setattr(history, "_PIECE", timedelta(days=7))
    long, short = trial(Wish(memory=60), name="long"), trial(Wish(memory=10), name="short", market="EURUSD")
    monkeypatch.setattr(registry, "trials", lambda: (long, short))
    published(dict.fromkeys((long, short), "APPROVED"), recorded.settings.home)
    euro(recorded.store)
    play(recorded, date(2026, 10, 20), 1)
    assert recorded.db.events(ref="phone:history") == []


def test_a_replay_can_be_told_from_real_trading_and_leaves_nothing_open(recorded, monkeypatch):
    wish = trial(Wish(hold="17:00"))
    monkeypatch.setattr(registry, "trials", lambda: (wish,))
    published({wish: "EXPERIMENT"}, recorded.settings.home)
    recorded = replace(recorded, settings=Settings(home=recorded.settings.home))
    play(recorded, date(2026, 10, 12), 1)
    db = recorded.db
    seen = board.read(db, board.AccountView)
    assert seen is not None
    assert (seen.value.source, seen.value.server, seen.value.is_demo) == (
        "replay",
        "symulacja 1000.00 USD",
        False,
    )
    assert db.query("SELECT * FROM intents")
    assert db.query("SELECT * FROM intents WHERE state != 'CLOSED'") == []
    assert db.one("SELECT max(ts) AS t FROM equity")["t"] < "2026-10-12T21:01"
    with pytest.raises(ValueError, match="juz inne odtwarzanie"):
        trader.prepare(recorded, start=date(2026, 10, 13), days=1)


def test_the_server_can_replay_the_prices_of_its_own_broker(recorded, monkeypatch, tmp_path):
    """It has no files of the lab, or old ones, and its owner may have had to spell a name of the broker."""
    wish = trial(Wish(hold="17:00"))
    monkeypatch.setattr(registry, "trials", lambda: (wish,))
    published({wish: "EXPERIMENT"}, recorded.settings.home)
    store = recorded.store
    prices = store.load("histdata", "XAUUSD")
    store.write(BROKER, "XAUUSD", prices.with_columns(pl.col("^[ab][ohlc]$") + 1000))
    (store.root / "histdata" / "XAUUSD" / "2026-10.parquet").unlink()
    own = recorded.settings.model_copy(update={"symbols": {"XAUUSD": "Kruszec"}})
    recording = play(replace(recorded, settings=own), date(2026, 10, 12), 1)
    assert recording.feed == BROKER
    fills = [r["fill_price"] for r in recorded.db.query("SELECT fill_price FROM intents")]
    assert fills
    assert min(fills) > prices["ah"].max()
    [*_, first] = recorded.db.events(kind="system")
    assert "notowania brokera" in first.payload["message"]
    # its journal can be laid beside that of the desk, here one that has heard nothing in this time
    begin = opening(recording.sessions[0])
    with Database(tmp_path / "deaf.db") as deaf:
        equity(deaf, begin, 1000)
        found = compare(recorded.db.path, deaf.path, begin, begin + timedelta(days=1))
    assert len(found.alone) == len(recorded.db.events(kind="gate"))
    assert {(s.market, s.strategy, s.side) for s in found.alone} == {("XAUUSD", wish.id, 1)}


def test_a_replay_knows_its_strategies_from_the_first_moment_on(recorded, monkeypatch):
    """One that is noted later counts as unknown until then when the signals are compared with the desk's."""
    wish = trial(Wish())
    monkeypatch.setattr(registry, "trials", lambda: (wish,))
    published({wish: "EXPERIMENT"}, recorded.settings.home)
    trader.prepare(recorded, start=date(2026, 10, 12), days=3)
    assert [e.ts for e in recorded.db.events(kind="strategy")] == [opening(date(2026, 10, 12))]


@pytest.mark.parametrize(
    ("now", "start", "said"),
    [
        ("2026-10-12T20:59", "2026-10-12", "od 2026-10-12 nie ma jeszcze zakonczonej sesji. Wpisz wczesn"),
        (
            "2026-10-13T20:59",
            "2026-10-12",
            "zakonczonych sesji od 2026-10-12 jest dopiero: 1. Wpisz --days 1",
        ),
        (
            "2027-01-02T12:00",
            "2026-12-28",
            "zakonczonych sesji od 2026-12-28 jest dopiero: 4. Wpisz --days 4",
        ),
    ],
    ids=["none", "one", "the week of New Year"],
)
def test_only_sessions_that_are_over_can_be_replayed(recorded, now, start, said):
    """The collector goes on writing: a day that still runs would end with the last price it has by now."""
    recorded = replace(recorded, clock=ManualClock(datetime.fromisoformat(f"{now}+00:00")))
    with pytest.raises(ValueError, match=said):
        trader.prepare(recorded, start=date.fromisoformat(start), days=5)


@pytest.mark.parametrize(
    ("start", "days", "missing"),
    [(date(2009, 6, 1), 2, "2009-06-01"), (date(2026, 10, 21), 5, "2026-10-26")],
    ids=["none", "not all"],
)
def test_days_without_recorded_prices_are_no_result(recorded, monkeypatch, start, days, missing):
    wish = trial(Wish())
    monkeypatch.setattr(registry, "trials", lambda: (wish,))
    published({wish: "APPROVED"}, recorded.settings.home)
    with pytest.raises(ValueError, match=f"{missing}.* od 2026-08 do 2026-10"):
        trader.prepare(recorded, start=start, days=days)


def test_a_replay_without_a_study_or_without_prices_says_what_is_missing(recorded, monkeypatch):
    with pytest.raises(ValueError, match="brakuje wynikow badania"):
        trader.prepare(recorded, start=date(2026, 10, 12), days=1)
    silver = trial(Wish(), market="XAGUSD")
    monkeypatch.setattr(registry, "trials", lambda: (silver,))
    published({silver: "APPROVED"}, recorded.settings.home)
    with pytest.raises(ValueError, match="danych rynkow"):
        trader.prepare(recorded, start=date(2026, 10, 12), days=1)


# -- what the broker charges and what the study has paid -------------------------------------------


def paid_by_the_hour(rig: Rig, **more) -> None:
    """The study has paid as many basis points as the hour in New York says."""
    wishes.measured(rig.home, paid={"XAUUSD": [float(hour) for hour in range(24)]}, **more)


def test_a_trade_remembers_the_spread_of_the_broker_beside_that_of_the_study(rig):
    paid_by_the_hour(rig)
    rig.start()  # a new day reads it
    rig.until(T + timedelta(minutes=1), every=1)
    context = json.loads(rig.trade["context"])
    assert context["quote_spread"] == pytest.approx(0.18)
    assert context["study_spread"] == pytest.approx(10 / 1e4 * 3600.09)  # ten o'clock in New York
    assert context["regime"]  # what the strategy has written down is still there
    rig.until(at("16:30"), every=60)
    [day] = performance.days(rig.db, Mode.DEMO, T.date(), 1)
    assert day.trades == 1
    found = performance.costs(rig.db, Mode.DEMO, T.date(), 20)
    assert found.trades == 1
    assert found.spread / found.studied_spread == pytest.approx(0.18 / 3.60009)


@pytest.mark.parametrize("trouble", ["missing", "of another study", "nothing paid"])
def test_without_the_costs_of_the_study_a_trade_is_made_and_nothing_is_said_about_them(rig, trouble):
    if trouble == "of another study":
        paid_by_the_hour(rig, code="aaaaaaaaaaaaaaaa")
    elif trouble == "nothing paid":
        wishes.measured(rig.home, paid={"XAUUSD": [0.0] * 24})
    rig.start()
    rig.until(at("16:30"), every=60)
    assert not json.loads(rig.trade["context"]).keys() & {"quote_spread", "study_spread"}
    assert performance.costs(rig.db, Mode.DEMO, T.date(), 20) is None
