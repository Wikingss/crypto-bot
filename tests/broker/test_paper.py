"""The simulated account of DRY_RUN and the market made of recorded prices that feeds it in a replay."""

from collections import deque
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import count, takewhile

import polars as pl
import pytest

from desk.broker.base import BrokerError
from desk.broker.mt5 import Mt5Broker
from desk.broker.paper import PaperBroker
from desk.broker.replay import ReplayClock, ReplayMarket
from desk.data.barstore import BarStore
from desk.data.schema import BAR_SCHEMA
from desk.domain import OrderRequest, OrderResult, Outcome, Side
from desk.store.db import Database
from tests.broker.fake_mt5 import CHOSEN, FakeMt5, ManualClock

#: Wednesday 14 January 2026, 10:00 New York
T0 = datetime(2026, 1, 14, 15, tzinfo=UTC)
SPREAD = 0.4
FLAT = (4000.0, 4000.0, 4000.0, 4000.0)


def bars(rows, start=T0, spread=SPREAD):
    """Bid prices (open, high, low, close), one row per minute; None is a minute without quotes."""
    return pl.DataFrame(
        [
            {
                "t": start + timedelta(minutes=i),
                **dict(zip(("bo", "bh", "bl", "bc"), row, strict=True)),
                **dict(zip(("ao", "ah", "al", "ac"), (x + spread for x in row), strict=True)),
                "sp": spread,
                "n": 1,
            }
            for i, row in enumerate(rows)
            if row
        ],
        schema=BAR_SCHEMA,
    )


class World:
    """Recorded gold prices, a clock and a paper account on top of them."""

    def __init__(self, folder, rows, *, symbol="XAUUSD", feed="histdata", spread=SPREAD, **options):
        self.store = BarStore(folder / "bars")
        self.store.write(feed, symbol, rows if isinstance(rows, pl.DataFrame) else bars(rows, spread=spread))
        self.clock = ReplayClock(T0 + timedelta(seconds=2))
        self.market = ReplayMarket(self.store, self.clock, [symbol], date(2026, 1, 14))
        self.db = Database(folder / "desk.db")
        self.options = {"start": 1000.0, "currency": "USD", "commission_bp": {}, **options}
        self.symbol = symbol
        self.broker = self.restart()

    def restart(self, **options) -> PaperBroker:
        self.options |= options
        self.broker = PaperBroker(self.market, self.db, self.clock, **self.options)
        return self.broker

    def wait(self, minutes):
        self.clock.sleep(60 * minutes)

    def order(
        self, side=Side.LONG, volume=0.25, sl=3990.0, tp=0.0, ticket=None, intent="abc"
    ) -> OrderRequest:
        order = OrderRequest(intent, self.symbol, side, volume, sl, tp, 100, 7, close_ticket=ticket)
        if ticket is not None:
            return order
        price = self.market.quote(self.symbol).entry_price(side)
        return replace(order, price=price, expires=self.clock.now() + timedelta(minutes=1))


class Live(World):
    """The same account on the prices of a terminal, which also shows the minute that is still running."""

    def __init__(self, folder, rows, *, symbol="XAUUSD", spread=SPREAD, **options):
        self.clock = ManualClock(T0 + timedelta(seconds=2))
        self.api = FakeMt5(self.clock)
        self.api.add("XAUUSD", 4000.0, spread=40, contract=1.0)
        self.market = Mt5Broker(CHOSEN, self.clock, self.api)
        self.market.connect()  # learns the server's time from the prices of many days
        self.api.history(symbol, bars(rows, spread=spread))
        self.db = Database(folder / "desk.db")
        self.options = {"start": 1000.0, "currency": "USD", "commission_bp": {}, **options}
        self.symbol = symbol
        self.broker = self.restart()


@pytest.fixture
def world(tmp_path):
    made = []

    def build(rows, *, kind=World, **options):
        made.append(kind(tmp_path, rows, **options))
        return made[-1]

    yield build
    for w in made:
        w.db.close()


# -- recorded prices ---------------------------------------------------------------------------


def test_the_price_of_a_running_minute_is_its_opening_price(world):
    w = world([FLAT, (4001.0, 4050.0, 3950.0, 4040.0)])
    w.wait(1)
    quote = w.market.quote("XAUUSD")
    assert (quote.bid, quote.ask) == (4001.0, 4001.4)
    assert quote.time == w.clock.now()


