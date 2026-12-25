"""The Trade Gate: every condition an order has to meet, examined in one place.

It decides from what it is given and changes nothing. The answer lists all conditions, also those that
hold, so the journal explains every accepted and every refused order.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from desk.broker.base import BrokerError, Market
from desk.domain import QUOTE_AGE, Account, Check, Mode, Quote, Signal, SymbolSpec, Terminal
from desk.markets import bet
from desk.registry import Entry
from desk.releases import Window
from desk.risk import Assessment, RiskLimits, RiskState, assess

#: A signal lives this long. Later the price has moved on and the lab knows nothing about the result.
SIGNAL_AGE = timedelta(seconds=60)
#: Spread allowed at an entry, in multiples of the usual one at this hour ...
SPREAD = 3.0
#: ... or as a share of the distance to the stop, where it costs next to nothing.
CHEAP = 0.02
#: Largest disagreement between the published contract terms and the broker's calculator.
MONEY = 0.05
#: Slippage accepted at an entry, as a share of the distance to the stop.
SLIP = 0.1
#: Conditions that may pass by themselves within the life of a signal.
_PASSING = {"connection", "quote", "spread", "stop_distance", "books", "broker"}


@dataclass(frozen=True, slots=True)
class Desk:
    """What concerns every order, whatever its market."""

    now: datetime
    mode: Mode
    killed: str
    pinned: tuple[int, str]
    """Number and server of the only account the desk may trade on."""
    account: Account
    terminal: Terminal
    doubts: tuple[str, ...]
    """Everything the books and the broker disagree about."""
    calendar: tuple[str, ...]
    """Releases that should be known by now and are not."""
    experiments: bool
    risk: RiskState


@dataclass(frozen=True, slots=True)
class Place:
    """The market in which something is to be opened."""

    market: str
    spec: SymbolSpec
    quote: Quote
    usual_spread: float | None
    closes: datetime
    """Moment by which today's positions in this market are closed."""
    windows: tuple[Window, ...]


@dataclass(frozen=True, slots=True)
class Verdict:
    checks: tuple[Check, ...]
    volume: float
    risk: float
    price: float
    sl: float
    tp: float
    """Zero when the strategy has no target."""
    deviation: int = 0
    """Points that the fill may be worse than `price`, where the broker lets us choose."""

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def worth_waiting(self) -> bool:
        """Refused only because of something that can pass within seconds."""
        failed = {c.name for c in self.checks if not c.ok}
        return bool(failed) and failed <= _PASSING


def standing(desk: Desk) -> list[Check]:
    """Conditions that hold or fail for every order at this moment."""
    live, account = desk.mode is Mode.DEMO, desk.account
    login, server = desk.pinned
    ours = bool(login) and (account.login, account.server) == (login, server)
    linked = desk.terminal.connected
    allowed = not live or (account.trade_allowed and desk.terminal.trade_allowed)
    return [
        Check("kill", not desk.killed, desk.killed or "wylacznik awaryjny nie jest wcisniety"),
        Check(
            "demo_account",
            not live or (account.is_demo and ours),
            "rachunek demonstracyjny z konfiguracji"
            if account.is_demo and ours
            else "to nie jest rachunek demonstracyjny wpisany w konfiguracji"
            if live
            else "DRY RUN, zlecenia nie opuszczaja programu",
        ),
        Check(
            "connection",
            linked,
            "terminal ma polaczenie z brokerem" if linked else "terminal nie ma polaczenia z brokerem",
        ),
        Check(
            "trading_allowed",
            allowed,
            "handel automatyczny jest wlaczony"
            if live and allowed
            else "handel automatyczny jest wylaczony, w terminalu albo na rachunku"
            if live
            else "DRY RUN nie potrzebuje zgody na handel",
        ),
        Check(
            "books",
            not desk.doubts,
            "; ".join(desk.doubts) or "zapisy zgadzaja sie z pozycjami u brokera",
        ),
        Check(
            "calendar",
            not desk.calendar,
            f"brak w kalendarzu: {', '.join(desk.calendar)}" if desk.calendar else "kalendarz jest pelny",
        ),
        Check("halt", not desk.risk.halted, desk.risk.halted or "brak blokady"),
        Check("day", not desk.risk.over, desk.risk.over or "dzienny limit straty nie zostal przekroczony"),
    ]


