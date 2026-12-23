"""The only door to a broker. The rest of the desk never imports a broker library.

Every call either returns a complete, validated answer or raises `BrokerError`. All times are UTC.
Sending is the exception to raising: once an order may have left, the answer is an `OrderResult`,
and doubt is expressed as `Outcome.UNKNOWN`, never as an exception that could be read as failure.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

import polars as pl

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


class BrokerError(RuntimeError):
    """No usable answer: not connected, unknown symbol, missing or inconsistent data.

    A negative code means that there was no answer yet, so that asking again makes sense.
    """

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


class NoClock(BrokerError):
    """Connected, but the time of the server is not known: only questions without a time are answered."""


def fresh(quote: Quote, now: datetime) -> Quote:
    """The quote for an entry that leaves now. An old one is no answer yet: the terminal may have hung."""
    if quote.age(now) > QUOTE_AGE:
        raise BrokerError(f"notowanie {quote.symbol} sprzed {quote.age(now).total_seconds():.0f} s", -1)
    return quote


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