def test_in_a_pause_the_last_price_gets_older(world):
    w = world([(4000.0, 4002.0, 4000.0, 4002.0), None, None])
    w.wait(2)
    quote = w.market.quote("XAUUSD")
    assert (quote.bid, quote.time) == (4002.0, T0 + timedelta(minutes=1))


def test_before_the_first_price_there_is_no_quote(world):
    w = world([None, FLAT])
    with pytest.raises(BrokerError, match="XAUUSD"):
        w.market.quote("XAUUSD")
    with pytest.raises(BrokerError, match="EURUSD"):
        w.market.quote("EURUSD")


def test_only_finished_minutes_are_shown_and_never_the_future(world):
    w = world([FLAT] * 10)
    w.wait(3)
    seen = w.market.minutes("XAUUSD", T0, T0 + timedelta(hours=1))
    assert seen["t"].to_list() == [T0 + timedelta(minutes=i) for i in range(3)]
    assert w.market.minutes("XAUUSD", T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)).height == 1


# -- the simulated account -----------------------------------------------------------------------


def test_it_is_never_taken_for_a_demo_account(world):
    account = world([FLAT]).broker.account()
    assert (account.is_demo, account.login, account.server) == (False, 0, "symulacja 1000.00 USD")
    assert (account.balance, account.equity, account.currency) == (1000.0, 1000.0, "USD")


def test_a_purchase_pays_the_ask_and_a_quarter_of_the_spread(world):
    w = world([FLAT] * 5)
    result = w.broker.send(w.order())
    assert result.outcome is Outcome.FILLED
    assert result.price == pytest.approx(4000.4 + 0.1)
    [position] = w.broker.positions()
    assert (position.identifier, position.comment, position.magic) == (result.order, "abc", 7)
    assert (position.side, position.volume, position.sl) == (Side.LONG, 0.25, 3990.0)
    # closing now would sell at the bid: half a dollar an ounce below the entry
    assert position.profit == pytest.approx(-0.5 * 0.25)
    assert w.broker.account().equity == pytest.approx(1000.0 - 0.125)
    [deal] = w.broker.deals(T0, T0 + timedelta(minutes=1))
    assert (deal.is_entry, deal.position_id, deal.profit) == (True, position.identifier, 0.0)


@pytest.mark.parametrize("question", ["account", "minutes"])
def test_an_entry_that_is_called_off_during_the_last_questions_is_not_made(world, question):
    """As by the real one, which asks for that last of all."""
    w = world([FLAT] * 5)
    order, pressed, ask = w.order(), [], getattr(w.broker, question)

    def slow(*args):
        pressed.append(True)
        return ask(*args)

    setattr(w.broker, question, slow)
    answer = w.broker.send(replace(order, called_off=lambda: "wylacznik" if pressed else ""))
    assert (answer.outcome, answer.message) == (Outcome.REJECTED, "nie wyslano, wylacznik")
    assert w.broker.positions() == []


@pytest.mark.parametrize(
    ("side", "stop", "row", "out"),
    [
        (Side.LONG, 3990.0, (4000.0, 4000.0, 3989.0, 3995.0), 3990.0 - 0.2),
        (Side.SHORT, 4010.0, (4000.0, 4009.7, 4000.0, 4001.0), 4010.0 + 0.2),  # the ask reached it
        (Side.LONG, 3990.0, (3980.0, 3985.0, 3980.0, 3985.0), 3980.0 - 0.2),  # the market jumped over it
        (Side.LONG, 3990.0, (4000.0, 4000.0, 3990.0, 3995.0), 3990.0 - 0.2),  # touched and no more
    ],
)
def test_a_stop_is_filled_worse_than_it_was_placed(world, side, stop, row, out):
    w = world([FLAT, FLAT, row, FLAT])
    entry = w.broker.send(w.order(side, sl=stop)).price
    w.wait(2)
    assert len(w.broker.positions()) == 1
    w.wait(1)
    assert w.broker.positions() == []
    _, deal = w.broker.deals(T0, w.clock.now())
    assert (deal.reason, deal.is_entry, deal.time) == ("SL", False, T0 + timedelta(minutes=2))
    assert deal.price == pytest.approx(out)
    assert deal.profit == pytest.approx((out - entry) * side * 0.25)
    assert w.broker.account().balance == pytest.approx(1000 + deal.profit)


