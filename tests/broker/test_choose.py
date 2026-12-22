"""Which broker symbol stands for a market: seen through the real adapter on the stand-in package."""

from datetime import UTC, datetime

import pytest

from desk.broker.base import BrokerError
from desk.broker.choose import Choice, choose
from desk.broker.mt5 import Mt5Broker
from desk.config import BrokerSettings
from desk.markets import MARKETS
from tests.broker.fake_mt5 import CONSTANTS, FakeMt5, ManualClock

CLOSE_ONLY = CONSTANTS["SYMBOL_TRADE_MODE_CLOSEONLY"]


@pytest.fixture
def api() -> FakeMt5:
    """Offers XAUUSD, 100 ounces with a minimum of 0.01 lots, and EURUSD."""
    return FakeMt5(ManualClock(datetime(2026, 11, 10, 15, 0, tzinfo=UTC)))


def chosen(api: FakeMt5, **manual: str) -> dict[str, Choice]:
    broker = Mt5Broker(BrokerSettings(), api.clock, api)
    broker.connect()
    return choose(broker, manual)


def test_the_smallest_position_decides(api):
    """A dollar on gold moves the smallest XAUUSD position by a dollar and this one by ten cents."""
    api.add("XAUUSD.m", 3600.0, contract=10.0, spread=60)
    api.add("GOLD", 3600.0, volume_min=0.1, spread=1)
    assert chosen(api)["XAUUSD"] == Choice("XAUUSD", "XAUUSD.m", pytest.approx(0.1), ("XAUUSD", "GOLD"))


def test_of_equal_contracts_the_one_with_the_smaller_spread_is_taken(api):
    api.add("XAUUSD.r", 3600.0, spread=10)
    api.add("GOLD", 3500.0, spread=10)  # as much in dollars, but more of its price
    assert chosen(api)["XAUUSD"].symbol == "XAUUSD.r"


@pytest.mark.parametrize("share", ["GOLD", "GOLD.US"])
@pytest.mark.parametrize("gold", ["XAUUSD", "xauusd.r"])
def test_a_share_that_is_called_like_gold_is_not_gold(api, share, gold):
    """A mining company was, for years. One share is a far smaller position than an ounce."""
    del api.symbols["XAUUSD"]
    api.add(gold, 3600.0)
    api.add(share, 31.5, contract=1.0, volume_min=0.1)
    assert chosen(api)["XAUUSD"] == Choice("XAUUSD", gold, 1.0, (share,))


@pytest.mark.parametrize(("price", "same"), [(3300, False), (3460, True), (3740, True), (3900, False)])
def test_only_what_costs_as_much_as_gold_within_five_percent_is_gold(api, price, same):
    api.add("GOLD", price, contract=1.0)
    assert chosen(api)["XAUUSD"].symbol == ("GOLD" if same else "XAUUSD")


def test_where_nothing_is_called_xauusd_the_plainest_name_is_gold(api):
    del api.symbols["XAUUSD"]
    api.add("GOLD.US", 31.5, contract=1.0, volume_min=0.1)
    api.add("GOLD", 3600.0)
    assert chosen(api)["XAUUSD"].symbol == "GOLD"


def test_a_tick_value_that_differs_by_a_hair_does_not_make_contracts_different(api):
    """Values in another currency are converted at slightly different moments."""
    api.symbols["XAUUSD"]["trade_tick_value_loss"] = 0.99
    api.add("XAUUSD.r", 3600.0, spread=10)
    assert chosen(api)["XAUUSD"] == Choice("XAUUSD", "XAUUSD.r", 1.0, ("XAUUSD",))


def test_of_equal_symbols_the_shorter_name_is_taken(api):
    api.add("GOLD.cash", 3600.0)
    assert chosen(api)["XAUUSD"] == Choice("XAUUSD", "XAUUSD", 1.0, ("GOLD.cash",))


@pytest.mark.parametrize("names", [("GOLD.a", "GOLD.b"), ("GOLD.b", "GOLD.a")])
def test_the_order_in_which_the_broker_lists_equal_symbols_does_not_matter(api, names):
    """Bars and positions are kept under the chosen name, so it must not change from start to start."""
    del api.symbols["XAUUSD"]
    for name in names:
        api.add(name, 3600.0)
    assert chosen(api)["XAUUSD"].symbol == "GOLD.a"


def test_a_symbol_without_a_quote_is_not_taken_while_another_one_has_a_quote(api):
    """Nobody knows whether it is gold at all, however small its smallest position is."""
    api.add("GOLD", 3600.0, contract=1.0)
    api.price("GOLD", 3600.0, 3599.0)  # the ask below the bid is no quote
    assert chosen(api)["XAUUSD"].symbol == "XAUUSD"


