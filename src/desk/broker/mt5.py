"""MetaTrader 5 through its official Python package.

The package drives a terminal on the same Windows machine. Four of its habits shape this module.

- It does not raise. A failed call returns None or False, and `last_error` knows the reason.
- It accepts plain numbers of exactly the right type and texts of at most 29 characters, and it says
  nothing about a misspelt key: a typo in "sl" would open a position without a stop.
- A call stops the whole Python process until the terminal answers, with no time limit. An order can
  take three minutes, so whoever calls reports itself busy first.
- Its times are the wall clock of the broker's server written as if that were UTC, in the answers and
  in the questions. Asked with plain UTC it returns other bars, without any error.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import polars as pl

from desk.broker.base import BrokerError, NoClock, fresh
from desk.clock import (
    MAX_CALIBRATION_ERROR,
    Clock,
    ClockError,
    Seconds,
    ServerZone,
    detect_server_zone,
    server_offset,
)
from desk.config import BrokerSettings
from desk.data.schema import BAR_SCHEMA
from desk.domain import (
    Account,
    Deal,
    OrderRequest,
    OrderResult,
    Outcome,
    Position,
    Quote,
    Side,
    SymbolSpec,
    Terminal,
)
from desk.markets import match

# Names and numbers of the package, which exists only on Windows; a test compares them with its source.
TIMEFRAME_M1, TIMEFRAME_H1 = 1, 16385
TRADE_ACTION_DEAL = 1
ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
#: Bits of `filling_mode`, which are not the numbers of the types above. The package lacks them.
SYMBOL_FILLING_FOK, SYMBOL_FILLING_IOC = 1, 2
SYMBOL_TRADE_EXECUTION_REQUEST, SYMBOL_TRADE_EXECUTION_INSTANT, SYMBOL_TRADE_EXECUTION_EXCHANGE = 0, 1, 3
POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
DEAL_TYPE_BUY, DEAL_TYPE_SELL = 0, 1
DEAL_ENTRY_IN = 0
ACCOUNT_TRADE_MODE_DEMO = 0
ACCOUNT_MARGIN_MODE_RETAIL_NETTING, ACCOUNT_MARGIN_MODE_EXCHANGE, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0, 1, 2
RES_S_OK, RES_E_FAIL, RES_E_INVALID_PARAMS, RES_E_NO_MEMORY, RES_E_NOT_FOUND = 1, -1, -2, -3, -4
RES_E_INVALID_VERSION, RES_E_AUTH_FAILED, RES_E_UNSUPPORTED, RES_E_AUTO_TRADING_DISABLED = -5, -6, -7, -8
RES_E_INTERNAL_FAIL, RES_E_INTERNAL_FAIL_SEND, RES_E_INTERNAL_FAIL_RECEIVE = -10000, -10001, -10002
RES_E_INTERNAL_FAIL_INIT, RES_E_INTERNAL_FAIL_CONNECT, RES_E_INTERNAL_FAIL_TIMEOUT = -10003, -10004, -10005

_CUT_OFF = "przerwana lacznosc z terminalem"
_HINTS = {
    RES_S_OK: "terminal nie podal zadnych danych",
    RES_E_FAIL: "terminal nie odpowiada albo odrzucil pytanie",
    RES_E_INVALID_PARAMS: "pakiet nie przyjal tych danych",
    RES_E_NO_MEMORY: "terminalowi brakuje pamieci",
    RES_E_NOT_FOUND: "broker tego nie ma",
    RES_E_INVALID_VERSION: "terminal i pakiet Pythona do siebie nie pasuja, zaktualizuj terminal",
    RES_E_AUTH_FAILED: "terminal odmowil dostepu",
    RES_E_UNSUPPORTED: "ten terminal tego nie potrafi, zaktualizuj go",
    RES_E_AUTO_TRADING_DISABLED: "handel z Pythona jest wylaczony w opcjach terminala (Expert Advisors)",
    RES_E_INTERNAL_FAIL: _CUT_OFF,
    RES_E_INTERNAL_FAIL_SEND: _CUT_OFF,
    RES_E_INTERNAL_FAIL_RECEIVE: _CUT_OFF,
    RES_E_INTERNAL_FAIL_INIT: "nie udalo sie uruchomic terminala, sprawdz sciezke w konfiguracji",
    RES_E_INTERNAL_FAIL_CONNECT: "terminal nie odpowiada",
    RES_E_INTERNAL_FAIL_TIMEOUT: "terminal nie wpuszcza programu: zaloguj sie recznie w terminalu i zapisz"
    " haslo, zamknij tez okna, ktore czekaja na klikniecie",
}
#: Errors that come before the order is handed to the terminal. After any other it may be on its way.
_NOT_SENT = (RES_E_INVALID_PARAMS, RES_E_AUTO_TRADING_DISABLED, RES_E_INTERNAL_FAIL_CONNECT)
#: Answers after which the order may still be filled, even half an hour later.
_IN_DOUBT = {
    10008: "zlecenie przyjete, ale jeszcze nie zrealizowane",
    10011: "blad w trakcie przetwarzania zlecenia",
    10012: "serwer brokera nie odpowiedzial na czas",
    10028: "zlecenie jest wlasnie przetwarzane",
    10031: "brak polaczenia z serwerem brokera",
}
_REFUSED = {
    10004: "cena zmienila sie przed realizacja",
    10006: "broker odrzucil zlecenie",
    10007: "zlecenie anulowane",
    10013: "niepoprawne zlecenie",
    10014: "niepoprawna wielkosc",
    10015: "niepoprawna cena",
    10016: "niepoprawny stop loss albo take profit",
    10017: "handel jest wylaczony",
    10018: "rynek jest zamkniety",
    10019: "za malo wolnych srodkow",
    10020: "ceny sie zmienily",
    10021: "brak notowan",
    10022: "niepoprawny termin waznosci",
    10023: "stan zlecenia zmienil sie",
    10024: "za duzo zapytan",
    10025: "zlecenie niczego nie zmienia",
    10026: "serwer brokera zabrania handlu automatycznego",
    10027: "handel automatyczny jest wylaczony w terminalu",
    10029: "zlecenie albo pozycja sa zamrozone",
    10030: "niedozwolony sposob realizacji",
    10032: "niedozwolone na rachunku demo",
    10033: "za duzo zlecen oczekujacych",
    10034: "za duza laczna wielkosc na tym instrumencie",
    10035: "niedozwolony rodzaj zlecenia",
    10036: "pozycja jest juz zamknieta",
    10038: "wielkosc wieksza niz pozycja",
    10039: "zlecenie zamkniecia juz istnieje",
    10040: "za duzo otwartych pozycji",
    10041: "zlecenie oczekujace odrzucone",
    10042: "dozwolone sa tylko pozycje dlugie",
    10043: "dozwolone sa tylko pozycje krotkie",
    10044: "dozwolone jest tylko zamykanie pozycji",
    10045: "pozycje trzeba zamykac w kolejnosci otwarcia",
    10046: "pozycje przeciwne sa niedozwolone",
}
#: What an answer proves, and in words. A code that nobody has documented proves nothing: the terminal
#: updates itself and may bring new ones.
_ANSWERS = {
    10009: (Outcome.FILLED, "zlecenie zrealizowane"),
    10010: (Outcome.PARTIAL, "zlecenie zrealizowane czesciowo"),
    **{code: (Outcome.UNKNOWN, text) for code, text in _IN_DOUBT.items()},
    **{code: (Outcome.REJECTED, text) for code, text in _REFUSED.items()},
}
_UNDOCUMENTED = (Outcome.UNKNOWN, "nieznana odpowiedz brokera")
_LONGEST_COMMENT = 29
_ORDER_TYPES = {Side.LONG: ORDER_TYPE_BUY, Side.SHORT: ORDER_TYPE_SELL}
_POSITION_SIDES = {POSITION_TYPE_BUY: Side.LONG, POSITION_TYPE_SELL: Side.SHORT}
_DEAL_SIDES = {DEAL_TYPE_BUY: Side.LONG, DEAL_TYPE_SELL: Side.SHORT}
#: Endings of the DEAL_REASON_* names, by number.
_REASONS = dict(
    enumerate(("CLIENT", "MOBILE", "WEB", "EXPERT", "SL", "TP", "SO", "ROLLOVER", "VMARGIN", "SPLIT"))
)
_PRICES = ("open", "high", "low", "close")
_NO_BARS = np.empty(
    0, dtype=[("time", "<i8"), *((p, "<f8") for p in _PRICES), ("tick_volume", "<u8"), ("spread", "<i4")]
)

_START_TIMEOUT = 60_000  # milliseconds, enough for a terminal that has to start and log in first
_HOUR, _DAY = 3600, 86400
#: Server times that can be real, in seconds: from the second day of 1970 to the year 2106.
_FIRST_STAMP, _LAST_STAMP = _DAY, 2**32
#: The longest regular silence of a market is a little over four days, for European indices at Easter.
LONGEST_PAUSE = timedelta(days=5)
_CHUNK = timedelta(days=28)
_DOWNLOAD_TRIES, _DOWNLOAD_PATIENCE, _DOWNLOAD_PAUSE = 30, 4, 2.0
_LISTEN_SECONDS = 10
_FIRST_QUOTE_SECONDS = 5
#: How often an entry is prepared, the seconds in between, and how long its answers may take.
_TRIES, _TRY_PAUSE, _QUICK = 5, 0.5, timedelta(seconds=3)
#: The list of positions can lag behind an order, and the order behind its answer. After this time what
#: the list shows is believed again.
_LIST_DELAY = timedelta(minutes=1)
#: Largest disagreement at which the broker's own tick value is still believed.
_TICK_VALUE_TOLERANCE = 0.05
#: No price, step or value of a real contract is smaller. A division by such a number has no end.
_TINY = 1e-12


class Mt5Broker:
    """One terminal with one account. After any failure `connect` may simply be called again.

    The account found by the first `connect` stays the only one for the life of this object. When the
    terminal is logged in to another, calls about the account fail instead of taking its positions for
    ours.
    """

    zone: ServerZone | None
    """Rule of the server's clock. While it is unknown, every call that involves a time fails."""
    hedging: bool
    """The account can hold several positions in one symbol, also opposite ones."""

    def __init__(
        self, settings: BrokerSettings, clock: Clock, api: Any | None = None, *, gold: str = ""
    ) -> None:
        """`gold` is the broker's name of gold when `desk.markets.match` does not recognise it."""
        self._settings, self._clock, self._gold = settings, clock, gold
        self._api: Any = api
        self._identity: tuple[int, str] | None = (settings.login, settings.server) if settings.login else None
        self._under_way: dict[tuple[int, float], tuple[datetime, Outcome]] = {}
        """Closing orders that were not refused, by ticket and volume of the position before them."""
        self._reset()

    def _reset(self) -> None:
        self.zone, self.hedging = None, False
        self._down = "brak polaczenia z terminalem MetaTrader 5"
        """Why nothing can be asked; empty while the terminal answers."""
        self._no_time = ""
        self._silent: set[str] = set()
        """Symbols whose first quote has been awaited in vain."""

    # -- connection --------------------------------------------------------------------------

    def connect(self) -> None:
        """Start or find the terminal, check the account and learn the server's clock.

        When only the clock cannot be learned, the questions without a time still work afterwards.
        """
        self.close()
        try:
            self._start()
            self.hedging = self.account().hedging
        except BrokerError as exc:
            self.close()
            self._down = str(exc)
            raise
        try:
            self.zone = self._find_zone()
        except (BrokerError, ClockError) as exc:
            self._no_time = f"nieznany czas serwera brokera: {exc}"
            raise NoClock(self._no_time, getattr(exc, "code", 0)) from exc

    def close(self) -> None:
        if self._api is not None:
            with suppress(Exception):
                self._api.shutdown()
        self._reset()

    def _start(self) -> None:
        if self._api is None:
            try:
                import MetaTrader5
            except ImportError as exc:
                raise BrokerError(
                    f"nie da sie wczytac pakietu MetaTrader5, ktory dziala tylko w Windows: {exc}"
                ) from exc
            self._api = MetaTrader5
        self._down = ""
        # no login and no password on purpose: the terminal remembers the account it was logged in to
        self._ask("MetaTrader 5", "initialize", path=self._settings.terminal, timeout=_START_TIMEOUT)

    def _ask(self, what: str, function: str, *args: Any, **kwargs: Any) -> Any:
        """The package's answer. Everything that can go wrong with it ends as a `BrokerError`."""
        if self._down:
            raise BrokerError(self._down)
        try:
            answer = getattr(self._api, function)(*args, **kwargs)
            if answer is not None and answer is not False:
                return answer
            code, reason = self._last_error()
        except Exception as exc:
            raise BrokerError(f"{what}: {type(exc).__name__}: {exc}") from exc
        raise BrokerError(f"{what}: {reason}", code)

    def _last_error(self) -> tuple[int, str]:
        code, text = self._api.last_error()
        return int(code), f"{_HINTS.get(code, 'nieznany blad')} (blad {code}: {text})"

    # -- account and terminal ----------------------------------------------------------------

    def terminal(self) -> Terminal:
        what = "stan terminala"
        info = _complete(self._ask(what, "terminal_info"), what, whole="build", real="ping_last")
        return Terminal(
            # a switch that is not shown counts as the answer "no"
            connected=getattr(info, "connected", None) is True,
            trade_allowed=getattr(info, "trade_allowed", None) is True
            and getattr(info, "tradeapi_disabled", None) is False,
            build=info.build,
            ping_ms=info.ping_last / 1000,
        )

    def account(self) -> Account:
        what = "dane rachunku"
        info = _complete(
            self._ask(what, "account_info"),
            what,
            whole="login margin_mode",
            real="balance credit equity margin_free",
            text="server currency",
        )
        if not info.login:  # with its zeros an empty answer would even pass for a demo account
            raise BrokerError("w terminalu nikt nie jest zalogowany: zaloguj sie na swoje konto demo")
        found = (info.login, info.server)
        self._identity = self._identity or found
        if found != self._identity:
            raise BrokerError(
                f"w terminalu jest rachunek {masked(*found)}, a system pracuje na {masked(*self._identity)}"
            )
        if info.margin_mode not in (
            ACCOUNT_MARGIN_MODE_RETAIL_NETTING,
            ACCOUNT_MARGIN_MODE_EXCHANGE,
            ACCOUNT_MARGIN_MODE_RETAIL_HEDGING,
        ):
            raise BrokerError(f"nieznany rodzaj rachunku (margin_mode {info.margin_mode})")
        mode = getattr(info, "trade_mode", None)
        return Account(
            login=found[0],
            server=found[1],
            # `type is int`, because False and 0.0 also equal the number of a demo account
            is_demo=type(mode) is int and mode == ACCOUNT_TRADE_MODE_DEMO,
            currency=info.currency,
            balance=info.balance,
            # a bonus is the broker's money: no trade may live on it, and it can be taken back at any time
            equity=info.equity - info.credit,
            margin_free=info.margin_free - info.credit,
            hedging=info.margin_mode == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING,
            trade_allowed=getattr(info, "trade_allowed", None) is True
            and getattr(info, "trade_expert", None) is True,
        )

    def positions(self, *, to_close: bool = False) -> list[Position]:
        self.account()
        what = "lista pozycji"
        rows = [
            _complete(
                p,
                what,
                whole="ticket identifier type time_msc magic",
                real="volume price_open sl tp profit",
                text="symbol comment",
            )
            for p in self._ask(what, "positions_get")
        ]
        if strange := [p.type for p in rows if p.type not in _POSITION_SIDES]:
            raise BrokerError(f"{what}: nieznany rodzaj pozycji {strange[0]}")
        try:
            opened = self._moments([p.time_msc for p in rows])
        except BrokerError:
            if not to_close:
                raise
            opened = [self._clock.now()] * len(rows)
        return [
            Position(
                ticket=p.ticket,
                identifier=p.identifier,
                symbol=p.symbol,
                side=_POSITION_SIDES[p.type],
                volume=p.volume,
                price_open=p.price_open,
                sl=p.sl,
                tp=p.tp,
                time_open=time,
                magic=p.magic,
                comment=p.comment,
                profit=p.profit,
            )
            for p, time in zip(rows, opened, strict=True)
        ]

    def deals(self, start: datetime, end: datetime) -> list[Deal]:
        """Purchases and sales only: deposits, credits and charges booked on their own are left out.

        `reason` is the ending of the package's DEAL_REASON_* name: SL, TP, SO for a stop-out, EXPERT
        for an order from Python, CLIENT, MOBILE or WEB for a person.
        """
        self.account()
        what = "historia transakcji"
        rows = [
            _complete(
                d,
                what,
                whole="ticket order position_id entry reason time_msc magic",
                real="volume price profit commission swap fee",
                text="symbol comment",
            )
            for d in self._ask(what, "history_deals_get", *self._window(start, end))
            if _complete(d, what, whole="type").type in _DEAL_SIDES
        ]
        found = [
            Deal(
                ticket=d.ticket,
                order=d.order,
                position_id=d.position_id,
                symbol=d.symbol,
                side=_DEAL_SIDES[d.type],
                is_entry=d.entry == DEAL_ENTRY_IN,
                volume=d.volume,
                price=d.price,
                profit=d.profit,
                costs=d.commission + d.swap + d.fee,
                time=time,
                magic=d.magic,
                comment=d.comment,
                reason=_REASONS.get(d.reason, str(d.reason)),
            )
            for d, time in zip(rows, self._moments([d.time_msc for d in rows]), strict=True)
        ]
        return sorted((d for d in found if start <= d.time < end), key=lambda d: (d.time, d.ticket))

    # -- orders ------------------------------------------------------------------------------

    def check(self, request: OrderRequest) -> OrderResult:
        """Ask whether the order would be accepted. Like `send` it raises only for a senseless request."""
        _validate(request)
        try:
            self._target(request)
            answer = self._ask("sprawdzenie zlecenia", "order_check", self._order(request))
            code = _code(answer)
            if code == 0:
                return OrderResult(Outcome.FILLED, 0, "broker przyjalby to zlecenie")
            _, text = _ANSWERS.get(code, _UNDOCUMENTED)
            return OrderResult(Outcome.REJECTED, code, _with_comment(text, answer.comment))
        except Exception as exc:  # noqa: BLE001 - what cannot be checked must not be sent
            return _not_sent(exc)

    def send(self, request: OrderRequest) -> OrderResult:
        """Send one market order, once. A `BrokerError` means a senseless request that never left.

        An order that could not be prepared, because the account is not certainly our demo account or a
        price is missing, is REJECTED: it was not sent either.
        """
        _validate(request)
        try:
            target = self._target(request)
            order = self._ready(request)
        except Exception as exc:  # noqa: BLE001 - whatever it is, nothing has left yet
            return _not_sent(exc)
        try:
            result = self._read(self._api.order_send(order))
        except Exception as exc:  # noqa: BLE001 - from here on the order may exist, whatever went wrong
            return OrderResult(Outcome.UNKNOWN, 0, f"blad przy wysylaniu: {type(exc).__name__}: {exc}")
        if target and result.outcome is not Outcome.REJECTED:
            self._under_way[target] = self._clock.now(), result.outcome
        return result

    def _target(self, request: OrderRequest) -> tuple[int, float] | None:
        """Ticket and volume of the position that a closing order is about, as it is listed now.

        None when nobody has to look, because the server of a hedging account knows the ticket. A netting
        account finds the position by its symbol, whatever ticket the order names. An order that comes too
        late, because the stop was faster, would open an opposite position there, without a stop. So it is
        refused, like a second order while the list may not yet show what the first one has changed.
        """
        if request.close_ticket is None or self.hedging:
            return None
        rows = self._ask("lista pozycji", "positions_get")
        found = next((p for p in rows if p.ticket == request.close_ticket), None)
        if found is None:
            raise _refused(10036)
        listed = (request.close_ticket, found.volume)
        sent, outcome = self._under_way.get(listed, (None, None))
        if sent and timedelta() <= self._clock.now() - sent < _LIST_DELAY:
            if outcome is Outcome.UNKNOWN:
                raise BrokerError("poprzednie zlecenie zamkniecia moze byc jeszcze w drodze")
            text = "broker potwierdzil juz zamkniecie, lista pozycji jeszcze go nie pokazuje"
            raise BrokerError(text, 10036)
        if _POSITION_SIDES.get(found.type) is not request.side.opposite:
            raise _refused(10013)
        if request.volume > found.volume + 1e-9:
            raise _refused(10038)
        return listed

    def _ready(self, request: OrderRequest) -> dict[str, Any]:
        """The order as it can leave this very moment.

        Nothing has left yet, so an entry is simply prepared again when a question got no answer, and also
        when the answers took long, because its price is an old one by then. Whoever closes a position
        repeats the order anyway.
        """
        if request.close_ticket is not None:
            return self._order(request)
        problem = BrokerError("nie wyslano, bo terminal odpowiada za wolno i cena w zleceniu bylaby stara")
        for _ in range(_TRIES):
            begun = self._clock.now()
            try:
                order = self._order(request)
            except BrokerError as exc:
                if exc.code >= 0 or (request.expires and self._clock.now() > request.expires):
                    raise
                problem = exc
            else:
                if timedelta() <= self._clock.now() - begun <= _QUICK:
                    return order
            self._clock.sleep(_TRY_PAUSE)
        raise problem

    def _order(self, request: OrderRequest) -> dict[str, Any]:
        """The request in the package's words, for the demo account and nothing else.

        The account is looked at last, so that it cannot change while a new symbol waits for its first
        quote, and the clock after it.
        """
        if request.close_ticket is None:
            price = fresh(self.quote(request.symbol), self._clock.now()).entry_price(request.side)
        else:  # at any price, and the time of the quote may be unknown
            tick = self._tick(request.symbol)
            price = tick.ask if request.side is Side.LONG else tick.bid
        info = self._info(request.symbol)
        order: dict[str, Any] = {
            "action": TRADE_ACTION_DEAL,
            "symbol": request.symbol,
            "type": _ORDER_TYPES[request.side],
            "volume": float(request.volume),
            "price": float(price),
            "deviation": int(request.max_deviation_points),
            "magic": int(request.magic),
            "comment": request.intent_id,
            "type_time": ORDER_TIME_GTC,
            "type_filling": _filling(info),
        }
        if request.close_ticket is None:
            order |= {"sl": float(request.sl), "tp": float(request.tp)}
            # the broker counts from the price in the order, and part of the slippage may be used up by now
            order["deviation"] -= max(0, request.worse(price, _positive(info, "point", request.symbol)))
        else:  # without the ticket a hedging account would open an opposite position instead
            order["position"] = int(request.close_ticket)
        if not self.account().is_demo:
            raise BrokerError("rachunek nie jest na pewno kontem demo, niczego nie wyslano")
        if not self._settings.login:  # it may be the account of another desk
            raise BrokerError("nie wybrano rachunku, niczego nie wyslano: wpisz login i server w desk.toml")
        if why := request.outdated(price, info.point, self._clock.now()):
            raise BrokerError(why)
        return order

    def _read(self, answer: Any) -> OrderResult:
        if answer is None:
            code, reason = self._last_error()
            outcome = Outcome.REJECTED if code in _NOT_SENT else Outcome.UNKNOWN
            return OrderResult(outcome, code, f"brak odpowiedzi na zlecenie: {reason}")
        code = _code(answer)
        outcome, text = _ANSWERS.get(code, _UNDOCUMENTED)
        return OrderResult(
            outcome,
            code,
            _with_comment(text, answer.comment),
            order=int(answer.order or 0),
            deal=int(answer.deal or 0),
            price=float(answer.price or 0),
            volume=float(answer.volume or 0),
        )

    # -- the server's clock ------------------------------------------------------------------

    def _find_zone(self) -> ServerZone:
        """Read the rule from a year of hourly gold bars: gold is silent from 17:00 to 18:00 New York.

        Any spot gold with quotes will do. The plainest name goes first: it usually has the longest
        history.
        """
        known = sorted((s for s in self.symbols() if match(s) == "XAUUSD"), key=lambda s: (len(s), s))
        names = [self._gold] if self._gold else known
        if not names:
            raise ClockError("nie rozpoznano zlota u brokera, wpisz jego nazwe w [symbols] jako XAUUSD")
        now, problems, code = int(self._clock.now().timestamp()), [], 0
        for symbol in names:
            try:
                self._tick(symbol)
                bars = self._rates(symbol, TIMEFRAME_H1, now - 366 * _DAY, now + _DAY)
                zone = detect_server_zone(bars["time"])
            except (BrokerError, ClockError) as exc:
                problems.append(f"{symbol}: {exc}")
                code = min(code, getattr(exc, "code", 0))
                continue
            self._confirm(zone, symbol)
            return zone
        if code <= RES_E_INTERNAL_FAIL:  # the terminal is mute, whatever it was asked
            raise BrokerError("; ".join(problems), code)
        raise ClockError("; ".join(problems))

    def _confirm(self, zone: ServerZone, symbol: str) -> None:
        """Compare the rule with quotes that are arriving now.

        Only a quote that has just moved on is known to be fresh. One that stands still may be days old,
        and then it says nothing about the clock.
        """
        before = self._tick(symbol).time_msc
        for _ in range(_LISTEN_SECONDS):
            self._clock.sleep(1)
            stamp = self._tick(symbol).time_msc
            if 0 < stamp - before <= 60_000:  # a larger jump is an old quote replaced by a less old one
                now = self._clock.now()
                try:
                    offset = server_offset(stamp / 1000, now)
                except ClockError as exc:
                    raise ClockError(f"zegar tego komputera albo notowania sa bledne: {exc}") from exc
                expected = float(zone.from_utc([now.timestamp()])[0]) - now.timestamp()
                if round(offset.total_seconds() - expected):
                    raise ClockError(
                        f"notowania {symbol} wyprzedzaja UTC o {offset}, a regula {zone.name} z historii"
                        f" daje {timedelta(seconds=round(expected))}: broker przestawil czas serwera"
                        " albo zegar komputera jest bledny"
                    )
                return
            before = stamp

    def _rule(self) -> ServerZone:
        if self._down or self.zone is None:
            raise BrokerError(self._down or self._no_time)
        return self.zone

    def _moments(self, milliseconds: Sequence[int]) -> list[datetime]:
        seconds = self._utc(np.asarray(milliseconds, dtype=np.float64) / 1000)
        if np.isnan(seconds).any():
            raise BrokerError("terminal podal czas, ktorego zegar serwera nigdy nie pokazuje")
        return [datetime.fromtimestamp(s, UTC) for s in seconds.tolist()]

    def _utc(self, server: Seconds) -> Seconds:
        """UTC seconds for seconds of the server's clock, NaN for a time that it never shows.

        Absurd numbers are sorted out before they are converted: Windows cannot express a time before 1970,
        and polars answers a number that is far too large by ending the process.
        """
        real = (server > _FIRST_STAMP) & (server < _LAST_STAMP)
        utc = self._rule().to_utc(np.where(real, server, _FIRST_STAMP))
        return np.where(real, utc, np.nan)

    def _window(self, start: datetime, end: datetime) -> tuple[int, int]:
        """A period as the package wants to be asked about it, one hour wider on both sides.

        On the day when the server's clock is set back, the later moment can have the smaller number.
        """
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("czas bez strefy: oczekiwano UTC")
        since, until = self._rule().from_utc([start.timestamp(), end.timestamp()])
        return int(since) - _HOUR, int(until) + _HOUR

    # -- prices ------------------------------------------------------------------------------

    def quote(self, symbol: str) -> Quote:
        tick = self._tick(symbol)
        made = self._moments([tick.time_msc])[0]
        ahead = made - self._clock.now()
        if ahead > MAX_CALIBRATION_ERROR:
            raise BrokerError(
                f"{symbol}: notowanie z przyszlosci ({ahead}), zly zegar komputera albo czas serwera"
            )
        return Quote(symbol, tick.bid, tick.ask, made)

    def _tick(self, symbol: str) -> Any:
        """The latest quote with sensible prices; its time is still that of the server's clock."""
        self._info(symbol)
        problem = f"{symbol}: brak poprawnego notowania"
        answer = self._ask(f"notowanie {symbol}", "symbol_info_tick", symbol)
        tick = _complete(answer, problem, whole="time_msc", real="bid ask")
        if not 0 < tick.bid <= tick.ask or tick.time_msc <= 0:
            raise BrokerError(f"{problem} (bid {tick.bid}, ask {tick.ask})")
        return tick

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Minute bars, the unfinished one included. The ask side is the bid plus the spread of the bar.

        A bar at a time that never was or with impossible prices is left out like a minute without
        quotes. A long period can take a minute when the terminal has to download it first.
        """
        point = _positive(self._info(symbol), "point", symbol)
        parts = [pl.DataFrame(schema=BAR_SCHEMA)]
        while start < end:
            stop = min(start + _CHUNK, end)
            rates = self._rates(symbol, TIMEFRAME_M1, *self._window(start, stop))
            times, low, high = self._utc(rates["time"]), rates["low"], rates["high"]
            good = np.isfinite(times) & (low > 0) & (high < math.inf) & (rates["spread"] >= 0)
            for price in (rates["open"], rates["close"]):
                good &= (low <= price) & (price <= high)
            rates, times = rates[good], times[good]
            spread = rates["spread"] * point
            bars = pl.DataFrame(
                {
                    "t": pl.from_epoch(pl.Series(times.astype(np.int64)), "s").dt.replace_time_zone("UTC"),
                    **{f"b{p[0]}": rates[p] for p in _PRICES},
                    **{f"a{p[0]}": rates[p] + spread for p in _PRICES},
                    "sp": spread,
                    "n": rates["tick_volume"],
                }
            )
            parts.append(bars.cast(BAR_SCHEMA).filter(pl.col("t") >= start, pl.col("t") < stop))  # type: ignore[arg-type]
            start = stop
        return pl.concat(parts)

    def _rates(self, symbol: str, timeframe: int, since: int, until: int) -> Any:
        """Bars between two server times, both included, as the package's structured array.

        The terminal downloads missing history in the background and meanwhile answers with what it has,
        without a sign that more is coming. So a long question whose answer begins late is asked again
        until the answer has stopped growing.
        """
        known, unchanged = 0, 0
        for _ in range(_DOWNLOAD_TRIES):
            rates = self._bars(symbol, timeframe, since, until)
            begins = rates["time"][0] if len(rates) else until
            unchanged = 0 if len(rates) > known else unchanged + 1
            late = begins - since > LONGEST_PAUSE.total_seconds()
            if not late or unchanged == _DOWNLOAD_PATIENCE:
                return rates
            known = len(rates)
            self._clock.sleep(_DOWNLOAD_PAUSE)
        raise BrokerError(f"swiece {symbol}: terminal wciaz pobiera historie, sprobuj za kilka minut")

    def _bars(self, symbol: str, timeframe: int, since: int, until: int) -> Any:
        try:
            return self._ask(f"swiece {symbol}", "copy_rates_range", symbol, timeframe, since, until)
        except BrokerError as exc:
            if exc.code in (RES_S_OK, RES_E_NOT_FOUND):
                return _NO_BARS
            raise

    # -- contract terms ----------------------------------------------------------------------

    def symbols(self) -> list[str]:
        what = "lista instrumentow"
        return [_complete(info, what, text="name").name for info in self._ask(what, "symbols_get")]

    def spec(self, symbol: str) -> SymbolSpec:
        info = _complete(
            self._info(symbol),
            symbol,
            whole="digits trade_stops_level trade_freeze_level filling_mode trade_mode trade_exemode",
            text="currency_profit currency_base path description",
        )
        spec = SymbolSpec(
            name=symbol,
            digits=info.digits,
            point=_positive(info, "point", symbol),
            tick_size=_positive(info, "trade_tick_size", symbol),
            tick_value_loss=_positive(info, "trade_tick_value_loss", symbol),
            contract_size=_positive(info, "trade_contract_size", symbol),
            volume_min=_positive(info, "volume_min", symbol),
            volume_max=_positive(info, "volume_max", symbol),
            volume_step=_positive(info, "volume_step", symbol),
            stops_level_points=info.trade_stops_level,
            freeze_level_points=info.trade_freeze_level,
            filling_flags=info.filling_mode,
            trade_mode=info.trade_mode,
            execution_mode=info.trade_exemode,
            currency_profit=info.currency_profit,
            currency_base=info.currency_base,
            path=info.path,
            description=info.description,
        )
        measured = self._tick_value(spec, _positive(info, "ask", symbol))
        if abs(spec.tick_value_loss - measured) > _TICK_VALUE_TOLERANCE * measured:
            return replace(spec, tick_value_loss=measured)
        return spec

    def _tick_value(self, spec: SymbolSpec, price: float) -> float:
        """Loss of one lot per tick, by the terminal's calculator.

        Brokers set the published tick value by hand, and on gold it has been seen ten times too small,
        which would make positions ten times too large. The calculator rounds to cents, so it is asked
        about a move of one percent and not about a single tick.
        """
        ticks = max(1, round(price * 0.01 / spec.tick_size))
        return self.loss(spec.name, Side.LONG, 1.0, price, price - ticks * spec.tick_size) / ticks

    def loss(self, symbol: str, side: Side, volume: float, entry: float, stop: float) -> float:
        profit = self._calculate("order_calc_profit", symbol, side, volume, entry, stop)
        if not profit < 0:
            raise BrokerError(f"{symbol}: cena {stop} nie przynosi straty przy wejsciu po {entry}")
        return -profit

    def margin(self, symbol: str, side: Side, volume: float, price: float) -> float:
        return self._calculate("order_calc_margin", symbol, side, volume, price)

    def _calculate(self, function: str, symbol: str, side: Side, *numbers: float) -> float:
        self._info(symbol)
        what = f"kalkulator {symbol}"
        value: float = self._ask(what, function, _ORDER_TYPES[side], symbol, *numbers)
        if not math.isfinite(value):
            raise BrokerError(f"{what}: niepoprawny wynik {value}")
        return value

    def _info(self, symbol: str) -> Any:
        """What the terminal knows about a symbol, once it is among the selected ones and has a quote.

        The others have no prices, and nothing can be calculated or downloaded for them. The first quote
        takes a moment, also when it was another program that has just selected the symbol. Some symbols never
        get one, so each is waited for only once.
        """
        what = f"instrument {symbol}"
        info = self._ask(what, "symbol_info", symbol)
        if not getattr(info, "select", None):
            self._ask(what, "symbol_select", symbol, True)
            info = self._ask(what, "symbol_info", symbol)
        for _ in range(0 if symbol in self._silent else _FIRST_QUOTE_SECONDS):
            if _complete(info, symbol, real="bid").bid > 0:
                return info
            self._clock.sleep(1)
            info = self._ask(what, "symbol_info", symbol)
        self._silent.add(symbol)
        return info


def _validate(request: OrderRequest) -> None:
    """Refuse what can only be a mistake of the caller. The package would take some of it without a word."""
    closing, name = request.close_ticket is not None, request.intent_id
    wrong = {
        "numer (1-29 znakow ASCII)": not (
            0 < len(name) <= _LONGEST_COMMENT and name.isascii() and name.isprintable()
        ),
        "wielkosc": not 0 < request.volume < math.inf,
        "stop loss": not closing and not 0 < request.sl < math.inf,
        "take profit": not closing and not 0 <= request.tp < math.inf,
        "odchylenie ceny": request.max_deviation_points < 0,
        "cena": not closing and not 0 < request.price < math.inf,
        "termin": not closing and request.expires is None,
        "magic": request.magic < 0,
        "numer pozycji": request.close_ticket is not None and request.close_ticket <= 0,
    }
    if any(wrong.values()):
        fields = ", ".join(field for field, bad in wrong.items() if bad)
        raise BrokerError(f"niepoprawne zlecenie {name!a}: {fields}")


def _refused(code: int) -> BrokerError:
    """What the server of a hedging account would answer."""
    return BrokerError(_REFUSED[code], code)


def _not_sent(exc: Exception) -> OrderResult:
    text = str(exc) if isinstance(exc, BrokerError) else f"{type(exc).__name__}: {exc}"
    return OrderResult(Outcome.REJECTED, getattr(exc, "code", 0), text)


def _filling(info: Any) -> int:
    execution = info.trade_exemode
    instant = execution in (SYMBOL_TRADE_EXECUTION_REQUEST, SYMBOL_TRADE_EXECUTION_INSTANT)
    if instant or info.filling_mode & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    if info.filling_mode & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    if execution == SYMBOL_TRADE_EXECUTION_EXCHANGE:
        return ORDER_FILLING_RETURN
    raise BrokerError(f"{info.name}: broker nie podaje dozwolonego sposobu realizacji zlecen")


def _code(answer: Any) -> int:
    code = answer.retcode
    if type(code) is not int:  # False and 0.0 would pass for the zero with which a check says yes
        raise TypeError(f"retcode {code!r}")
    return code


def _with_comment(text: str, comment: str) -> str:
    """Our words, and the server's own in brackets."""
    return f"{text} ({comment})" if comment else text


def masked(login: int, server: str) -> str:
    """An account the way it may be shown and logged."""
    return f"***{login % 100:02d} ({server or 'brak nazwy serwera'})"


def _complete(answer: Any, what: str, *, whole: str = "", real: str = "", text: str = "") -> Any:
    """The same answer, when the named fields are there and hold whole numbers, any numbers and texts.

    The package has not been seen to leave a hole. If it ever does, it has to end as a `BrokerError`: any
    other exception looks like a mistake in the program, and then the trader closes everything.
    """
    for fields, kind in ((whole, int), (real, int | float), (text, str)):
        for field in fields.split():
            value = getattr(answer, field, None)
            if not isinstance(value, kind) or (isinstance(value, float) and not math.isfinite(value)):
                raise BrokerError(f"{what}: niepoprawne pole {field} ({value!r})")
    return answer


def _positive(source: Any, field: str, what: str) -> float:
    value = float(getattr(_complete(source, what, real=field), field))
    if value < _TINY:
        raise BrokerError(f"{what}: pole {field} musi byc dodatnie, jest {value:g}")
    return value