@pytest.mark.parametrize("high", [4012.0, 4010.0])
def test_a_target_is_filled_at_its_price(world, high):
    w = world([FLAT, (4000.0, high, 4000.0, 4005.0), FLAT])
    w.broker.send(w.order(tp=4010.0))
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].price == 4010.0
    assert w.broker.deals(T0, w.clock.now())[-1].reason == "TP"


def test_a_short_pays_the_widest_spread_that_the_minute_has_shown(world):
    """The recorded spread is the usual one of the minute, and at its opening it was wider."""
    wide = pl.col("t") == T0 + timedelta(minutes=1)
    rows = bars([FLAT, (4000.0, 4007.0, 4000.0, 4000.0), FLAT]).with_columns(
        ao=pl.when(wide).then(pl.col("bo") + 3.0).otherwise(pl.col("ao")),
        ah=pl.when(wide).then(pl.col("bh") + 2.0).otherwise(pl.col("ah")),
    )
    w = world(rows)
    w.broker.send(w.order(Side.SHORT, sl=4010.0))
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].price == pytest.approx(4010.0 + 3.0 / 2)


def test_a_minute_that_touches_both_levels_is_a_stop(world):
    w = world([FLAT, (4000.0, 4012.0, 3985.0, 4011.0), FLAT])
    w.broker.send(w.order(tp=4010.0))
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].reason == "SL"


def test_after_a_restart_the_missed_minutes_are_made_up(world):
    stop, target = (4000.0, 4000.0, 3980.0, 4000.0), (4000.0, 4020.0, 4000.0, 4000.0)
    w = world([FLAT, FLAT, stop, target, FLAT, FLAT])
    w.broker.send(w.order(tp=4010.0))
    w.wait(5)
    w.restart()
    assert w.broker.positions() == []
    assert w.broker.account().balance < 1000 - 2.5  # what came first counts


@pytest.mark.parametrize("first", [1, 3])
def test_a_stop_is_found_although_the_newest_minutes_arrive_first(world, first):
    """After a break the terminal has the latest minutes at once and the missing ones a moment later."""
    w = world([FLAT] * 5 + [(4000.0, 4000.0, 3980.0, 4000.0)] + [FLAT] * 10, kind=Live)
    w.broker.send(w.order())
    w.clock.advance(minutes=2)
    assert len(w.broker.positions()) == 1
    w.clock.advance(minutes=8)
    w.api.downloads = deque([first])
    w.broker.positions()
    w.clock.advance(seconds=1)
    assert w.broker.positions() == []
    assert w.broker.deals(T0, w.clock.now())[-1].reason == "SL"


@pytest.mark.parametrize(
    ("before", "after", "says"),
    [
        ((4002.0, 4002.0, 3985.0, 4000.0), None, []),
        ((4000.0, 4020.0, 4000.0, 4000.0), None, []),
        ((4002.0, 4002.0, 3985.0, 4000.0), (3988.0, 3989.0, 3987.0, 3988.0), ["SL"]),
    ],
)
def test_what_the_price_did_before_the_entry_does_not_count(world, before, after, says):
    """Forty seconds of the minute are over when the order is filled, and nobody can tell them apart later."""
    w = world([before, after or FLAT, FLAT, FLAT], kind=Live)
    w.clock.advance(seconds=38)
    w.broker.send(w.order(tp=4010.0))
    w.clock.advance(minutes=2)
    assert len(w.broker.positions()) == (not says)
    assert [d.reason for d in w.broker.deals(T0, w.clock.now()) if not d.is_entry] == says


def test_a_level_reached_after_the_entry_in_the_same_minute_counts(world):
    w = world([(4000.0, 4000.0, 3985.0, 4000.0), FLAT, FLAT])
    w.broker.send(w.order())
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].price == pytest.approx(3990.0 - 0.2)