@pytest.mark.parametrize("price", [4100.0, 3600.0])
def test_a_symbol_that_nobody_feeds_any_more_is_not_gold(api, price):
    """However plain its name and however small the spread at which it has stopped."""
    api.add("XAUUSD.r", price, spread=60)
    api.freeze("XAUUSD")
    api.clock.advance(days=30)
    assert chosen(api)["XAUUSD"].symbol == "XAUUSD.r"


def test_the_longest_pause_of_a_market_does_not_make_a_symbol_dead(api):
    """Other gold can have quotes at Easter, when this one has been silent for four days."""
    api.add("GOLD", 3600.0, spread=60)
    api.freeze("XAUUSD")
    api.clock.advance(days=4)
    assert chosen(api)["XAUUSD"].symbol == "XAUUSD"


def test_a_moment_without_any_quote_does_not_take_the_market_away(api):
    """The trader chooses once a day."""
    api.add("XAUUSD.m", 3600.0, contract=10.0)
    broker = Mt5Broker(BrokerSettings(), api.clock, api)
    broker.connect()
    for symbol in ("XAUUSD", "XAUUSD.m"):
        api.price(symbol, 3600.0, 3599.0)
    assert choose(broker, {})["XAUUSD"].symbol == "XAUUSD.m"


@pytest.mark.parametrize("broken", [{"volume_min": 0.0}, {"trade_mode": CLOSE_ONLY}])
def test_a_symbol_that_cannot_be_used_is_only_mentioned(api, broken):
    api.add("XAUUSD.m", 3600.0, contract=10.0, **broken)
    choice = chosen(api)["XAUUSD"]
    assert (choice.symbol, choice.others) == ("XAUUSD", ("XAUUSD.m",))


def test_a_market_without_a_usable_symbol_is_missing_and_the_others_are_not(api):
    api.symbols["XAUUSD"]["trade_mode"] = CLOSE_ONLY
    assert list(chosen(api)) == ["EURUSD"]


def test_markets_come_in_their_usual_order_and_strangers_are_ignored(api):
    api.add("BTCUSD", 90_000.0)
    api.add("US500", 6900.0, contract=1.0, volume_min=0.1)
    choices = chosen(api)
    assert list(choices) == [name for name in MARKETS if name in ("XAUUSD", "SPXUSD", "EURUSD")]
    assert choices["SPXUSD"] == Choice("SPXUSD", "US500", pytest.approx(0.1), ())


def test_a_name_given_by_hand_wins_over_a_better_and_a_recognised_one(api):
    api.add("Zloto", 3600.0)
    api.add("XAUUSD.m", 3600.0, contract=10.0)
    choices = chosen(api, XAUUSD="Zloto")
    assert choices["XAUUSD"] == Choice("XAUUSD", "Zloto", 1.0, ("XAUUSD", "XAUUSD.m"))
    assert choices["EURUSD"].symbol == "EURUSD"


def test_a_name_given_by_hand_must_exist_and_the_error_tells_where_it_stands(api):
    with pytest.raises(BrokerError, match=r"\[symbols\].*GOLD\.x"):
        chosen(api, XAUUSD="GOLD.x")


def test_a_name_given_by_hand_may_not_belong_to_another_market(api):
    """One letter lies between gold and silver."""
    api.add("XAGUSD", 45.0)
    with pytest.raises(BrokerError, match=r"\[symbols\].*XAGUSD.*XAUUSD"):
        chosen(api, XAUUSD="XAGUSD")


def test_a_name_given_by_hand_that_cannot_be_used_says_why(api):
    api.symbols["XAUUSD"]["trade_contract_size"] = 0.0
    with pytest.raises(BrokerError, match="trade_contract_size"):
        chosen(api, XAUUSD="XAUUSD")


def test_a_market_that_does_not_exist_is_a_mistake_in_the_settings(api):
    with pytest.raises(BrokerError, match=r"\[symbols\].*GOLD.*XAUUSD"):
        chosen(api, GOLD="XAUUSD")


def test_a_list_of_symbols_that_did_not_arrive_is_an_error(api):
    broker = Mt5Broker(BrokerSettings(), api.clock, api)
    broker.connect()
    api.broken["symbols_get"] = -1
    with pytest.raises(BrokerError):
        choose(broker, {})


def test_a_link_that_breaks_on_the_way_is_not_a_broker_without_gold(api):
    broker = Mt5Broker(BrokerSettings(), api.clock, api)
    broker.connect()
    calculate = api.order_calc_profit

    def last_words(*args):
        answer = calculate(*args)
        api.kill()
        return answer

    api.order_calc_profit = last_words
    with pytest.raises(BrokerError, match=r"lacznosc|nie odpowiada"):
        choose(broker, {})
