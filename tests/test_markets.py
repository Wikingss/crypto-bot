"""Matching the lab's markets to whatever the broker calls them."""

import pytest

from desk.domain import Side
from desk.markets import MARKETS, Group, bet, match


@pytest.mark.parametrize(
    ("market", "names"),
    [
        (
            "XAUUSD",
            [
                "XAUUSD",
                "GOLD",
                "XAUUSD.m",
                "XAUUSDm",
                "XAUUSD.raw",
                "#XAUUSD",
                "GOLDmicro",
                "xauusd_i",
                "GOLD#",
            ],
        ),
        ("NSXUSD", ["US100", "NAS100", "USTEC", "US100.cash", "USTECm", "NAS100.i", "US100Cash"]),
        ("SPXUSD", ["US500", "SPX500", "US500.cash", "US500Cash"]),
        ("GRXEUR", ["DE40", "GER40", "DAX40", "DE40.cash", "GER40Cash"]),
        ("EURUSD", ["EURUSD", "EURUSD.r", "EURUSDm", "EURUSD+", "EURUSD-ECN", "EURUSDm#"]),
    ],
)
def test_known_spellings_are_recognised(market, names):
    for name in names:
        assert match(name) == market, name


@pytest.mark.parametrize(
    "name",
    [
        "XAUEUR",
        "GOLDMAN",
        "XAUUSD_FUT_Z26",
        "GOLD.FUT",
        "GOLD.US",
        "GOLD.NY",
        "SILVER.UK",
        "GCZ6",
        "EURUSDJPY",
        "US1000",
        "US30",
        "BTCUSD",
        "",
        "GER400",
    ],
)
def test_other_instruments_are_not_mistaken_for_ours(name):
    assert match(name) is None


def test_every_market_is_described():
    assert MARKETS["XAUUSD"].group is Group.GOLD
    assert MARKETS["USDJPY"].usd == 1
    assert MARKETS["EURUSD"].usd == -1
    assert MARKETS["EURJPY"].usd == 0
    for name, market in MARKETS.items():
        assert market.name == name
        assert match(name) == name


def test_markets_that_move_together_make_the_same_bet():
    assert bet("XAUUSD", Side.LONG) == bet("XAGUSD", Side.LONG)
    assert bet("XAUUSD", Side.LONG) != bet("XAUUSD", Side.SHORT)
    assert bet("SPXUSD", Side.SHORT) == bet("GRXEUR", Side.SHORT)
    assert bet("EURJPY", Side.LONG) == bet("GBPJPY", Side.LONG) != bet("EURUSD", Side.LONG)


def test_the_dollar_against_the_yen_is_a_bet_on_both():
    assert bet("USDJPY", Side.LONG) == f"{bet('EURUSD', Side.SHORT)}, {bet('EURJPY', Side.LONG)}"
    assert bet("USDJPY", Side.SHORT) == f"{bet('EURUSD', Side.LONG)}, {bet('EURJPY', Side.SHORT)}"
    assert bet("USDJPY", Side.LONG) == "dolar w gore, jen w dol"