def test_a_minute_that_the_terminal_shows_too_late_is_filled_at_the_stop(world):
    """It was below the stop before the entry. Nobody saw it, so at least the loss is not made up."""
    w = world([(3985.0, 4000.0, 3985.0, 4000.0), FLAT, FLAT], kind=Live)
    w.clock.advance(seconds=38)
    w.api.downloads = deque([0])
    w.broker.send(w.order())
    w.clock.advance(minutes=2)
    assert w.broker.positions() == []
    assert w.broker.deals(T0, w.clock.now())[-1].price == pytest.approx(3990.0 - 0.2)


def test_a_level_reached_while_the_position_is_being_closed(world):
    w = world([FLAT] * 3 + [(4000.0, 4000.0, 3980.0, 3995.0)] + [FLAT] * 3, kind=Live)
    w.broker.send(w.order())
    w.clock.advance(minutes=2, seconds=57)
    [position] = w.broker.positions()
    answer = w.api.copy_rates_range

    def slow(*args):
        """The first look is made in the last second of a minute, the second one in the next minute."""
        found = answer(*args)
        w.clock.advance(seconds=1)
        return found

    w.api.copy_rates_range = slow
    result = w.broker.send(w.order(Side.SHORT, sl=0.0, ticket=position.ticket))
    assert (result.outcome, result.code) == (Outcome.REJECTED, 10036)
    [_, deal] = w.broker.deals(T0, w.clock.now())
    assert deal.reason == "SL"


def test_a_symbol_without_a_price_keeps_its_last_value_and_holds_up_nothing_else(world, monkeypatch):
    """The broker's own account does the same."""
    w = world([FLAT, *[(4004.0, 4004.0, 4004.0, 4004.0)] * 20], kind=Live)
    w.api.add("EURUSD", 1.08, spread=8, digits=5, contract=100_000.0)
    w.broker.send(w.order())
    euro = {"symbol": "EURUSD", "volume": 0.01, "price": 1.08008}
    w.broker.send(replace(w.order(sl=1.0, intent="other"), **euro))
    w.api.price("XAUUSD", 4004.0)
    w.wait(2)
    before, account = w.broker.positions(), w.broker.account()
    assert before[0].profit > 0
    w.api.price("XAUUSD", 0.0, 0.0)
    monkeypatch.setitem(w.api.broken, "copy_rates_range", -1)
    assert w.broker.positions() == before
    assert w.broker.account() == account
    assert w.broker.send(w.order(Side.SHORT, ticket=1)).outcome is Outcome.REJECTED
    order = replace(w.order(Side.SHORT, ticket=2, intent="other"), symbol="EURUSD", volume=0.01)
    assert w.broker.send(order).outcome is Outcome.FILLED
    assert [p.symbol for p in w.broker.positions()] == ["XAUUSD"]


def test_a_position_in_a_symbol_that_is_gone_can_be_closed_without_a_result(world):
    """The owner has changed the broker, and the new one has another name for gold."""
    w = world([FLAT] * 20, kind=Live)
    w.broker.send(w.order())
    w.api.add("GOLD", 4100.0, contract=1.0)
    del w.api.symbols["XAUUSD"]
    answer = w.broker.send(w.order(Side.SHORT, ticket=1))
    assert answer.outcome is Outcome.FILLED
    assert "XAUUSD" in answer.message
    assert w.broker.positions() == []
    entry, leaving = w.broker.deals(T0, T0 + timedelta(hours=1))
    assert (leaving.price, leaving.profit) == (entry.price, 0.0)


def test_a_symbol_that_only_has_no_price_now_is_not_written_off(world, monkeypatch):
    w = world([FLAT] * 20, kind=Live)
    w.broker.send(w.order())
    w.api.price("XAUUSD", 0.0, 0.0)
    assert w.broker.send(w.order(Side.SHORT, ticket=1)).outcome is Outcome.REJECTED
    monkeypatch.setitem(w.api.broken, "symbols_get", -1)
    assert w.broker.send(w.order(Side.SHORT, ticket=1)).outcome is Outcome.REJECTED
    assert len(w.broker.positions()) == 1


