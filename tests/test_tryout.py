"""One small order on the demo account, on a broker that misbehaves on demand."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from desk import switches, tryout
from desk.broker.base import BrokerError
from desk.broker.mt5 import Mt5Broker
from desk.clock import SERVER_ZONES
from desk.config import BrokerSettings
from desk.context import Context, open_context
from desk.domain import Check, Mode
from desk.execution import Executor, Exit
from desk.store.db import Database
from tests.broker.fake_mt5 import FakeMt5, ManualClock
from tests.factories import intent

#: Tuesday, 10:00 New York
NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
LOGIN, SERVER = 5_012_345, "Broker-Demo"
MAGIC = 26_122_200


class Trial:
    """A connected demo account with 1000 dollars and gold at 3600.00 / 3600.18."""

    def __init__(self, ctx: Context, clock: ManualClock) -> None:
        self.ctx, self.clock, self.api = ctx, clock, FakeMt5(clock)
        self.broker = Mt5Broker(ctx.settings.broker, clock, self.api)
        self.told: list[Check] = []

    def __call__(self, market: str = "") -> bool:
        self.told = []
        passed = tryout.attempt(self.ctx, self.broker, self.told.append, market=market)
        assert all(c.ok for c in self.told[:-1])  # it ends with the first step that fails
        assert passed == all(c.ok for c in self.told)
        for check in self.told:
            assert check.detail == " ".join(check.detail.split()) != ""  # one line
            assert check.detail.isascii()
            assert str(LOGIN) not in check.detail
        return passed

    def refusal(self, market: str = "") -> str:
        """Why nothing was sent."""
        sent = len(self.api.sent)
        assert not self(market)
        assert len(self.api.sent) == sent
        assert self.positions == ()
        return f"{self.told[-1].name}: {self.told[-1].detail}"

    def failure(self, market: str = "") -> str:
        """What went wrong with an order that was sent."""
        sent = len(self.api.sent)
        assert not self(market)
        assert len(self.api.sent) > sent
        return f"{self.told[-1].name}: {self.told[-1].detail}"

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.told]

    @property
    def said(self) -> str:
        return "\n".join(c.detail for c in self.told)

    @property
    def positions(self) -> tuple[object, ...]:
        return self.api.positions_get() or ()

    @property
    def known(self) -> bool:
        """Does the desk remember a successful trial on this account?"""
        return tryout.passed(self.ctx)


@pytest.fixture
def trial(tmp_path: Path) -> Iterator[Trial]:
    config = tmp_path / "config" / "desk.toml"
    config.parent.mkdir()
    config.write_text(f'[broker]\nlogin = {LOGIN}\nserver = "{SERVER}"\n', encoding="utf-8")
    clock = ManualClock(NOW)
    with open_context(config, clock=clock) as ctx:
        yield Trial(ctx, clock)


# -- all is well -----------------------------------------------------------------------------------


def test_the_smallest_position_is_opened_with_a_stop_and_closed_at_once(trial):
    assert trial()
    assert trial.names == ["account", "market", "size", "open", "position", "close", "result"]
    opening, closing = trial.api.sent
    assert (opening["symbol"], opening["volume"], opening["magic"]) == ("XAUUSD", 0.01, MAGIC)
    assert opening["position"] == 0
    assert opening["sl"] == pytest.approx(3600.18 - 2.25)  # nine tenths of the 2.50 that a trade may risk
    assert opening["deviation"] == 22  # and the price may slip by a tenth of that way
    assert closing["position"] > 0
    assert trial.positions == ()
    assert trial.clock.now() - NOW < timedelta(seconds=5)


def test_the_account_and_the_costs_are_named(trial):
    trial.api.commission = 3.0
    assert trial()
    assert "1000.00 USD" in trial.told[0].detail
    assert "XAUUSD" in trial.told[1].detail
    assert "0.01 lota" in trial.told[2].detail
    assert "2.25 USD" in trial.told[2].detail
    assert "3597.93" in trial.told[4].detail
    assert "-0.24 USD" in trial.told[-1].detail  # 0.18 of spread and twice 0.03 of commission
    assert "-0.06" in trial.told[-1].detail


def test_the_trial_plays_with_the_same_part_of_the_account_as_the_desk(trial):
    risk = trial.ctx.settings.risk.model_copy(update={"capital": 1000.0})
    trial.ctx = replace(trial.ctx, settings=trial.ctx.settings.model_copy(update={"risk": risk}))
    trial.api.account["balance"] = 50_000.0
    assert trial()
    assert trial.api.sent[0]["sl"] == pytest.approx(3600.18 - 2.25)
    assert "saldo 50000.00 USD" in trial.told[0].detail
    trial.api.account["leverage"] = 7
    assert "depozyt 514.31 USD to za duzo" in trial.refusal("XAUUSD")


def test_a_large_account_risks_no_more_than_a_small_one(trial):
    trial.api.account["balance"] = 1_000_000.0
    assert trial()
    assert trial.api.sent[0]["volume"] == 0.01
    # the stop is wide, but no wider than half a percent of the price
    assert trial.api.sent[0]["sl"] == pytest.approx(3600.18 - 18.0, abs=0.011)


def test_the_results_of_the_desk_stay_clean(trial):
    assert trial()
    assert trial.ctx.db.query("SELECT * FROM intents") == []
    assert trial.ctx.db.query("SELECT * FROM risk_state") == []
    assert trial.ctx.db.events(kind="order") == []
    [event] = trial.ctx.db.events(kind="control")
    assert event.ref == "try-order"
    assert "XAUUSD" in str(event.payload)
    assert str(LOGIN) not in str(event.payload)


def test_a_success_counts_for_this_account_only(trial):
    trial.broker.connect()
    assert not trial.known
    assert trial()
    assert trial.known
    chosen = trial.ctx.settings.broker
    # the second one ends with the same two digits, which is all that is shown of a number
    for change in ({"login": LOGIN + 1}, {"login": LOGIN + 100}, {"server": "Broker-Demo2"}):
        other = trial.ctx.settings.model_copy(update={"broker": chosen.model_copy(update=change)})
        assert not tryout.passed(replace(trial.ctx, settings=other))


def test_it_can_be_repeated(trial):
    assert trial()
    trial.clock.advance(minutes=1)
    assert trial()
    assert len(trial.api.sent) == 4


# -- the choice of the market ----------------------------------------------------------------------


def test_a_market_can_be_asked_for(trial):
    assert trial("EURUSD")
    assert [order["symbol"] for order in trial.api.sent] == ["EURUSD", "EURUSD"]


def test_another_market_is_tried_when_gold_is_too_big_for_the_account(trial):
    trial.api.symbols["XAUUSD"]["volume_min"] = 1.0
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"
    assert "XAUUSD" in trial.told[1].detail  # and it is told why
    assert "ryzykuje" in trial.told[1].detail


def test_currencies_come_right_after_gold(trial):
    trial.api.add("US500", 6000.0, contract=1.0)
    trial.api.add("SILVER", 40.0, contract=50.0)
    trial.api.symbols["XAUUSD"]["volume_min"] = 1.0
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"


@pytest.mark.parametrize("name", ["eurusd", "EURUSD.pro"])
def test_a_market_may_be_called_by_the_name_of_a_broker(trial, name):
    assert trial(name)
    assert trial.api.sent[0]["symbol"] == "EURUSD"


def test_another_market_is_tried_when_the_broker_does_not_answer_about_gold(trial):
    margin = trial.broker.margin

    def broken(symbol, *order):
        if symbol == "XAUUSD":
            raise BrokerError("depozyt: brak odpowiedzi")
        return margin(symbol, *order)

    trial.broker.margin = broken
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"
    assert "brak odpowiedzi" in trial.told[1].detail


def test_another_market_is_tried_when_gold_has_no_quotes(trial):
    trial.api.freeze("XAUUSD")
    trial.clock.advance(minutes=1)
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"


def test_a_quiet_moment_is_waited_out(trial):
    trial.broker.connect()
    trial.api.freeze("XAUUSD")
    trial.clock.advance(seconds=11)
    sleep = trial.clock.sleep

    def sleep_until_a_quote_comes(seconds: float) -> None:
        sleep(seconds)
        if trial.clock.now() - NOW >= timedelta(seconds=26):  # the adapter itself has listened for ten
            trial.api.thaw()

    trial.clock.sleep = sleep_until_a_quote_comes
    assert trial()
    assert trial.api.sent[0]["symbol"] == "XAUUSD"


def test_nothing_is_sent_when_every_position_is_too_big(trial):
    for symbol in trial.api.symbols.values():
        symbol["volume_min"] = 10.0
    said = trial.refusal()
    assert said.startswith("market: ")
    assert "XAUUSD" in said
    assert "EURUSD" in said


def test_the_broker_may_ask_for_a_distant_stop(trial):
    trial.api.symbols["XAUUSD"]["trade_stops_level"] = 100  # one dollar
    assert trial()
    assert trial.api.sent[0]["symbol"] == "XAUUSD"
    trial.api.symbols["XAUUSD"]["trade_stops_level"] = 200  # two dollars are too near to 2.25
    assert trial()
    assert trial.api.sent[2]["symbol"] == "EURUSD"


@pytest.mark.parametrize("terms", [{"spread": 50}, {"trade_tick_size": 0.25, "trade_tick_value": 25.0}])
def test_a_stop_that_would_be_too_near_for_the_market_is_not_used(trial, terms):
    """Five spreads or ten ticks are 2.50 dollars here, and gold has no more than 2.25."""
    trial.api.add("XAUUSD", 3600.0, **terms)
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"
    assert "ryzykuje 2.50 USD, dozwolone 2.25" in trial.told[1].detail


def test_money_that_is_only_lent_does_not_count(trial):
    """The credit of a bonus is a part of the equity."""
    account = trial.broker.account
    trial.broker.account = lambda: replace(account(), equity=1500.0)
    assert trial()
    assert trial.api.sent[0]["sl"] == pytest.approx(3600.18 - 2.25)


def test_what_is_gone_from_the_equity_does_not_count(trial):
    account = trial.broker.account
    trial.broker.account = lambda: replace(account(), equity=800.0)
    assert trial()
    assert trial.api.sent[0]["sl"] == pytest.approx(3600.18 - 1.80)


@pytest.mark.parametrize("market", ["GRXEUR", "BITCOIN"])
def test_a_market_that_is_not_there_is_refused(trial, market):
    assert market in trial.refusal(market)


# -- reasons not to send anything ------------------------------------------------------------------


def test_a_real_account_is_refused(trial):
    trial.api.account["trade_mode"] = trial.api.ACCOUNT_TRADE_MODE_REAL
    said = trial.refusal()
    assert said.startswith("account: ")
    assert "nie jest na pewno kontem demo" in said


def test_the_account_of_the_settings_is_the_only_one(trial):
    trial.api.account["login"] = LOGIN + 1
    assert trial.refusal().startswith("account: ")


@pytest.mark.parametrize("known", [{}, {"server": SERVER}])
def test_the_settings_have_to_name_the_account(tmp_path, known):
    """Without a number the adapter takes any account that it finds."""
    with open_context(tmp_path / "none.toml", clock=ManualClock(NOW)) as ctx:
        broker = BrokerSettings(**known)
        trial = Trial(replace(ctx, settings=ctx.settings.model_copy(update={"broker": broker})), ctx.clock)
        said = trial.refusal()
    assert said.startswith("account: ")
    assert "config/desk.toml" in said


def test_a_terminal_that_does_not_answer_is_named(trial):
    trial.api.start_error = -10005
    assert "-10005" in trial.refusal()


def test_a_terminal_without_a_server_is_named(trial):
    trial.api.disconnect()
    assert "serwer" in trial.refusal()


def test_algo_trading_has_to_be_on(trial):
    trial.api.terminal["trade_allowed"] = False
    assert "Algo Trading" in trial.refusal()


def test_the_password_of_an_investor_is_not_enough(trial):
    trial.api.account["trade_allowed"] = False
    assert "haslo inwestora" in trial.refusal()


def test_the_desk_must_not_be_trading_on_the_account(trial):
    switches.set_mode(trial.ctx.db, Mode.DEMO, actor="cli", now=NOW, reason="test")
    assert "desk mode dry" in trial.refusal()


@pytest.mark.parametrize("state", ["SENT", "UNKNOWN", "OPEN", "CLOSING"])
def test_unfinished_trades_of_the_desk_come_first(trial, state):
    intent(trial.ctx.db, mode="DEMO", state=state)
    assert "desk status" in trial.refusal()


def test_finished_and_simulated_trades_do_not_matter(trial):
    intent(trial.ctx.db, NOW, mode="DEMO")
    intent(trial.ctx.db, mode="DRY_RUN")
    assert trial()


@pytest.mark.parametrize("how", ["switch", "file"])
def test_the_kill_switch_holds_here_too(trial, how):
    if how == "switch":
        switches.kill(trial.ctx.db, trial.ctx.state_dir, actor="panel", now=NOW, reason="test")
    else:
        (trial.ctx.state_dir / "KILL").touch()
    assert "wylacznik awaryjny" in trial.refusal()


@pytest.mark.parametrize("magic", [0, MAGIC])
def test_an_account_with_positions_is_left_alone(trial, magic):
    trial.broker.connect()
    trial.api.order_send(
        {
            "action": 1, "symbol": "EURUSD", "volume": 0.02, "type": 0, "price": 1.08008, "sl": 1.07,
            "magic": magic, "type_filling": 1,
        }
    )  # fmt: skip
    assert len(trial.positions) == 1
    trial.api.sent.clear()
    assert not trial()
    assert trial.api.sent == []
    assert len(trial.positions) == 1
    assert "EURUSD 0.02" in trial.told[-1].detail


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 11, 14, 12, 0, tzinfo=UTC),  # a Saturday
        datetime(2026, 11, 10, 22, 30, tzinfo=UTC),  # the daily pause of gold
    ],
)
def test_a_closed_market_is_said_plainly(trial, now):
    trial.clock.time = now
    assert "zamkniety" in trial.refusal()


def test_no_quotes_at_all_is_said_plainly(trial):
    """A holiday that only the broker knows of."""
    trial.api.freeze()
    trial.clock.advance(hours=1)
    assert "notowan" in trial.refusal()


def test_contract_terms_that_contradict_the_calculator_are_refused(trial):
    loss = trial.broker.loss
    trial.broker.loss = lambda *order: loss(*order) * (2 if order[2] == 0.01 else 1)
    said = trial.refusal()
    assert said.startswith("size: ")
    assert "4.50 USD" in said
    assert "2.25" in said


def test_a_position_that_blocks_most_of_the_money_is_passed_over(trial):
    trial.api.account["leverage"] = 7  # an ounce of gold blocks 514 dollars of the 1000
    assert trial()
    assert trial.api.sent[0]["symbol"] == "EURUSD"
    assert "depozyt 514.31 USD" in trial.told[1].detail


@pytest.mark.parametrize("zone", ["UTC", "UTC+5"])
def test_nothing_is_sent_while_the_clock_of_the_server_is_misread(trial, zone):
    trial.broker.connect()
    trial.broker.connect = lambda: None
    trial.api.zone = SERVER_ZONES[zone]
    assert "notowan" in trial.refusal()


def test_a_refusal_before_the_order_does_not_undo_an_earlier_success(trial):
    assert trial()
    trial.clock.time = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    trial.refusal()
    assert trial.known


# -- trouble with the order ------------------------------------------------------------------------


def test_a_refused_order_ends_the_trial(trial):
    assert trial()
    trial.api.script(retcode=10030)
    said = trial.failure()
    assert said.startswith("open: ")
    assert "10030" in said
    assert trial.positions == ()
    assert not trial.known


def test_an_order_that_never_left_proves_nothing(trial):
    """Gold has moved on between two steps. The broker was not asked, so nothing is taken back."""
    assert trial()
    calculate = trial.api.order_calc_profit

    def moves(*args):
        found = calculate(*args)
        if trial.told[-1].name == "market":
            trial.api.price("XAUUSD", 3600.3)
        return found

    trial.api.order_calc_profit = moves
    said = trial.refusal()
    assert said.startswith("open: zlecenie nie wyszlo: ")
    assert "cena uciekla" in said
    assert "broker" not in said
    assert trial.known


def test_an_order_that_would_not_be_accepted_is_not_sent(trial):
    assert trial()
    trial.api._refusal = lambda request, *, sending: 10027
    said = trial.refusal()
    assert said.startswith("open: ")
    assert "10027" in said
    assert not trial.known


def test_an_answer_that_got_lost_is_made_up_for(trial):
    trial.broker.connect()
    trial.api.script(error=-10002, fills_after=20)
    assert trial()
    assert trial.positions == ()


def test_an_order_in_doubt_is_followed_up_by_the_next_trial(trial):
    trial.broker.connect()
    trial.api.script(retcode=10012, fills_after=1800)
    said = trial.failure()
    assert said.startswith("open: ")
    assert "desk try-order" in said  # it says what to do
    assert trial.clock.now() - NOW < timedelta(minutes=3)
    trial.clock.time = NOW + timedelta(minutes=31)
    assert len(trial.positions) == 1
    assert trial()
    assert trial.positions == ()
    assert "poprzedni" in trial.said


def test_an_order_still_in_doubt_keeps_the_next_trial_from_sending(trial):
    trial.broker.connect()
    trial.api.script(retcode=10012, fills_after=1800)
    trial.failure()
    trial.clock.advance(minutes=1)
    said = trial.refusal()
    assert "poprzednia proba jest nierozstrzygnieta" in said
    assert "sprobuj za godzine" in said


def test_a_position_without_its_stop_is_closed_and_fails(trial):
    trade = trial.api._trade
    trial.api._trade = lambda request, moment: trade(request | {"sl": 0.0}, moment)
    said = trial.failure()
    assert "stop loss" in said
    assert trial.positions == ()


def test_closing_is_repeated_until_it_works(trial):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    trial.api.script(retcode=10021)  # no quotes to process the request
    trial.api.script(retcode=10004)
    assert trial()
    assert len(trial.api.sent) == 4
    assert trial.positions == ()


def test_a_position_that_cannot_be_closed_is_shouted_about(trial):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    for _ in range(100):
        trial.api.script(retcode=10021)
    said = trial.failure()
    assert said.startswith("close: ")
    assert "OTWARTA" in said
    assert "XAUUSD 0.01" in said
    assert "3597.93" in said  # where its stop is
    assert trial.clock.now() - NOW < timedelta(minutes=4)
    [alarm] = trial.ctx.db.events(min_severity="critical")
    assert "XAUUSD 0.01" in alarm.payload["message"]


def test_a_terminal_that_dies_after_the_order_leaves_a_warning(trial):
    trial.broker.connect()
    send, reason, asked = trial.api.order_send, trial.api.last_error, []

    def last(request):
        answer = send(request)
        trial.api.kill()
        return answer

    trial.api.order_send = last
    trial.api.last_error = lambda: asked.append(trial.clock.now()) or reason()
    said = trial.failure()
    assert "OTWARTA: nie wiadomo, bo " in said
    assert 10 < len(asked) < 1000  # patiently
    [alarm] = trial.ctx.db.events(min_severity="critical")
    assert "OTWARTA" in alarm.payload["message"]


def test_a_position_left_open_is_closed_by_the_next_trial(trial):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    for _ in range(100):
        trial.api.script(retcode=10021)
    trial.failure()
    trial.api._scripts.clear()
    trial.clock.advance(minutes=10)
    assert trial()
    assert trial.positions == ()
    assert "poprzedni" in trial.said


def test_a_position_that_still_cannot_be_closed_is_no_ground_for_another(trial):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    for _ in range(500):
        trial.api.script(retcode=10021)
    trial.failure()
    trial.clock.advance(minutes=1)
    said = trial.failure()
    assert said.startswith("account: nie udaje sie zamknac pozycji poprzedniej proby")
    assert "telefonie" in said  # where it can be closed by hand
    assert all(order["position"] for order in trial.api.sent[1:])


def test_a_position_of_somebody_else_is_not_taken_for_the_one_left_open(trial):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    for _ in range(100):
        trial.api.script(retcode=10021)
    trial.failure()
    trial.api._scripts.clear()
    trial.api.order_send(
        {
            "action": 1, "symbol": "XAUUSD", "volume": 0.03, "type": 0, "price": 3600.18, "sl": 3500.0,
            "magic": 0, "type_filling": 1,
        }
    )  # fmt: skip
    trial.api.sent.clear()
    assert not trial()
    assert trial.api.sent == []
    assert "XAUUSD 0.03" in trial.told[-1].detail
    assert "0.01" not in trial.told[-1].detail


@pytest.mark.parametrize("moment", ["while it opens", "before it is shown", "while it closes"])
def test_breaking_it_off_closes_the_position(trial, moment):
    trial.broker.connect()
    trial.api.script(retcode=10009)
    if moment == "while it closes":
        trial.api.script(retcode=10021)
    else:
        trial.api.lag = 3.0

    def broken_off(seconds: float) -> None:
        sleep(seconds)
        if trial.api.sent:
            trial.clock.sleep = sleep
            trial.api.lag = 0.0 if moment == "while it opens" else trial.api.lag
            raise KeyboardInterrupt

    sleep, trial.clock.sleep = trial.clock.sleep, broken_off
    with pytest.raises(KeyboardInterrupt):
        trial()
    trial.clock.advance(seconds=5)
    assert 2 <= len(trial.api.sent) <= 4  # not one after another for as long as the old list is shown
    assert trial.positions == ()
    assert not trial.known


def test_a_program_that_died_in_the_middle_is_made_up_for(trial, monkeypatch):
    def die(*_: object) -> None:
        raise SystemExit

    trial.broker.connect()
    monkeypatch.setattr(Executor, "close", die)
    monkeypatch.setattr(Exit, "step", die)
    with pytest.raises(SystemExit):
        trial()
    assert len(trial.positions) == 1
    monkeypatch.undo()
    trial.clock.advance(minutes=2)
    assert trial()
    assert trial.positions == ()
    assert "poprzedni" in trial.said


def strange_times(trial: Trial) -> None:
    """The last step, about the result, will fail."""
    trial.broker.connect()
    book = trial.api._book
    trial.api._book = lambda moment, **deal: book(moment + timedelta(seconds=90), **deal)


def test_deals_at_a_strange_time_fail(trial):
    strange_times(trial)
    said = trial.failure()
    assert said.startswith("result: ")
    assert "+90 s" in said
    assert trial.positions == ()


def test_money_that_does_not_add_up_fails(trial):
    trial.broker.connect()
    result = trial.api._result
    trial.api._result = lambda *a: result(*a) * 10
    trial.api.order_calc_profit = lambda *a: result("XAUUSD", 1 if a[0] == 0 else -1, *a[2:])
    said = trial.failure()
    assert said.startswith("result: ")
    assert "-1.80" in said
    assert "-0.18" in said
    assert "OTWARTA" not in said


def test_a_position_that_a_person_opens_meanwhile_is_not_ours(trial):
    def tell(check: Check) -> None:
        trial.told.append(check)
        if check.name == "close":
            trial.api.order_send(
                {
                    "action": 1, "symbol": "XAUUSD", "volume": 0.03, "type": 0, "price": 3600.18, "sl": 0.0,
                    "magic": 0, "type_filling": 1,
                }
            )  # fmt: skip

    strange_times(trial)
    assert not tryout.attempt(trial.ctx, trial.broker, tell)
    assert "OTWARTA" not in trial.told[-1].detail
    assert len(trial.positions) == 1


def test_books_of_a_trial_live_beside_the_database(trial):
    assert trial()
    with Database(trial.ctx.state_dir / "try-order" / "desk.db") as db:
        [row] = db.query("SELECT * FROM intents")
    assert (row["state"], row["mode"], row["strategy_id"]) == ("CLOSED", "DEMO", "proba")
