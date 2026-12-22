"""Which of the broker's symbols stands for each market of the lab.

Brokers sell the same gold under several names with different contracts. On a small account the
contract decides whether a trade fits the risk limit at all, so the smallest position wins, and the
spread only decides between equal ones. A name alone proves little, though: a share can be called GOLD
too, and one share is a very small position.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass

from desk.broker.base import BrokerError, Market
from desk.broker.mt5 import LONGEST_PAUSE, SYMBOL_TRADE_MODE_FULL
from desk.markets import MARKETS, match

#: Amounts and prices this close are the same. They are taken one after another, and never rest.
_SAME = 1.05


@dataclass(frozen=True, slots=True)
class Choice:
    market: str
    symbol: str
    money_per_point: float
    """What the smallest position loses when the price moves by one whole unit, in account currency."""
    others: tuple[str, ...]
    """Other names that look like this market. They may be closed, fail to load or be something else."""


def choose(
    market: Market, manual: Mapping[str, str], wanted: Collection[str] = tuple(MARKETS)
) -> dict[str, Choice]:
    """A market for which the broker has nothing usable now is missing from the answer.

    `manual` holds names given by the owner. They win over everything, and a wrong one is an error.
    """
    if strange := [name for name in manual if name not in MARKETS]:
        raise BrokerError(f"[symbols]: nieznany rynek {', '.join(strange)}, mozliwe: {', '.join(MARKETS)}")
    names = {symbol: match(symbol) for symbol in market.symbols()}
    choices = {}
    for name in wanted:
        known = [symbol for symbol, meaning in names.items() if meaning == name]
        if name in manual:
            given = manual[name]
            if given not in names:
                raise BrokerError(f"[symbols]: broker nie ma instrumentu {given} (rynek {name})")
            if names[given] not in (name, None):
                raise BrokerError(f"[symbols]: {given} to rynek {names[given]}, a wpisano go jako {name}")
            usable = {given: market.spec(given).min_risk(1.0)}
        else:
            usable = _usable(market, known)
        if usable:
            best = _best(market, name, usable)
            choices[name] = Choice(name, best, usable[best], tuple(s for s in known if s != best))
    market.terminal()  # raises when the link broke on the way and symbols are missing only because of it
    return choices


def _usable(market: Market, symbols: Iterable[str]) -> dict[str, float]:
    """Symbols that load and may be traded in both directions, with the money of their smallest position."""
    found = {}
    for symbol in symbols:
        with suppress(BrokerError):
            spec = market.spec(symbol)
            if spec.trade_mode == SYMBOL_TRADE_MODE_FULL:
                found[symbol] = spec.min_risk(1.0)
    return found


def _best(market: Market, name: str, usable: Mapping[str, float]) -> str:
    """The smallest position, among equal ones the smallest spread for the price, then the shortest name.

    The plainest name tells what the market costs. A symbol with another price is something else, and
    without a quote nobody can tell. One that was silent for longer than any market ever is has died.
    """
    quotes = {}
    for symbol in usable:
        with suppress(BrokerError):
            quotes[symbol] = market.quote(symbol)
    if quotes:  # when all of them are silent for the moment, nothing speaks against any
        newest = max(q.time for q in quotes.values())
        quotes = {s: q for s, q in quotes.items() if newest - q.time < LONGEST_PAUSE}
        price = quotes[min(quotes, key=lambda s: (name not in s.upper(), len(s), s))].mid
        usable = {s: usable[s] for s, q in quotes.items() if price / _SAME <= q.mid <= price * _SAME}
    near = [s for s, money in usable.items() if money <= min(usable.values()) * _SAME]
    return min(near, key=lambda s: (quotes[s].spread / quotes[s].mid if quotes else 0, len(s), s))