def test_a_position_is_closed_by_its_ticket(world):
    w = world([FLAT] * 3)
    w.broker.send(w.order())
    [position] = w.broker.positions()
    w.wait(1)
    result = w.broker.send(w.order(Side.SHORT, sl=0.0, ticket=position.ticket))
    assert (result.outcome, result.price) == (Outcome.FILLED, 4000.0)
    assert w.broker.positions() == []
    assert w.broker.deals(T0, w.clock.now() + timedelta(seconds=1))[-1].reason == "EXPERT"
    again = w.broker.send(w.order(Side.SHORT, sl=0.0, ticket=position.ticket))
    assert again.outcome is Outcome.REJECTED
    assert w.broker.positions() == []


def test_currencies_pay_a_commission(world):
    rows = [(1.2, 1.2, 1.2, 1.2)] * 3
    costs = {"EURUSD": 0.6}
    w = world(rows, symbol="EURUSD", feed="histdata-m1", spread=0.0001, commission_bp=costs)
    w.broker.send(w.order(volume=0.1, sl=1.19))
    [position] = w.broker.positions()
    w.broker.send(w.order(Side.SHORT, volume=0.1, sl=0.0, ticket=position.ticket))
    deal = w.broker.deals(T0, w.clock.now() + timedelta(seconds=1))[-1]
    assert deal.costs == pytest.approx(-0.6e-4 * 1.2 * 10_000, rel=1e-3)
    assert w.broker.account().balance == pytest.approx(1000 + deal.profit + deal.costs)


def test_the_commission_is_known_from_the_entry_on(world):
    """The desk may be off when the trade ends, and at its next start it has not chosen its symbols yet."""
    rows = [(1.2, 1.2, 1.2, 1.2), (1.2, 1.2, 1.18, 1.19), (1.19, 1.19, 1.19, 1.19)]
    costs = {"EURUSD": 0.6}
    w = world(rows, symbol="EURUSD", feed="histdata-m1", spread=0.0001, commission_bp=costs)
    w.broker.send(w.order(volume=0.1, sl=1.19))
    assert w.broker.account().balance == 1000.0  # it is paid when the trade ends
    w.wait(2)
    w.restart(commission_bp={})
    assert w.broker.positions() == []
    assert w.broker.deals(T0, w.clock.now())[-1].costs == pytest.approx(-0.6e-4 * 1.2 * 10_000, rel=1e-3)


def test_another_amount_to_start_with_is_another_account(world):
    w = world([FLAT] * 5)
    w.broker.send(w.order())
    [position] = w.broker.positions()
    w.wait(1)
    w.broker.send(w.order(Side.SHORT, sl=0.0, ticket=position.ticket))
    first = w.broker.account()
    assert first.balance < 1000.0
    w.broker.send(w.order(intent="def"))
    second = w.restart(start=2000.0).account()
    assert (second.server, second.balance) == ("symulacja 2000.00 USD", 2000.0)
    [position] = w.broker.positions()  # what is open stays open, and its result goes to the new account
    w.broker.send(w.order(Side.SHORT, sl=0.0, ticket=position.ticket))
    assert w.broker.account().balance == pytest.approx(2000.0 - 0.125)
    assert w.restart(start=1000.0).account().balance == first.balance


@pytest.mark.parametrize(
    "change",
    [
        {"volume": 0.0},
        {"volume": 0.005},
        {"volume": 0.255},
        {"volume": 1000.0},
        {"sl": 0.0},
        {"sl": 4005.0},
        {"tp": 3999.0},
        {"side": Side.SHORT},
    ],
)
def test_an_impossible_order_is_refused_before_and_while_sending(world, change):
    w = world([FLAT] * 3)
    request = w.order(**change)
    assert w.broker.check(request).outcome is Outcome.REJECTED
    assert w.broker.send(request).outcome is Outcome.REJECTED
    assert w.broker.positions() == []


def test_the_simulation_makes_no_entry_that_would_never_have_left_for_a_broker(world):
    w = world([FLAT] * 3)
    good = w.order()
    late = replace(good, expires=w.clock.now() - timedelta(seconds=1))
    ran = [replace(good, price=good.price + move) for move in (1.01, -1.01)]
    for request in (late, *ran):
        for ask in (w.broker.check, w.broker.send):
            answer = ask(request)
            assert (answer.outcome, answer.code) == (Outcome.REJECTED, 0)
            assert "nie wyslano" in answer.message
    assert w.broker.positions() == []


