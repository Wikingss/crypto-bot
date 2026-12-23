"""The only door to a broker. The rest of the desk never imports a broker library.

Every call either returns a complete, validated answer or raises `BrokerError`. All times are UTC.
Sending is the exception to raising: once an order may have left, the answer is an `OrderResult`,
and doubt is expressed as `Outcome.UNKNOWN`, never as an exception that could be read as failure.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Protocol

import polars as pl

from desk.clock import Clock
from desk.domain import (
    QUOTE_AGE,
    Account,
    Deal,
    OrderRequest,
    OrderResult,
    Position,
    Quote,
    Side,
    SymbolSpec,
    Terminal,
)

#: How often an entry is prepared, the seconds in between, and how long its answers may take.
_TRIES, _TRY_PAUSE, _QUICK = 5, 0.5, timedelta(seconds=3)


class BrokerError(RuntimeError):
    """No usable answer: not connected, unknown symbol, missing or inconsistent data.

    A negative code means that there was no answer yet, so that asking again makes sense.
    """

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


class NoClock(BrokerError):
    """Connected, but the time of the server is not known: only questions without a time are answered."""


class Offline(BrokerError):
    """The terminal answers, but it has lost its broker: nothing can be closed, and no list is up to date."""


def online(market: Market) -> None:
    """Raises `Offline` when the terminal says so."""
    if not market.terminal().connected:
        raise Offline("terminal nie ma polaczenia z serwerem brokera")


def fresh(quote: Quote, now: datetime) -> Quote:
    """The quote for an entry that leaves now. An old one is no answer yet: the terminal may have hung."""
    if quote.age(now) > QUOTE_AGE:
        raise BrokerError(f"notowanie {quote.symbol} sprzed {quote.age(now).total_seconds():.0f} s", -1)
    return quote


def prepare[T](ask: Callable[[], T], clock: Clock, until: datetime | None) -> T:
    """What `ask` returns, for an entry that can leave this very moment.

    Nothing has left yet, so everything is simply asked again when a question got no answer, and also when
    the answers took long, because the price among them is an old one by then.
    """
    problem = BrokerError("nie wyslano, bo terminal odpowiada za wolno i cena w zleceniu bylaby stara")
    for _ in range(_TRIES):
        begun = clock.now()
        try:
            order = ask()
        except BrokerError as exc:
            if exc.code >= 0 or (until and clock.now() > until):
                raise
            problem = exc
        else:
            if timedelta() <= clock.now() - begun <= _QUICK:
                return order
        clock.sleep(_TRY_PAUSE)
    raise problem


class Market(Protocol):
    """Read-only side: prices and contract terms."""

    def connect(self) -> None: ...

    def close(self) -> None: ...

    def terminal(self) -> Terminal: ...

    def symbols(self) -> Sequence[str]:
        """Every symbol the broker offers, whether or not it is shown in the terminal."""

    def spec(self, symbol: str) -> SymbolSpec: ...

    def quote(self, symbol: str) -> Quote:
        """Latest quote with the time it was made. Old quotes are returned too; the caller checks age."""

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Minute bars with start <= t < end in `BAR_SCHEMA`, oldest first, possibly empty."""

    def loss(self, symbol: str, side: Side, volume: float, entry: float, stop: float) -> float:
        """The broker's own figure for the money lost between two prices, positive, in account currency."""

    def margin(self, symbol: str, side: Side, volume: float, price: float) -> float:
        """Margin that the broker would block for this position."""


class Broker(Market, Protocol):
    """The full interface, including the account."""

    hedging: bool
    """The account can hold several positions in one symbol. On any other a second closing order that
    comes too late opens an opposite position."""

    def account(self) -> Account: ...

    def positions(self, *, to_close: bool = False) -> list[Position]:
        """All open positions of the account, also those the desk did not open.

        Closing needs no time. Whoever asks for nothing else gets them also while the time of the server is
        not known, and then `time_open` means nothing.
        """

    def deals(self, start: datetime, end: datetime) -> list[Deal]:
        """Executed deals with start <= time < end, oldest first."""

    def check(self, request: OrderRequest) -> OrderResult:
        """Ask the broker whether it would take the order, without sending it. FILLED means yes."""

    def send(self, request: OrderRequest) -> OrderResult:
        """Send a market order once. Never raises after the order may have left, never retries."""
