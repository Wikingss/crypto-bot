"""The simulated account of DRY_RUN and the market made of recorded prices that feeds it in a replay."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from desk.broker.base import BrokerError
from desk.broker.paper import PaperBroker
from desk.broker.replay import ReplayClock, ReplayMarket
from desk.data.barstore import BarStore
from desk.data.schema import BAR_SCHEMA
from desk.domain import OrderRequest, Outcome, Side
from desk.store.db import Database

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
        self.store.write(feed, symbol, bars(rows, spread=spread))
        self.clock = ReplayClock(T0 + timedelta(seconds=2))
        self.market = ReplayMarket(self.store, self.clock, [symbol], date(2026, 1, 14))
        self.db = Database(folder / "desk.db")
        self.options = {"balance": 1000.0, "currency": "USD", "commission_bp": {}, **options}
        self.symbol = symbol
        self.broker = self.restart()

    def restart(self) -> PaperBroker:
        self.broker = PaperBroker(self.market, self.db, self.clock, **self.options)
        return self.broker

    def wait(self, minutes):
        self.clock.sleep(60 * minutes)

    def order(
        self, side=Side.LONG, volume=0.25, sl=3990.0, tp=0.0, ticket=None, intent="abc"
    ) -> OrderRequest:
        return OrderRequest(intent, self.symbol, side, volume, sl, tp, 100, 7, close_ticket=ticket)


@pytest.fixture
def world(tmp_path):
    made = []

    def build(rows, **options):
        made.append(World(tmp_path, rows, **options))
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
    assert (account.is_demo, account.login, account.server) == (False, 0, "symulacja")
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


@pytest.mark.parametrize(
    ("side", "stop", "row", "out"),
    [
        (Side.LONG, 3990.0, (4000.0, 4000.0, 3989.0, 3995.0), 3990.0 - 0.2),
        (Side.SHORT, 4010.0, (4000.0, 4009.7, 4000.0, 4001.0), 4010.0 + 0.2),  # the ask reached it
        (Side.LONG, 3990.0, (3980.0, 3985.0, 3980.0, 3985.0), 3980.0 - 0.2),  # the market jumped over it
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


def test_a_target_is_filled_at_its_price_and_loses_to_a_stop_in_the_same_minute(world):
    w = world([FLAT, (4000.0, 4012.0, 4000.0, 4011.0), FLAT])
    w.broker.send(w.order(tp=4010.0))
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].price == 4010.0
    assert w.broker.deals(T0, w.clock.now())[-1].reason == "TP"


def test_a_minute_that_touches_both_levels_is_a_stop(world):
    w = world([FLAT, (4000.0, 4012.0, 3985.0, 4011.0), FLAT])
    w.broker.send(w.order(tp=4010.0))
    w.wait(2)
    assert w.broker.deals(T0, w.clock.now())[-1].reason == "SL"


def test_after_a_restart_the_missed_minutes_are_made_up(world):
    w = world([FLAT, FLAT, (4000.0, 4000.0, 3980.0, 4000.0), FLAT, FLAT, FLAT])
    w.broker.send(w.order())
    w.wait(5)
    w.restart()
    assert w.broker.positions() == []
    assert w.broker.account().balance < 1000 - 2.5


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