def test_the_simulation_asks_again_like_the_other_adapter(world, monkeypatch):
    """One lost answer in the moment of the entry costs no signal, neither here nor there."""
    w = world([FLAT] * 3)
    request, quote, silent = w.order(), w.market.quote, [1, 1]

    def answer(symbol):
        if silent:
            silent.pop()
            raise BrokerError("notowanie: terminal nie odpowiada", -10005)
        return quote(symbol)

    monkeypatch.setattr(w.market, "quote", answer)
    assert w.broker.send(request).outcome is Outcome.FILLED


#: Everything that the simulation can ask the terminal about.
QUESTIONS = ("account_info", "symbol_info", "symbol_info_tick", "copy_rates_range", "positions_get")
QUESTIONS += ("order_calc_margin", "order_calc_profit", "symbols_get", "terminal_info")


def entry(folder, nth: int, trouble) -> tuple[str, OrderResult] | None:
    """The n-th question of this entry and what has come of it. None when it does not ask so much.

    `trouble` happens during that question and says whether it is answered at all. The answer is the one
    from before the trouble.
    """
    w, asked = Live(folder / str(nth), [FLAT] * 3, commission_bp={"XAUUSD": 0.5}), []
    request = w.order()

    def meddle(name, whole):
        def ask(*args, **more):
            asked.append(name)
            answer = whole(*args, **more)
            return w.api._fail(-10005) if len(asked) == nth + 1 and not trouble(w) else answer

        return ask

    for name in QUESTIONS:
        setattr(w.api, name, meddle(name, getattr(w.api, name)))
    end = w.broker.send(request)
    w.db.close()
    return (asked[nth], end) if len(asked) > nth else None


def every_question(folder, trouble) -> list[tuple[str, OrderResult]]:
    ends = list(takewhile(bool, (entry(folder, nth, trouble) for nth in count())))
    assert len(ends) >= 10
    return ends


def test_no_lost_answer_costs_a_simulated_entry(tmp_path):
    ends = every_question(tmp_path, lambda w: False)
    assert [(name, end.message) for name, end in ends if end.outcome is not Outcome.FILLED] == []


@pytest.mark.parametrize(
    ("seconds", "move", "says"), [(4, 0.5, ""), (40, 3.0, "cena uciekla"), (70, 0.0, "minal czas")]
)
def test_no_simulated_entry_has_a_price_from_before_a_slow_answer(tmp_path, seconds, move, says):
    """An order for the broker is prepared anew then. Here it would be filled at a price that is gone."""

    def slow(w: Live) -> bool:
        w.clock.advance(seconds=seconds)
        w.api.price("XAUUSD", 4000.0 + move)
        return True

    for name, end in every_question(tmp_path, slow):
        if says:  # and with a code that no broker has given
            assert end.outcome is Outcome.REJECTED, name
            assert end.code <= 0, name
            assert says in end.message or "notowanie XAUUSD sprzed 70 s" in end.message, name
        else:
            assert (end.outcome, end.price) == (Outcome.FILLED, pytest.approx(4001.0)), (name, end)


def test_the_simulation_does_not_ask_for_longer_than_the_signal_lives(world, monkeypatch):
    w = world([FLAT] * 3)
    request, asked = w.order(), []

    def silence(symbol):
        asked.append(w.clock.now())
        w.wait(1)
        raise BrokerError("notowanie: terminal nie odpowiada", -10005)

    monkeypatch.setattr(w.market, "quote", silence)
    answer = w.broker.send(request)
    assert (answer.outcome, answer.code) == (Outcome.REJECTED, -10005)
    assert len(asked) == 2


def test_a_simulated_entry_wants_a_fresh_price_as_well(world):
    w = world([FLAT, None])
    w.clock.sleep(69)  # the only minute is over for eleven seconds
    answer = w.broker.check(w.order())
    assert answer.outcome is Outcome.REJECTED
    assert answer.code < 0
    assert "notowanie" in answer.message


def test_a_good_order_passes_the_check_without_being_sent(world):
    w = world([FLAT] * 3)
    assert w.broker.check(w.order()).outcome is Outcome.FILLED
    assert w.broker.positions() == []


def test_an_old_price_fills_nothing(world):
    w = world([FLAT, None, None, None])
    w.wait(3)
    result = w.broker.send(w.order())
    assert result.outcome is Outcome.REJECTED
    assert "notowanie" in result.message
