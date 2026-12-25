"""Core value types shared by every module. No I/O and no broker library in here."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum

#: No entry relies on a price that is older than this, neither in the decision nor when the order leaves.
QUOTE_AGE = timedelta(seconds=10)


class Mode(StrEnum):
    """How orders leave the desk. A mode for real money does not exist on purpose."""

    DRY_RUN = "DRY_RUN"
    DEMO = "DEMO"


class Side(IntEnum):
    LONG = 1
    SHORT = -1

    @property
    def opposite(self) -> Side:
        return Side(-self.value)


@dataclass(frozen=True, slots=True)
class Check:
    """One condition that was examined, with the numbers behind the answer."""

    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    """Contract terms exactly as the broker reports them. Nothing here is assumed from memory."""

    name: str
    digits: int
    point: float
    tick_size: float
    tick_value_loss: float
    """Account currency lost by one lot when price moves one tick against the position."""
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int
    freeze_level_points: int
    filling_flags: int
    trade_mode: int
    execution_mode: int
    currency_profit: str
    currency_base: str = ""
    path: str = ""
    description: str = ""

    @property
    def tradable(self) -> bool:
        """May positions be opened and closed in both directions? Less than that is no market for the desk."""
        return self.trade_mode == 4  # SYMBOL_TRADE_MODE_FULL in MetaTrader

    def loss_per_lot(self, stop_distance: float) -> float:
        if not math.isfinite(stop_distance) or stop_distance <= 0:
            raise ValueError(f"stop musi byc dodatnia odlegloscia od ceny, jest {stop_distance}")
        return stop_distance / self.tick_size * self.tick_value_loss

    def min_risk(self, stop_distance: float) -> float:
        """Smallest amount that can be risked with this stop: the minimum lot decides."""
        return self.loss_per_lot(stop_distance) * self.volume_min

    def volume_for(self, risk_money: float, stop_distance: float, most: float = math.inf) -> float:
        """Largest volume up to `most` risking at most `risk_money`; zero when even the minimum lot is too
        big."""
        raw = min(risk_money / self.loss_per_lot(stop_distance), most)
        steps = math.floor(min(raw, self.volume_max) / self.volume_step + 1e-9)
        volume = round(steps * self.volume_step, 8)
        return volume if volume >= self.volume_min - 1e-12 else 0.0

    def round_price(self, price: float) -> float:
        return round(round(price / self.tick_size) * self.tick_size, self.digits)


@dataclass(frozen=True, slots=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    time: datetime

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    def entry_price(self, side: Side) -> float:
        return self.ask if side is Side.LONG else self.bid

    def exit_price(self, side: Side) -> float:
        return self.bid if side is Side.LONG else self.ask

    def age(self, now: datetime) -> timedelta:
        return now - self.time


@dataclass(frozen=True, slots=True)
class Account:
    login: int
    server: str
    is_demo: bool
    """True only when the broker explicitly reports a demo account; anything else is False."""
    currency: str
    balance: float
    equity: float
    margin_free: float
    hedging: bool
    trade_allowed: bool

    def without(self, money: float) -> Account:
        """The account as if it had so much less."""
        return replace(
            self,
            balance=self.balance - money,
            equity=self.equity - money,
            margin_free=self.margin_free - money,
        )


@dataclass(frozen=True, slots=True)
class Terminal:
    """State of the trading program itself, as opposed to the account."""

    connected: bool
    """The program has a working link to the broker's server."""
    trade_allowed: bool
    """Automatic trading is switched on, in the program and for its Python interface."""
    build: int
    ping_ms: float


@dataclass(frozen=True, slots=True)
class Position:
    ticket: int
    """Number needed to close the position. A broker may change it."""
    identifier: int
    """Number that never changes; every deal of the position carries it."""
    symbol: str
    side: Side
    volume: float
    price_open: float
    sl: float
    tp: float
    time_open: datetime
    magic: int
    comment: str
    profit: float = 0.0


@dataclass(frozen=True, slots=True)
class Deal:
    ticket: int
    order: int
    position_id: int
    symbol: str
    side: Side
    is_entry: bool
    volume: float
    price: float
    profit: float
    costs: float
    """Commission, swap and fees together; negative when paid."""
    time: datetime
    magic: int
    comment: str
    reason: str


@dataclass(frozen=True, slots=True)
class Signal:
    """A strategy's wish. It has no volume: size belongs to the risk manager."""

    strategy_id: str
    fingerprint: str
    symbol: str
    side: Side
    bar_close: datetime
    stop_distance: float
    target_distance: float | None
    hold_until: datetime
    context: dict[str, float | str] = field(default_factory=dict)


class ExitReason(StrEnum):
    STOP = "STOP"
    TARGET = "TARGET"
    TIME = "TIME"
    END_OF_DAY = "END_OF_DAY"
    SIGNAL = "SIGNAL"
    KILL = "KILL"
    """The desk stopped trading: kill switch, a limit, a halt, another mode or the end of the program."""
    BROKER = "BROKER"
    """Closed outside the desk: stop-out, manual action in the terminal, broker intervention."""


class Outcome(StrEnum):
    """What a broker answer proves. UNKNOWN is a real answer: the order may or may not exist."""

    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """Market order. `close_ticket` marks it as closing an existing position."""

    intent_id: str
    symbol: str
    side: Side
    volume: float
    sl: float
    tp: float
    max_deviation_points: int
    magic: int
    close_ticket: int | None = None
    price: float = 0.0
    """For an entry: the price for which its volume was worked out."""
    expires: datetime | None = None
    """For an entry: later it must not leave any more."""
    called_off: Callable[[], str] = field(default=lambda: "", compare=False, repr=False)
    """For an entry: why nothing may be opened any more, or an empty text. It is asked last of all."""

    def worse(self, price: float, point: float) -> int:
        """By how many points the price is worse than the one the volume was worked out for."""
        return round((price - self.price) / point) * self.side

    def outdated(self, price: float, point: float, now: datetime) -> str:
        """Why this must not leave any more, or an empty text. A position goes at any price and any time.

        A price that has moved the other way counts as well: the stop stays where it is, so this would be
        a trade that no strategy has asked for.
        """
        if self.close_ticket is not None:
            return ""
        if self.expires is None or now > self.expires:
            return "nie wyslano, bo minal czas tego sygnalu"
        if abs(self.worse(price, point)) > self.max_deviation_points:
            return f"nie wyslano, bo cena uciekla z {self.price:.10g} na {price:.10g}"
        return f"nie wyslano, {why}" if (why := self.called_off()) else ""


@dataclass(frozen=True, slots=True)
class OrderResult:
    outcome: Outcome
    code: int
    message: str
    order: int = 0
    deal: int = 0
    price: float = 0.0
    volume: float = 0.0