def examine(
    desk: Desk, place: Place, signal: Signal, entry: Entry, limits: RiskLimits, broker: Market
) -> Verdict:
    spec, quote, side = place.spec, place.quote, signal.side
    price = quote.entry_price(side)
    sl = spec.round_price(price - side * signal.stop_distance)
    target = signal.target_distance
    tp = spec.round_price(price + side * target) if target else 0.0

    size = _size(desk, place, signal, limits, price, broker)
    checks = [*standing(desk), *_market(desk, place, signal, entry)]
    checks += [c for c in size.checks if c.name != "halt"]
    if size.volume > 0:
        checks += _money(desk, place, signal, size, limits, price, sl, broker)
    slip = max(1, round(SLIP * signal.stop_distance / spec.point))
    return Verdict(tuple(checks), size.volume, size.risk, price, sl, tp, slip)


def _size(
    desk: Desk, place: Place, signal: Signal, limits: RiskLimits, price: float, broker: Market
) -> Assessment:
    """As large as its risk allows, and smaller when the broker would block too much money for it."""
    size_up = partial(
        assess, desk.risk, limits, place.spec, signal.stop_distance, bet=bet(place.market, signal.side)
    )
    size, free = size_up(), limits.margin * desk.account.margin_free
    if size.volume <= 0 or free <= 0:
        return size
    try:
        margin = broker.margin(place.spec.name, signal.side, size.volume, price)
    except BrokerError:
        return size  # `_money` asks again and tells it
    if margin <= free:
        return size
    smaller = size_up(most=size.volume * free / margin)
    return smaller if smaller.volume > 0 else size


def _market(desk: Desk, place: Place, signal: Signal, entry: Entry) -> list[Check]:
    now, spec, quote = desk.now, place.spec, place.quote
    age, last = quote.age(now), min(place.closes, signal.hold_until)
    usual = place.usual_spread
    limit = None if usual is None else max(SPREAD * usual, CHEAP * signal.stop_distance)
    nearest = spec.stops_level_points * spec.point + quote.spread
    quiet = dict.fromkeys(w.reason for w in place.windows if w.start <= now < w.stop)
    return [
        admitted(desk, entry),
        Check(
            "signal",
            timedelta(0) <= now - signal.bar_close <= SIGNAL_AGE,
            f"sygnal sprzed {(now - signal.bar_close).total_seconds():.0f} s",
        ),
        Check(
            "quote",
            age <= QUOTE_AGE and 0 < quote.bid <= quote.ask,
            f"notowanie {quote.bid:g} / {quote.ask:g} sprzed {age.total_seconds():.0f} s",
        ),
        Check(
            "spread",
            limit is not None and quote.spread <= limit * (1 + 1e-9),
            f"spread {quote.spread:g}, dozwolony {limit:g}"
            if limit is not None
            else "nieznany zwykly spread o tej godzinie",
        ),
        Check("symbol_open", spec.tradable, f"tryb handlu instrumentem: {spec.trade_mode}"),
        Check("time_left", now < last, f"pozycje w tym rynku zamykane sa o {last:%H:%M} UTC"),
        Check(
            "release",
            not quiet,
            f"przerwa z powodu publikacji: {', '.join(quiet)}" if quiet else "brak waznych publikacji",
        ),
        Check(
            "stop_distance",
            signal.stop_distance >= nearest,
            f"stop {signal.stop_distance:g} od ceny, broker wymaga co najmniej {nearest:g}",
        ),
    ]


def admitted(desk: Desk, entry: Entry) -> Check:
    """May this strategy trade at all, whatever it wants?"""
    if not entry.current:
        return Check("strategy", False, "kod strategii albo lista jej rynkow zmienily sie od badania")
    if entry.status == "APPROVED":
        return Check("strategy", True, "strategia zatwierdzona w badaniu")
    if entry.status != "EXPERIMENT":
        return Check("strategy", False, f"strategia ma stan {entry.status}: {entry.reason}")
    allowed = desk.mode is Mode.DRY_RUN or desk.experiments
    return Check(
        "strategy", allowed, "strategia bez dowodu, eksperymenty " + ("wlaczone" if allowed else "wylaczone")
    )


def _money(
    desk: Desk,
    place: Place,
    signal: Signal,
    size: Assessment,
    limits: RiskLimits,
    price: float,
    sl: float,
    broker: Market,
) -> Sequence[Check]:
    """Ask the broker's own calculator. Published contract terms have been seen ten times wrong."""
    name, side, volume, risk = place.spec.name, signal.side, size.volume, size.risk
    try:
        loss = broker.loss(name, side, volume, price, sl)
        margin = broker.margin(name, side, volume, price)
    except BrokerError as exc:
        return [Check("broker", False, f"kalkulator brokera nie odpowiada: {exc}")]
    free = limits.margin * desk.account.margin_free
    return [
        Check(
            "money",
            abs(loss - risk) <= MONEY * risk,
            f"strata przy stopie wedlug brokera {loss:.2f}, wedlug specyfikacji {risk:.2f}",
        ),
        Check("margin", margin <= free, f"depozyt {margin:.2f}, dozwolony {free:.2f}"),
    ]
