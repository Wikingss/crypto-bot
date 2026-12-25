"""The trading process: every second one look at the account, the positions and the strategies.

It is the only process with an `Executor`, so nothing else in the desk can place an order. A look always
goes the same way: first the account and the books, then everything that has to be closed, and only then
something new. Trouble with the broker ends a look and not the program. A mistake in the program closes
the positions and ends it, because a desk that does not work must not hold anything.
"""

from __future__ import annotations

import os
import re
import sqlite3
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from desk import audit, board, gate, recordings, registry, scanner, switches
from desk.broker.base import Broker, BrokerError, NoClock, Offline, online
from desk.broker.choose import choose
from desk.broker.mt5 import RES_E_FAIL, RES_E_INTERNAL_FAIL, RES_E_NO_MEMORY, Mt5Broker
from desk.broker.paper import PaperBroker
from desk.broker.replay import ReplayClock, ReplayMarket
from desk.clock import NEW_YORK, Clock, flat_deadline, is_market_open, is_session, trading_day
from desk.config import Settings
from desk.context import Context
from desk.domain import Account, Check, ExitReason, Mode, OrderRequest, OrderResult, Quote, Terminal
from desk.execution import Executor, Exit, Holding, intent_id, note, riddle
from desk.history import Tape
from desk.lab import stops
from desk.lab.report import LabReport, load
from desk.markets import MARKETS, Group
from desk.performance import opening, sessions
from desk.pulse import Pulse
from desk.recordings import Recording
from desk.registry import Entry
from desk.releases import FLAT_BEFORE, QUIET_BEFORE, Window, missing, official, windows
from desk.riskbook import RiskBook
from desk.signals import Opinion, Signals
from desk.store.db import Database, iso, parse

#: Seconds between two looks.
PAUSE = 1.0
#: Views and the sign of life are written this often.
_POST = timedelta(seconds=5)
#: Seconds between attempts to reach the terminal; the last one repeats.
_RETRIES = (5, 10, 20, 40, 60)
#: The owner hears of a lost connection after this long, and sooner while something is open.
_ALARM, _ALARM_HOLDING = timedelta(minutes=15), timedelta(minutes=2)
#: Conditions of the gate that have a message of their own, so the owner knows already.
_TOLD = {"kill", "connection", "halt", "day"}
#: A market that nobody can be asked about is mentioned again after this long: its broker may have no more.
_HISTORY_AGAIN = timedelta(days=30)
#: A terminal that runs and answers nobody is started anew after this long, at most once an hour.
_MUTE, _MUTE_HOLDING, _MUTE_AGAIN = timedelta(minutes=10), timedelta(minutes=3), timedelta(hours=1)
#: Errors of the package that a new start of the terminal cures: from the first one down the program could
#: not be reached at all, and with the others it answers nothing.
_NO_TERMINAL, _NO_ANSWER = RES_E_INTERNAL_FAIL, {RES_E_FAIL, RES_E_NO_MEMORY}
#: The database may be out of reach this long before the positions are closed without it.
_OUTAGE = timedelta(minutes=2)
#: Whoever stops the desk waits fifteen seconds for it. A terminal that took all of them to answer once is
#: still asked a few times, and who is alive after that has the time for another try.
_FAREWELL, _PATIENCE, _LAST_LOOKS = timedelta(seconds=12), timedelta(seconds=15), 4
#: The terminal shows the end of a position this long after the broker has accepted the order, at most.
_ECHO = timedelta(seconds=1)
#: So many empty lists in a row mean that nothing is open: at its start a terminal has no positions yet.
_SURE = 5
#: And so many of these seconds a busy database may take at a time: before the positions are closed, and
#: for the last words when no time is left.
_HURRY, _AT_LEAST = 2.0, 0.8
#: Enough for the usual spread and the hours of a market, whatever its strategies need.
_LEAST_DAYS = 40
#: What did not work is tried again after this long, so that it does not hold up everything else.
_ABSENT_AGAIN, _DAY_AGAIN = timedelta(minutes=10), timedelta(minutes=1)
#: The same for a history, in seconds, because one missing answer must not make a market deaf for long.
_HISTORY_RETRIES = (5, 20, 60, 300, 600)
#: A quote older than this means that the market sleeps.
_ASLEEP = timedelta(seconds=60)
#: Sources of the added pauses that stand for a release.
_CALENDARS = ("forexfactory", "fed")
#: Trades that are not finished, whether or not anybody knows their fate.
_UNFINISHED = ("SENT", "UNKNOWN", "OPEN", "CLOSING")
#: Of these the ones that may have no position yet.
_UNANSWERED = ("SENT", "UNKNOWN")
_MODE_CHANGE = "zmiana trybu pracy"
#: What a replay begins with unless the settings say something else.
_REPLAY_BALANCE = 1000.0
#: Small corrections of the clock are no news.
_SET_BACK = timedelta(minutes=1)
#: How closing without the books has ended, and what it may have left open when nobody can tell.
_FLAT, _UNKNOWN = "nic nie jest otwarte", "nie wiadomo jakich"
#: What an order without an answer means while the broker shows no position, and while nobody can ask him.
_MAY = "zlecenie bez odpowiedzi moze jeszcze otworzyc pozycje"
_MIGHT = "zlecenie bez odpowiedzi moglo otworzyc pozycje"


@dataclass(frozen=True)
class _Books:
    """The account side of the desk. It lasts as long as the mode."""

    mode: Mode
    broker: Broker
    book: RiskBook
    executor: Executor


@dataclass(frozen=True)
class _Day:
    """The market side. It is chosen anew every trading day."""

    date: date
    begun: datetime
    symbols: dict[str, str]
    """The broker's name of every market that it offers."""
    unread: dict[str, Tape]
    """Histories that are still being loaded."""
    tapes: dict[str, Tape]
    """Those that can be used. One of them is also unread while its beginning is still missing."""
    signals: Signals
    paid: Mapping[str, Sequence[float]]
    """The spread of every market in the study, in basis points for each hour in New York."""
    heard: list[Opinion] = field(default_factory=list)
    """What the strategies have said and nobody has dealt with yet. They say it once for each bar."""
    wishes: list[Opinion] = field(default_factory=list)
    """Signals that wait for their decision."""
    again: dict[str, datetime] = field(default_factory=dict)
    """When a symbol or a history that could not be had is asked for again, by market."""
    failures: dict[str, int] = field(default_factory=dict)
    """How often in a row the history of a market has not come."""
    absent: dict[str, int] = field(default_factory=dict)
    """Markets of the strategies without a usable symbol so far, and the days of history they need."""
    pulses: dict[str, Pulse] = field(default_factory=dict)
    """Whether the prices of a market come, and come in time."""
    lacking: dict[str, datetime] = field(default_factory=dict)
    """Markets in which a strategy cannot be asked for want of history, and since when."""


class Trader:
    """`step` is one look; it is meant to be called every second."""

    def __init__(self, ctx: Context, market: Broker | ReplayMarket) -> None:
        self._ctx, self._db, self._clock, self._settings = ctx, ctx.db, ctx.clock, ctx.settings
        self._market = market
        self._quiet = tuple(windows(official()))
        self._lacking: tuple[int, tuple[str, ...]] = (-1, ())
        """What the calendar lacks, looked up once an hour."""
        self._commission: dict[str, float] = {}
        self._books: _Books | None = None
        self._introduced = False
        """The board says with which account this process works."""
        self._settled: datetime | None = None
        """When the books were last compared with the broker, if that has left nothing open to doubt."""
        self._day: _Day | None = None
        self._day_trouble, self._day_again = "", datetime.min.replace(tzinfo=UTC)
        self._reached = False
        """The terminal has answered since the last failure."""
        self._trouble, self._failures, self._again = "", 0, datetime.min.replace(tzinfo=UTC)
        self._used = False
        """The terminal has answered in this life of the process."""
        self._mute: datetime | None = None
        """Since when the terminal has not answered, if it runs at all."""
        self._asked: datetime | None = None
        """When this process has last asked for a new start of the terminal."""
        self._lost: datetime | None = None
        self._lost_told = False
        self._gate: tuple[bool | None, datetime] = None, datetime.min.replace(tzinfo=UTC)
        """May something be opened, and since when is it so? None: no, and the owner has heard why."""
        self._reasons: dict[str, datetime] = {}
        """What keeps the gate shut, and since when."""
        self._unheard = datetime.min.replace(tzinfo=UTC)
        """The owner has heard of none of these reasons since then."""
        self._timeless = False
        """The terminal answers, and only the time of its server is not known."""
        self._exit: Exit | None = None
        """Closes what has to go although that time is not known."""
        self._answers: list[tuple[datetime, OrderRequest, OrderResult | None]] = []
        """Its orders and what the broker has said to them, as long as that is not in the books."""
        self._outage: datetime | None = None
        self._until: datetime | None = None
        """When the farewell has to be over."""
        self._posted: datetime | None = None
        self._seen = datetime.min.replace(tzinfo=UTC)
        """The time of the last look."""

    def step(self) -> None:
        now = self._clock.now()
        if self._seen - now > _SET_BACK:
            self._forget_the_clock(now)
        self._seen = now
        try:
            self._write_answers()
            try:
                trouble = self._look(now)
            except BrokerError as exc:
                trouble = self._cut_off(str(exc))
                self._timeless = isinstance(exc, NoClock)
                self._mind_the_terminal(exc, now)
            if self._timeless:
                self._close_without_the_time()
            self._watch(trouble, now)
            if trouble:
                self._post_trouble(trouble)
        except sqlite3.Error:
            # nothing is lost: the next look compares the books with the broker
            self._outage = self._outage or now
            pressed = bool(switches.kill_files(self._ctx.state_dir))
            if pressed or self._clock.now() - self._outage >= _OUTAGE:
                raise
        else:
            self._outage = None

    def _forget_the_clock(self, now: datetime) -> None:
        """It was fast, perhaps by hours, and has been set right. Whatever was noted by it begins now."""
        self._again = self._day_again = now
        self._lost, self._outage, self._settled = self._lost and now, self._outage and now, None
        self._mute, self._asked = self._mute and now, self._asked and now
        self._gate, self._unheard = (self._gate[0], now), now
        self._reasons = dict.fromkeys(self._reasons, now)
        if self._day is not None:
            self._day.again.update(dict.fromkeys(self._day.again, now))
            self._day.lacking.update(dict.fromkeys(self._day.lacking, now))

    def _look(self, now: datetime) -> str:
        """Do everything that is due. Returns why nothing can be done, or an empty text."""
        self._mind_the_account(now)
        if not self._reached:
            if now < self._again:
                return self._trouble
            self._busy("laczenie z terminalem")
            self._reach()
        try:
            online(self._market)
        except Offline as exc:
            self._mute = self._settled = None
            return str(exc)
        books = self._account_side()
        # the risk book has to know the account before anything can halt it
        self._read(books)
        self._compare(books)
        leaving = books.mode is not self._mode()
        self._close_what_must_go(books, leaving=leaving)
        entries = registry.entries(self._db)
        if not leaving:
            day = self._market_side(books)
            if day is not None:
                self._look_for_absent(day)
                self._load_history(day)
                self._listen(books, day, entries)
                self._decide(books, day, entries)
        self._post(books, entries)
        self._failures, self._mute = 0, None
        return ""

    def _reach(self) -> None:
        if not self._reached:
            self._market.connect()
            self._reached = self._used = True
            self._timeless = False
            if (day := self._day) is not None:
                # the owner may have started the terminal anew to repair a history that is too short, but a
                # question that got no answer waits: perhaps it is what has ended the connection
                for market in day.unread.keys() - day.failures.keys():
                    day.again.pop(market, None)

    def _compare(self, books: _Books) -> None:
        """Lay the books beside what the broker has."""
        self._settled, now = None, self._clock.now()  # and it stays so if the broker does not answer
        books.executor.reconcile()
        self._correct_the_note({h.id: h.symbol for h in books.executor.holdings if h.position is not None})
        whole = all(
            h.position is None or h.position.volume >= h.volume - 1e-9 for h in books.executor.holdings
        )
        if whole and not books.executor.doubts:
            self._settled = now

    def _correct_the_note(self, shown: Mapping[str, str]) -> None:
        """The trader before may have called a position closed that a new terminal had not listed at once.

        `shown`: markets of the trades that are open at the broker. The supervisor believes the last note.
        """
        noted = board.closed(self._db) if shown else set()
        if back := noted & shown.keys():
            names = ", ".join(symbol for name, symbol in shown.items() if name in back)
            text = f"u brokera jest nadal pozycja, ktora byla uznana za zamknieta: {names}"
            self._say("books", text, severity="warning", **_note(noted - back))

    # -- the two sides ---------------------------------------------------------------------------

    def _mind_the_account(self, now: datetime) -> None:
        """Orders are allowed on the account that a person has checked and typed in, and on no other."""
        chosen = switches.mark(self._settings.broker.login, self._settings.broker.server)
        if not self._introduced:
            board.post(self._db, board.SettingsView(account=chosen), now)
            self._introduced = True
        if self._mode() is Mode.DEMO and not switches.confirmed(self._db, chosen):
            text = "inny rachunek niz ten, na ktorym wlaczono zlecenia: wracam do symulacji"
            self._say("risk", f"{text}. Najpierw desk try-order, potem desk mode demo", severity="critical")
            switches.set_mode(self._db, Mode.DRY_RUN, actor="trader", now=now, reason=text)

    def _mode(self) -> Mode:
        return Mode.DRY_RUN if isinstance(self._market, ReplayMarket) else switches.mode(self._db)

    def _account_side(self) -> _Books:
        """The books of the present mode, or those of the other one until nothing is open in them."""
        wanted, books = self._mode(), self._books
        # by the books: a terminal that has fallen silent has not shown the last order any more
        if books is None or (books.mode is not wanted and not self._unfinished(books.mode)):
            books = self._open_books(wanted)
        if self._exit is not None:  # its work goes on with the books
            if books.mode is Mode.DEMO:
                books.executor.learn(self._exit)
            self._exit = None
        return books

    def _open_books(self, wanted: Mode) -> _Books:
        other = Mode.DEMO if wanted is Mode.DRY_RUN else Mode.DRY_RUN
        mode = other if self._books is None and self._unfinished(other) else wanted
        broker = self._broker(mode)
        book = RiskBook(self._db, self._settings.risk, mode)
        magic = self._settings.broker.magic
        executor = Executor(
            self._db,
            broker,
            book,
            self._clock,
            mode=mode,
            magic=magic,
            busy=self._busy,
            stopped=self._called_off,
        )
        if mode is Mode.DRY_RUN and not isinstance(self._market, ReplayMarket):
            self._look_for_forgotten(self._market, magic)
        self._books, self._posted = _Books(mode, broker, book, executor), None
        return self._books

    def _called_off(self) -> str:
        """Why nothing may be opened any more, although the gate has agreed a moment ago."""
        changed = self._books is not None and self._books.mode is not self._mode()
        return switches.killed(self._db, self._ctx.state_dir) or (_MODE_CHANGE if changed else "")

    def _look_for_forgotten(self, market: Broker, magic: int) -> None:
        """The simulation does not look at the broker's account, and books from a copy know nothing of it."""
        if left := [f"{p.symbol} {p.volume:g}" for p in market.positions() if p.magic == magic]:
            text = f"na rachunku u brokera sa otwarte pozycje systemu: {', '.join(left)}"
            text += ". W trybie DRY_RUN nikt ich nie pilnuje, zamknij je w terminalu"
            self._say("risk", text, severity="critical")

    def _broker(self, mode: Mode) -> Broker:
        market, start, currency = self._market, self._settings.risk.capital or _REPLAY_BALANCE, "USD"
        if not isinstance(market, ReplayMarket):
            if mode is Mode.DEMO:
                return market
            account = market.account()
            start, currency = self._first_balance(account), account.currency
            start = min(start, self._settings.risk.capital or start)
        return PaperBroker(
            market,
            self._db,
            self._clock,
            start=start,
            currency=currency,
            commission_bp=self._commission,
        )

    def _first_balance(self, account: Account) -> float:
        """What the demo account had when the simulation began beside it. It goes its own way from there."""
        key, balance = f"paper:{switches.mark(account.login, account.server)}", account.balance
        if (known := self._db.control(key)) is not None:
            return float(known.value)
        if balance <= 0:
            raise BrokerError(f"rachunek ma saldo {balance:g}, wiec symulacja nie wie, z czym zaczac")
        reason = f"symulacja zaczyna z {balance:.2f} {account.currency}, tyle ma rachunek demo"
        self._db.set_control(key, str(balance), actor="trader", now=self._clock.now(), reason=reason)
        return balance

    def _unfinished(self, mode: Mode) -> list[str]:
        """Symbols in which something is open or in doubt, by the books alone."""
        return list(dict.fromkeys(row["symbol"] for row in self._doubtful(mode)))

    def _doubtful(self, mode: Mode) -> list[sqlite3.Row]:
        marks = ", ".join("?" * len(_UNFINISHED))
        sql = f"SELECT * FROM intents WHERE mode = ? AND state IN ({marks}) ORDER BY symbol"  # noqa: S608
        return self._db.query(sql, (mode.value, *_UNFINISHED))

    def _market_side(self, books: _Books) -> _Day | None:
        """Today's symbols, histories and strategies. Yesterday's stay while something is open in them."""
        now, day = self._clock.now(), self._day
        today = day is not None and day.date == trading_day(now)
        if today or now < self._day_again or (day is not None and books.executor.holdings):
            return day
        try:
            self._day, self._day_trouble = self._new_day(books, now), ""
        except BrokerError as exc:
            self._market.terminal()  # raises when this is not about the symbols
            self._day_trouble, self._day_again = str(exc), now + _DAY_AGAIN
        return self._day

    def _new_day(self, books: _Books, now: datetime) -> _Day:
        self._busy("wybor instrumentow")
        study = learn(self._db, self._settings.home, now)
        audit.enforce(self._db, books.mode, now)
        choices = choose(self._market, self._settings.symbols)
        symbols = {market: choice.symbol for market, choice in choices.items()}
        self._commission.update({s: MARKETS[m].commission_bp for m, s in symbols.items()})
        entries, days = registry.entries(self._db), dict[str, int]()
        for unit in (u for e in entries for u in e.trial.units):
            days[unit.symbol] = max(days.get(unit.symbol, _LEAST_DAYS), unit.strategy.history_days)
        tapes: dict[str, Tape] = {}
        unread = {
            m: Tape(self._market, symbols[m], m, days=wanted) for m, wanted in days.items() if m in symbols
        }
        absent = {m: wanted for m, wanted in days.items() if m not in symbols}
        limits = self._settings.risk
        stakes = f", RYZYKOWNY ({limits.per_trade:.0%} na transakcje, {limits.daily_loss:.0%} dziennie)"
        text = f"tryb {books.mode.value}{stakes if limits.risky else ''}"
        text += f", strategie: {', '.join(e.id for e in entries) or 'zadna'}"
        text += f"; rynki: {', '.join(f'{m} jako {symbols[m]}' for m in unread) or 'zaden'}"
        if absent:
            text += f"; na razie bez instrumentu: {', '.join(absent)}"
        self._say("system", text, ref="day")
        again = dict.fromkeys(absent, now + _DAY_AGAIN)
        signals = Signals(tapes, self._quiet)
        known = stops.load(self._settings.home / "research" / "stops.json", study) if study else None
        paid = known.spreads if known else {}
        return _Day(trading_day(now), now, symbols, unread, tapes, signals, paid, again=again, absent=absent)

    def _look_for_absent(self, day: _Day) -> None:
        """One answer that did not come must not cost a market its day."""
        now = self._clock.now()
        if all(now < day.again[market] for market in day.absent):
            return
        self._busy("wybor instrumentow")
        try:
            found = choose(self._market, self._settings.symbols, day.absent)
        except BrokerError:
            self._market.terminal()  # raises when this is not about the symbols
            found = {}
        for market, choice in found.items():
            day.symbols[market], self._commission[choice.symbol] = (
                choice.symbol,
                MARKETS[market].commission_bp,
            )
            day.unread[market] = Tape(self._market, choice.symbol, market, days=day.absent.pop(market))
            self._say("system", f"rynek {market} ma juz instrument: {choice.symbol}")
        day.again.update(dict.fromkeys(day.absent, now + _ABSENT_AGAIN))
        names = ", ".join(day.absent)
        ref = f"phone:absent:{names}:{now:%Y-%m}"
        if names and not self._db.events(kind="system", ref=ref, limit=1):
            text = (
                f"nie ma u brokera czynnego instrumentu dla rynku {names}, wiec strategie na nim nie"
                " handluja. Jezeli broker nazywa go po swojemu, wpisz te nazwe w desk.toml, [symbols]"
            )
            self._say("system", text, ref=ref, severity="warning")

    def _load_history(self, day: _Day) -> None:
        """One piece in every look, because the terminal may need a minute for it. A replay has it at once."""
        now, replayed = self._clock.now(), isinstance(self._market, ReplayMarket)
        for market in [m for m in day.unread if now >= day.again.get(m, now)]:
            self._busy(f"historia {market}")
            tape = day.unread[market]
            try:
                whole = tape.load(now)
                while replayed and not whole:
                    whole = tape.load(now)
                if whole:
                    if market not in day.tapes:
                        day.tapes[market] = tape
                        day.signals.troubles.pop(market, None)
                    if tape.complete(now):
                        del day.unread[market]
                    # the broker may have no more, so the pause becomes as long as the waiting so far
                    day.again[market] = now + max(_DAY_AGAIN, now - day.begun)
                day.failures.pop(market, None)
            except BrokerError as exc:
                failures = day.failures.get(market, 0)
                day.signals.troubles[market], day.failures[market] = str(exc), failures + 1
                day.again[market] = self._clock.now() + _pause(_HISTORY_RETRIES, failures)
            if not replayed:
                return

    # -- closing ---------------------------------------------------------------------------------

    def _close_what_must_go(self, books: _Books, *, leaving: bool) -> None:
        now, executor = self._clock.now(), books.executor
        why = (_MODE_CHANGE if leaving else "") or self._stopped(books.book)
        held = [h for h in executor.holdings if h.state == "OPEN" and h.position is not None]
        if held and why:
            names = ", ".join(h.symbol for h in held)
            self._say("risk", f"zamykam wszystkie pozycje ({names}): {why}", severity="warning")
        closed = False
        for holding in held:
            if reason := ExitReason.KILL if why else self._due(holding, now):
                executor.close(holding, reason)
                closed = True
        if closed:
            self._compare(books)

    def _stopped(self, book: RiskBook) -> str:
        """Why nothing may stay open, or an empty text."""
        risk = book.state(())
        return switches.killed(self._db, self._ctx.state_dir) or risk.halted or risk.over

    def _close_without_the_time(self) -> None:
        """What must go goes also while the time of the server is not known, because closing needs none.

        One reason is enough for all positions. The books learn it as soon as the deals can be read again.
        """
        now, rows = self._clock.now(), self._doubtful(Mode.DEMO)
        if not rows or isinstance(self._market, ReplayMarket):
            return
        why = _MODE_CHANGE if self._mode() is not Mode.DEMO else ""
        why = why or self._stopped(RiskBook(self._db, self._settings.risk, Mode.DEMO))
        gone = self._exit is not None and self._exit.empty >= _SURE
        if not why and (self._exit is None or gone):
            why = self._overdue(self._market, rows, now)
            if not why:
                return
        names = ", ".join(dict.fromkeys(r["symbol"] for r in rows))
        if self._exit is None:
            text = f"zamykam wszystkie pozycje ({names}) mimo nieznanego czasu serwera brokera: {why}"
            self._say("risk", text, severity="warning")
            self._exit = self._way_out(self._market, rows)
        try:
            found = self._exit.step()
            self._correct_the_note({r["id"]: r["symbol"] for r in rows if r["position_ticket"] in found})
            left = list(found.values())
        except BrokerError as exc:
            held = _names(rows, unanswered=False)
            if gone or not held:
                return  # nobody has learned anything new
            left = [f"{held}: {exc}"]
        self._exit.mind(left, lambda text: self._say("risk", text, severity="critical"))

    def _overdue(self, market: Broker, rows: Sequence[sqlite3.Row], now: datetime) -> str:
        """Why a position has to go that the books and the broker have. Empty while the broker is silent.

        One that has gone already only waits for its result, and the books cannot learn it now.
        """
        begun = [r for r in rows if r["state"] == "CLOSING"]
        late = [r for r in rows if now >= self._leaves(r["market"], parse(r["hold_until"]), now)]
        if not begun and not late:
            return ""
        there: set[int | None] = {None}  # an order without an answer has no ticket yet
        with suppress(BrokerError):
            there |= {p.identifier for p in market.positions(to_close=True)}
        if any(r["position_ticket"] in there for r in begun):
            return "zamykanie bylo juz zaczete"
        return "minal czas pozycji" if any(r["position_ticket"] in there for r in late) else ""

    def _way_out(self, market: Broker, rows: Sequence[sqlite3.Row]) -> Exit:
        """It repeats no order that may still be on its way, as far as this process or the books know."""
        executor = self._books.executor if self._books else None
        begun = {
            r["position_ticket"]: parse(r["updated"])
            for r in rows
            if r["state"] == "CLOSING" and (executor is None or executor.unsure(r["id"]))
        }
        if executor:
            begun |= executor.under_way()
        return Exit(market, self._settings.broker.magic, self._clock, self._hear, begun)

    def _gone(self, rows: Iterable[sqlite3.Row]) -> set[str]:
        """Trades of the books whose positions are closed already, by this process or by the one before.

        The books learn it with the result, as soon as the deals can be read again.
        """
        held = {r["id"] for r in rows if r["state"] not in _UNANSWERED}
        if not held or (self._exit is not None and self._exit.empty >= _SURE):
            return held
        return held & board.closed(self._db)

    def _hear(self, request: OrderRequest, answer: OrderResult | None) -> None:
        """Into the books at once, because the answer can take longer than this process lives.

        A database that has not taken the last note is not waited for again: nothing may hold up the orders.
        """
        self._answers.append((self._clock.now(), request, answer))
        if len(self._answers) == 1:
            with suppress(sqlite3.Error):
                self._write_answers()

    def _write_answers(self) -> None:
        """What was sent to close positions without the books, and what the broker has said to it.

        Whoever comes next reads there when the last order has left, as after one of the books themselves.
        """
        while self._answers:
            now, request, answer = self._answers[0]
            with self._db.write() as con:
                con.execute(
                    "UPDATE intents SET state = 'CLOSING', updated = MAX(updated, ?) WHERE mode = ?"
                    " AND 'p' || position_ticket = ? AND state IN ('OPEN', 'CLOSING')",
                    (iso(now), Mode.DEMO.value, request.intent_id),
                )
            if answer is not None:
                if why := riddle(request, answer):
                    RiskBook(self._db, self._settings.risk, Mode.DEMO).halt(why, now=now)
                note(self._db, "close", request, answer, now)
            del self._answers[0]  # not before: the database may be busy

    def _leaves(self, market: str, planned: datetime, now: datetime) -> datetime:
        """By the strategy's plan, or earlier because a release comes that was not known then."""
        return min((planned, *(w.flat for w in self._added(market, now))))

    def _due(self, holding: Holding, now: datetime) -> ExitReason | None:
        """Is it time to leave, by the strategy's plan, before a release or because the day ends?"""
        closes = self._closes(holding.market, trading_day(holding.opened))
        leaves = self._leaves(holding.market, holding.hold_until, now)
        if now < min(closes, leaves):
            return None
        return ExitReason.END_OF_DAY if closes <= leaves else ExitReason.TIME

    def _closes(self, market: str, day: date) -> datetime:
        side = self._day
        tape = side and (side.tapes.get(market) or side.unread.get(market))
        return tape.closes(day) if tape else flat_deadline(day)

    # -- opening ---------------------------------------------------------------------------------

    def _listen(self, books: _Books, day: _Day, entries: Sequence[Entry]) -> None:
        """Ask the strategies about new bars. What they want closed is closed now, the rest waits."""
        quotes = {market: self._quote(tape.symbol) for market, tape in day.tapes.items()}
        for market, tape in day.tapes.items():
            day.pulses.setdefault(market, Pulse()).look(quotes[market], self._clock.now(), tape.awake)
        executor, closed = books.executor, False
        day.heard.extend(day.signals.listen(entries, quotes, self._clock.now()))
        while day.heard:
            opinion = day.heard[0]
            entry = opinion.entry
            if opinion.error and entry.status != "SUSPENDED":
                reason = f"blad programu, {opinion.market}: {opinion.error}"
                with suppress(registry.RegistryError):  # already suspended because of another market
                    registry.suspend(self._db, entry.id, actor="trader", now=self._clock.now(), reason=reason)
            for holding in executor.holdings:
                own = (holding.strategy_id, holding.market) == (entry.id, opinion.market)
                if own and holding.state == "OPEN" and opinion.leaves(holding.side, holding.opened):
                    executor.close(holding, ExitReason.SIGNAL)
                    closed = True
            if opinion.signal is not None:
                day.wishes.append(opinion)
            del day.heard[0]  # not before: if anything above fails, all of it is done again in a second
        if closed:
            self._compare(books)

    def _decide(self, books: _Books, day: _Day, entries: Sequence[Entry]) -> None:
        """Put the wishes before the gate one by one, so that each sees what the one before has opened."""
        if not day.wishes:
            return
        known, scores = {e.id: e for e in entries}, {r.market: r.score for r in scanner.latest(self._db)}

        def rank(wish: Opinion) -> tuple[bool, bool, float, str]:
            gold = MARKETS[wish.market].group is Group.GOLD
            return wish.entry.status != "APPROVED", not gold, -scores.get(wish.market, 0.0), wish.entry.id

        for wish in sorted(day.wishes, key=rank):
            gone = replace(wish.entry, status="RETIRED", reason="nie ma jej juz w badaniu")
            if self._answer(books, day, wish, known.get(wish.entry.id, gone)):
                day.wishes.remove(wish)

    def _answer(self, books: _Books, day: _Day, wish: Opinion, entry: Entry) -> bool:
        """Decide about one wish. False while it is worth asking again in a second."""
        signal, executor, now = wish.signal, books.executor, self._clock.now()
        if signal is None:
            return True
        if now < signal.bar_close:
            return False  # the clock has been corrected a little
        young = now - signal.bar_close <= gate.SIGNAL_AGE
        # a replay looks once a minute, and with the next look this signal would be too old
        unheard = () if isinstance(self._market, ReplayMarket) else day.signals.unheard
        if any((h.strategy_id, h.market) == (entry.id, wish.market) for h in executor.holdings):
            return not young  # as in the lab, it counts if the trade before ends within the minute
        if young and any(
            h.state == "CLOSING" or (h.strategy_id, h.market) in unheard for h in executor.holdings
        ):
            return False  # as in the lab, whatever ends with the same bar makes room first
        name = intent_id(books.mode, signal)
        for decision in self._db.events(kind="gate", ref=name, limit=1):
            sent = self._db.one("SELECT 1 FROM intents WHERE id = ? AND state <> 'PENDING'", (name,))
            if sent or not decision.payload["ok"]:
                return True  # decided before the program was started again
            # allowed, but the database was busy before the order could leave
        desk = self._read(books)
        try:
            spec, quote = self._market.spec(signal.symbol), self._market.quote(signal.symbol)
        except BrokerError as exc:
            if young:
                return False
            verdict = gate.Verdict((Check("quote", False, str(exc)),), 0.0, 0.0, 0.0, 0.0, 0.0)
        else:
            tape = day.tapes[wish.market]
            place = gate.Place(
                market=wish.market,
                spec=spec,
                quote=quote,
                usual_spread=tape.usual_spread(now),
                closes=tape.closes(trading_day(now)),
                windows=self._windows(wish.market, now),
            )
            verdict = gate.examine(desk, place, signal, entry, self._settings.risk, books.broker)
            signal = replace(signal, context=signal.context | _spreads(quote, day.paid.get(wish.market), now))
        if young and verdict.worth_waiting:
            return False
        payload = {
            "intent": name,
            "strategy": entry.id,
            "market": wish.market,
            "symbol": signal.symbol,
            "side": int(signal.side),
            "signal_time": iso(signal.bar_close),
            "ok": verdict.ok,
            "mode": books.mode.value,
            "volume": verdict.volume,
            "risk": verdict.risk,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in verdict.checks],
        }
        # before the decision is noted, because nobody comes back to it afterwards
        deep = [c.detail for c in verdict.checks if c.name == "drawdown" and not c.ok]
        if deep and not desk.risk.exposures:  # as in the lab: nothing is open that could win it back
            books.book.halt(f"{deep[0]}, nastepna transakcja juz sie nie miesci", now=now, fallen=True)
        self._db.log("bramka", "gate", payload, now=self._clock.now(), ref=name)
        if verdict.ok:
            # into the books, because after a restart nobody may know when this market ends its day
            end = min(signal.hold_until, self._closes(wish.market, trading_day(now)))
            executor.open(replace(signal, hold_until=end), wish.market, verdict)
        return True

    def _windows(self, market: str, now: datetime) -> tuple[Window, ...]:
        """The releases, and the pauses that somebody has added."""
        return (*self._quiet, *self._added(market, now))

    def _added(self, market: str, now: datetime) -> list[Window]:
        """A pause can only prevent a trade, unless a calendar has a release at another time than the list."""
        found = []
        for row in self._db.query("SELECT * FROM blackouts WHERE stop > ?", (iso(now),)):
            if not row["symbols"] or market in row["symbols"].split(","):
                start, stop = parse(row["start"]), parse(row["stop"])
                flat = start + QUIET_BEFORE - FLAT_BEFORE if row["source"] in _CALENDARS else stop
                found.append(Window(start, flat, stop, row["reason"]))
        return found

    # -- looking ---------------------------------------------------------------------------------

    def _read(self, books: _Books) -> gate.Desk:
        """The account as it is now, for the risk manager and for the gate."""
        terminal, account, now = self._market.terminal(), books.broker.account(), self._clock.now()
        exposures, name = books.executor.exposures(), f"{account.login}@{account.server}"
        try:
            books.book.update(
                account.balance,
                account.equity,
                now,
                account=name,
                exposures=exposures,
                settled=self._settled,
            )
        except ValueError as exc:
            raise BrokerError(str(exc)) from exc
        settings = self._settings.broker
        return gate.Desk(
            now=now,
            mode=books.mode,
            killed=switches.killed(self._db, self._ctx.state_dir),
            pinned=(settings.login, settings.server),
            account=account.without(books.book.beyond),
            terminal=terminal,
            doubts=books.executor.doubts,
            calendar=self._calendar(now),
            experiments=switches.experiments(self._db),
            risk=books.book.state(exposures),
        )

    def _calendar(self, now: datetime) -> tuple[str, ...]:
        hour = int(now.timestamp() // 3600)
        if self._lacking[0] != hour:
            self._lacking = hour, tuple(missing(official(), now))
        return self._lacking[1]

    def _quote(self, symbol: str) -> Quote | None:
        with suppress(BrokerError):
            return self._market.quote(symbol)
        return None

    # -- trouble ---------------------------------------------------------------------------------

    def _cut_off(self, text: str) -> str:
        """The terminal did not answer: connect again, after ever longer pauses."""
        pause = _pause(_RETRIES, self._failures)
        self._reached, self._settled, self._failures = False, None, self._failures + 1
        self._trouble, self._again = text, self._clock.now() + pause
        return text

    def _mind_the_terminal(self, exc: BrokerError, now: datetime) -> None:
        """Have a program that runs and answers nobody started anew. The supervisor can do that.

        One that has never answered yet is left alone: its owner may be logging in there right now.
        """
        self._mute = (self._mute or now) if exc.code <= _NO_TERMINAL or exc.code in _NO_ANSWER else None
        lasts = now - (self._mute or now)
        if lasts < (_MUTE_HOLDING if self._unfinished(Mode.DEMO) else _MUTE):
            return
        # the trader before may have asked for the same
        asked = [self._asked] if self._asked else [e.ts for e in self._db.events(ref=board.MUTE, limit=1)]
        if any(timedelta() <= now - t < _MUTE_AGAIN for t in asked):
            return
        if self._used or self._db.one("SELECT 1 FROM instruments LIMIT 1"):
            minutes = f"{lasts.total_seconds() / 60:.0f} min"
            text = f"terminal nie odpowiada od {minutes}, trzeba go uruchomic od nowa: {exc}"
            self._say("error", text, ref=board.MUTE, severity="warning")
            self._asked = now  # not before it has been said: the database may have been busy

    def _watch(self, trouble: str, now: datetime) -> None:
        """Wake the owner when nobody has been able to look after the desk for too long."""
        rows = self._doubtful(Mode.DEMO) if trouble else []
        gone = self._gone(rows)
        rows = [r for r in rows if r["id"] not in gone]
        # on Christmas many brokers switch their servers off, and that matters only to a position left over
        if trouble and (is_market_open(now) if rows else _trading(now)):
            self._lost = self._lost or now
            lasts = now - self._lost
            if not self._lost_told and lasts >= (_ALARM_HOLDING if rows else _ALARM):
                text = f"od {lasts.total_seconds() / 60:.0f} min nie ma polaczenia z brokerem: {trouble}"
                if held := _names(rows, unanswered=False):
                    text += (
                        f". Otwarte pozycje: {held}. Ich stop lossy sa u brokera, zamknac je"
                        " mozna w terminalu albo w aplikacji MetaTrader 5 na telefonie"
                    )
                if asked := _names(rows, unanswered=True):
                    text += (
                        f". {_MIGHT.capitalize()}: {asked}. Sprawdz to w terminalu"
                        " albo w aplikacji MetaTrader 5 na telefonie"
                    )
                self._say("error", text, ref="link", severity="critical")
                self._lost_told = True
            return
        self._lost = None
        if self._lost_told and not trouble:
            self._say("error", "polaczenie z brokerem wrocilo", ref="phone:link")
            self._lost_told = False

    def leave(self) -> None:
        """Close everything, because nobody will be watching from now on.

        Without the database this raises, and `abandon` closes the positions without it.
        """
        self._until = end = self._clock.now() + _FAREWELL
        self._db.patience = _HURRY
        if not self._doubtful(Mode.DEMO):  # a simulated trade can wait for the books
            self._take_the_rest(self._until)
        looks, over, trouble = 0, False, ""
        while not over and (self._unfinished(Mode.DEMO) or self._unfinished(Mode.DRY_RUN)):
            if looks == 1:
                self._until = max(self._until, _once_more(end, self._clock.now()))
            looks, begun = looks + 1, self._clock.now()
            try:
                self._reach()
                online(self._market)
                self._write_answers()  # before the books decide what has to be sent
                books = self._account_side()
                executor, closings = books.executor, books.executor.closings
                executor.hurry()
                self._compare(books)
                for holding in executor.holdings:
                    executor.close(holding, ExitReason.KILL)
                if executor.closings > closings:
                    self._until = max(self._until, self._clock.now() + _ECHO)
                trouble = ""
            except NoClock:
                if not self._unfinished(Mode.DEMO):
                    break
                text, closed = self._flatten(self._until)
                severity = "info" if text == _FLAT else "critical"
                self._last_words("system", f"trader zatrzymany, {text}", severity=severity, **closed)
                return
            except Offline as exc:
                trouble = f" ({exc})"
            except BrokerError as exc:  # asked again at once, and after the second time connected anew
                self._reached, trouble = self._reached and not trouble, f" ({exc})"
            over = begun >= self._until
            self._clock.sleep(PAUSE / 2)
        # there was time enough for everything that could be closed, so nobody has to try it without the books
        with suppress(sqlite3.Error):
            self._take_the_rest(self._until)
            self._write_answers()
        with suppress(sqlite3.Error):
            self._take_the_rest(self._until)  # it may have become less
            rows = self._doubtful(Mode.DEMO)
            gone = self._gone(rows)
            rows = [r for r in rows if r["id"] not in gone]
            held, asked = _names(rows, unanswered=False), _names(rows, unanswered=True)
            if held:
                text = f"a pozycje zostaly otwarte: {held}" + (f"; {_MAY}: {asked}" if asked else "")
            elif asked:
                text = f"{_MIGHT}: {asked}" if trouble else f"{_FLAT}, ale {_MAY}: {asked}"
            else:  # a simulated trade goes on with the next start
                simulated = self._unfinished(Mode.DRY_RUN)
                text = f"w symulacji zostaje otwarte: {', '.join(simulated)}" if simulated else _FLAT
            kind, severity = ("error", "critical") if rows else ("system", "info")
            text = f"trader zatrzymany, {text}{trouble if rows else ''}"
            self._last_words(kind, text, severity=severity, **_note(gone))

    def abandon(self, exc: Exception) -> None:
        """The program cannot go on. Nothing stays open, and what happened is written down if possible."""
        # when this comes from `leave` or a second time, the farewell has already begun
        self._until = self._until or self._clock.now() + _FAREWELL
        text, closed = self._flatten(self._until)
        # a message to the phone has an end, and the positions matter more than a long error
        text = f"trader zatrzymany przez blad {type(exc).__name__}: {str(exc)[:300]}; {text}"
        trace = "".join(traceback.format_exception(exc))[-6000:]
        self._last_words("error", text, severity="critical", traceback=trace, **closed)

    def _last_words(self, kind: str, text: str, *, severity: str, ref: str = "", **more: object) -> None:
        """The database was waited for as long as there was time. It may be free only now."""
        with suppress(sqlite3.Error):
            self._say(kind, text, severity=severity, ref=ref, **more)
            self._write_answers()

    def _flatten(self, until: datetime) -> tuple[str, dict[str, Any]]:
        """Close what the broker holds for the desk, without the books, which learn it at the next start.

        Says how that has ended. The second part tells the supervisor which trades it has to believe closed.
        """
        rows: list[sqlite3.Row] | None = None
        self._db.patience = _HURRY
        with suppress(sqlite3.Error):
            rows = self._doubtful(Mode.DEMO)  # an order is written down before it leaves
        left, trouble = dict[int, str](), ""
        if rows != [] and not isinstance(self._market, ReplayMarket):
            self._exit = self._exit or self._way_out(self._market, rows or ())
            # whoever cannot read the books does not know whether an order has had no answer
            wait = rows is None or bool(_names(rows, unanswered=True))
            left, trouble = _close_all(self._exit, self._market, self._clock, until, wait=wait)
            with suppress(sqlite3.Error):
                self._take_the_rest(until)
                self._write_answers()
            with suppress(sqlite3.Error):
                self._take_the_rest(until)  # it may have become less
                if rows is None:
                    rows = self._doubtful(Mode.DEMO)
        last = "; ".join(left.values())
        if rows is None:
            return _ended(last, trouble), {}
        gone = {r["id"] for r in rows if r["state"] not in _UNANSWERED and r["position_ticket"] not in left}
        if trouble:  # nobody can ask the broker now
            gone = set()
            with suppress(sqlite3.Error):
                gone = self._gone(rows)
        rest = [r for r in rows if r["id"] not in gone]
        if left and not rest:  # it is in no book, and the supervisor would say after that: all is closed
            gone, rest = set(), rows
        held, asked = _names(rest, unanswered=False), _names(rest, unanswered=True)
        # the phone rings again for the same words when these markets have been others meanwhile
        note = _note(gone) | {"open": sorted({r["symbol"] for r in rest})}
        return _ended(last, trouble, held, asked), note

    def _take_the_rest(self, until: datetime) -> None:
        """Nothing is left to close, so the rest of the farewell belongs to the books and the last words."""
        self._db.patience = max(_AT_LEAST, (until - self._clock.now()).total_seconds())

    # -- what others can see ---------------------------------------------------------------------

    def _say(self, kind: str, text: str, *, ref: str = "", severity: str = "info", **more: object) -> None:
        now, payload = self._clock.now(), {"message": text} | more
        self._db.log("trader", kind, payload, now=now, ref=ref, severity=severity)

    def _busy(self, text: str) -> None:
        self._beat("busy", text)
        self._posted = None

    def _beat(self, status: str, detail: str = "") -> None:
        now = self._clock.now()
        board.beat(self._db, "trader", now, status=status, detail=detail[:300], pid=os.getpid())

    def _due_to_post(self, now: datetime) -> bool:
        return self._posted is None or not timedelta(0) <= now - self._posted < _POST

    def _post_trouble(self, trouble: str) -> None:
        """The account and the positions are not posted, so everybody sees how old they are."""
        now = self._clock.now()
        if not self._due_to_post(now):
            return
        terminal = Terminal(connected=False, trade_allowed=False, build=0, ping_ms=0.0)
        mode = (self._books.mode if self._books else self._mode()).value
        gate_view = board.GateView(mode=mode, open=False, blocked_by=[trouble])
        board.post_all(self._db, (_terminal_view(terminal), gate_view), now)
        self._beat("degraded", trouble)
        self._posted = now

    def _post(self, books: _Books, entries: Sequence[Entry]) -> None:
        now, day = self._clock.now(), self._day
        if not self._due_to_post(now):
            return
        desk, exposures = self._read(books), books.executor.exposures()
        admitted = [e for e in entries if gate.admitted(desk, e).ok]
        lacking = day.signals.lacking(admitted, day.unread, now) if day else {}
        blocked = list(self._blocked(desk, entries, admitted, lacking))
        account = desk.account
        source = "mt5" if books.mode is Mode.DEMO else "paper"
        views = (
            board.AccountView(
                source="replay" if isinstance(self._market, ReplayMarket) else source,
                server=account.server,
                login=f"***{account.login % 100:02d}" if account.login else "",
                currency=account.currency,
                balance=account.balance,
                equity=account.equity,
                margin_free=account.margin_free,
                beyond=books.book.beyond,
                is_demo=account.is_demo,
                hedging=account.hedging,
            ),
            _terminal_view(desk.terminal),
            board.GateView(mode=books.mode.value, open=not blocked, blocked_by=[c.detail for c in blocked]),
            books.book.view(exposures),
            board.PositionsView(rows=list(self._positions(books.executor.holdings))),
            board.SymbolsView(rows=list(self._symbols(day, now)) if day else []),
        )
        board.post_all(self._db, views, now)
        troubles = dict[str, str]()
        if day:
            pulses = {m: p.trouble for m, p in day.pulses.items() if p.trouble}
            troubles = pulses | lacking | day.signals.troubles
            enough = bool(entries) and not day.signals.lacking(entries, day.unread, now)
            self._tell_about_prices(day, now)
            self._tell_about_history(day, lacking, blocked, now, enough=enough)
        self._tell_about_the_gate(blocked, now)
        details = [t if m in t else f"{m}: {t}" for m, t in troubles.items()]
        if day and day.absent:
            details.insert(0, f"bez instrumentu: {', '.join(day.absent)}")
        if self._day_trouble:
            details.insert(0, self._day_trouble)
        self._beat("degraded" if details else "ok", "; ".join(details))
        self._posted = now

    def _tell_about_prices(self, day: _Day, now: datetime) -> None:
        """Without fresh prices every signal is refused, and otherwise nobody would notice."""
        bad = [f"{m}: {p.trouble}" for m, p in day.pulses.items() if p.lasts(now) >= _ALARM]
        ref = f"phone:prices:{day.date}"
        if bad and not self._db.events(kind="error", ref=ref, limit=1):
            text = "; ".join(bad) + ". Dopoki to trwa, nic sie tam nie otworzy. Jezeli to nie swieto na tym"
            self._say("error", f"{text} rynku, sprawdz terminal i zegar", ref=ref, severity="warning")

    def _tell_about_history(
        self, day: _Day, lacking: Mapping[str, str], blocked: Sequence[Check], now: datetime, *, enough: bool
    ) -> None:
        """A strategy that is never asked looks like one that finds nothing.

        `lacking` is about those that may trade, and `enough` about all of them.
        """
        for market in day.lacking.keys() - lacking.keys():
            del day.lacking[market]
        ref, long = "phone:history", list[str]()
        for market in sorted(lacking):
            if now - day.lacking.setdefault(market, now) >= _ALARM:
                long.append(market)
        if any(c.name == "history" for c in blocked):
            return  # no strategy can be asked at all, and `_tell_about_the_gate` says so
        if long and not self._told(ref, now - _HISTORY_AGAIN).issuperset(long):
            text = "; ".join(f"{m}: {lacking[m]}" for m in long)
            text += ". Dopoki to trwa, strategie, ktorym brakuje cen, nie szukaja tam sygnalow. "
            if any(m in day.tapes for m in long):  # the terminal has given what it has
                text += "Ustaw w terminalu Tools > Options > Charts > Max. bars in chart na Unlimited"
                text += " i uruchom go ponownie. "
            self._say("error", f"{text}Sprawdz: desk doctor", ref=ref, severity="warning", trouble=long)
        elif enough and now - day.begun >= _ALARM and self._in_trouble(ref):
            told = self._told(ref, datetime.min.replace(tzinfo=UTC))
            if told.isdisjoint(day.absent):  # a market that is gone has not got its history
                self._say("error", "historii cen wystarcza juz wszystkim strategiom", ref=ref, trouble=[])

    def _tell_about_the_gate(self, blocked: Sequence[Check], now: datetime) -> None:
        """A shut gate is safe, but its owner may wait for weeks for a trade that cannot come.

        Every reason counts from its own beginning. One that has only just come is not worth a message,
        and one that has been told is not told again because another one has come or gone.
        """
        why = [(_kind(c), c.detail) for c in blocked if c.name not in _TOLD]
        may = None if not _trading(now) or (blocked and not why) else not why
        if may is not self._gate[0]:
            self._gate, self._reasons, self._unheard = (may, now), {}, now
        self._reasons = {kind: self._reasons.get(kind, now) for kind, _ in why}
        ref, lasts = "phone:gate", now - self._gate[1]
        told = self._told(ref, opening(trading_day(now))) if why else set[str]()
        if not told.isdisjoint(self._reasons):
            self._unheard = now
        if may is None or lasts < _ALARM:
            return
        if may:
            if self._in_trouble(ref):
                self._say("error", "znowu mozna otwierac pozycje", ref=ref, trouble=[])
            return
        long = {kind for kind, since in self._reasons.items() if now - since >= _ALARM}
        if not long and now - self._unheard >= _ALARM:  # ever other ones that together let nothing through
            long = set(self._reasons)
        if not told.issuperset(long):
            since = "nadal" if self._in_trouble(ref) else f"od {lasts.total_seconds() / 60:.0f} min"
            reasons = "; ".join(text for kind, text in why if kind in long)
            text = f"{since} nic nie moze sie otworzyc: {reasons}"
            self._say("error", text, ref=ref, severity="warning", trouble=sorted(long))
            self._unheard = now

    def _in_trouble(self, ref: str) -> bool:
        """Has the owner last heard that something is wrong, and not yet that it is over?"""
        return any(e.payload["trouble"] for e in self._db.events(ref=ref, limit=1))

    def _told(self, ref: str, begin: datetime) -> set[str]:
        """What the owner has heard of since `begin`, unless it has been over in between."""
        told = set[str]()
        for message in self._db.events(ref=ref, limit=50):
            if message.ts < begin or not message.payload["trouble"]:
                break
            told.update(message.payload["trouble"])
        return told

    def _blocked(
        self,
        desk: gate.Desk,
        entries: Sequence[Entry],
        admitted: Sequence[Entry],
        lacking: Mapping[str, str],
    ) -> Iterator[Check]:
        """Everything that keeps every order from being sent now, one reason at a time."""
        yield from (c for c in gate.standing(desk) if not c.ok and c.name != "books")
        yield from (Check("books", False, doubt) for doubt in desk.doubts)
        wanted = admitted or entries
        if not admitted:
            yield from dict.fromkeys(gate.admitted(desk, e) for e in entries)
        if not entries:
            text = "w badaniu (research/results.json) nie ma strategii dopuszczonej do handlu"
            yield Check("strategy", False, text)
        elif (day := self._day) is None:
            if self._day_trouble:
                yield Check("symbol", False, self._day_trouble)
        elif not day.signals.able(wanted, desk.now):
            yield from (Check("history", False, f"{m}: {why}") for m, why in lacking.items())
            markets = {unit.symbol for entry in wanted for unit in entry.trial.units}
            if absent := [m for m in day.absent if m in markets]:
                yield Check("symbol", False, f"bez instrumentu: {', '.join(absent)}")

    def _positions(self, holdings: Sequence[Holding]) -> Iterator[board.PositionView]:
        for h in holdings:
            if (p := h.position) is None:
                continue
            quote = self._quote(h.symbol)
            yield board.PositionView(
                intent_id=h.id,
                strategy_id=h.strategy_id,
                market=h.market,
                symbol=h.symbol,
                side=int(h.side),
                volume=p.volume,
                entry=p.price_open,
                sl=p.sl,
                tp=p.tp,
                price=quote.exit_price(h.side) if quote else None,
                profit=p.profit,
                r=p.profit / h.risk if h.risk else 0.0,
                risk=h.at_risk,
                opened=h.opened,
                hold_until=h.hold_until,
            )

    def _symbols(self, day: _Day, now: datetime) -> Iterator[board.SymbolView]:
        following = min((r.time for r in official() if r.time > now), default=None)
        for market, symbol in day.symbols.items():
            quote, tape = self._quote(symbol), day.tapes.get(market)
            yield board.SymbolView(
                market=market,
                symbol=symbol,
                bid=quote.bid if quote else 0.0,
                ask=quote.ask if quote else 0.0,
                quote_time=quote.time if quote else None,
                spread=quote.spread if quote else 0.0,
                usual_spread=tape.usual_spread(now) if tape else None,
                state=self._asleep(day, market, quote, now),
                next_release=following,
            )

    def _asleep(self, day: _Day, market: str, quote: Quote | None, now: datetime) -> str:
        """Why nothing can be opened in this market now, or an empty text."""
        if market not in day.tapes and market not in day.unread:
            return "zadna strategia nie handluje na tym rynku"
        if (pulse := day.pulses.get(market)) and pulse.trouble:
            return pulse.trouble
        if quote is None:
            return "broker nie podaje notowania"
        if quote.age(now) > _ASLEEP:
            return f"brak nowych notowan od {quote.age(now).total_seconds() / 60:.0f} min"
        if trouble := day.signals.troubles.get(market):
            return trouble
        if market not in day.tapes:
            return "wczytywanie historii"
        if lacking := day.signals.lacking(registry.entries(self._db), day.unread, now).get(market):
            return lacking
        pauses = [w.reason for w in self._windows(market, now) if w.start <= now < w.stop]
        if pauses:
            return f"przerwa: {', '.join(dict.fromkeys(pauses))}"
        return "" if now < day.tapes[market].closes(trading_day(now)) else "koniec handlu na dzisiaj"


def _names(rows: Sequence[sqlite3.Row], *, unanswered: bool) -> str:
    """Symbols in which the books know a position, or those with an order that nobody has answered."""
    found = (row["symbol"] for row in rows if (row["state"] in _UNANSWERED) is unanswered)
    return ", ".join(dict.fromkeys(found))


def _note(closed: set[str]) -> dict[str, Any]:
    """Tells the supervisor, which takes the last one, what is closed whatever the books say."""
    return {"ref": board.CLOSED, "trades": sorted(closed)}


def _kind(reason: Check) -> str:
    """The same as long as the reason lasts: its text can count the seconds. US500 is not US100, though."""
    return f"{reason.name}: {re.sub(r'\b\d+\b', '', reason.detail)}"


def _trading(now: datetime) -> bool:
    """Should prices come at this moment? Not at a weekend, in the daily break or on a holiday."""
    return is_market_open(now) and is_session(trading_day(now))


def _pause(seconds: Sequence[int], failures: int) -> timedelta:
    """The next of ever longer pauses; the last one repeats."""
    return timedelta(seconds=seconds[min(failures, len(seconds) - 1)])


def _terminal_view(terminal: Terminal) -> board.TerminalView:
    return board.TerminalView(
        connected=terminal.connected,
        trade_allowed=terminal.trade_allowed,
        build=terminal.build,
        ping_ms=terminal.ping_ms,
    )


def _spreads(quote: Quote, paid: Sequence[float] | None, now: datetime) -> dict[str, float]:
    """What the broker charges now and what the study has paid at this hour, for `performance.costs`."""
    studied = paid[now.astimezone(NEW_YORK).hour] / 1e4 * quote.mid if paid else 0.0
    return {"quote_spread": quote.spread, "study_spread": studied} if studied else {}


def learn(db: Database, home: Path, now: datetime) -> LabReport | None:
    """Take over the published study and return it. A file that cannot be read changes nothing."""

    def warn(text: str, ref: str) -> None:
        if not db.events(kind="strategy", ref=ref, limit=1):
            db.log("trader", "strategy", {"message": text}, now=now, ref=ref, severity="warning")

    try:
        report = load(home / "research" / "results.json")
        if report is not None:
            registry.sync(db, report, now=now)
    except (OSError, ValueError, registry.RegistryError) as exc:
        reason = str(exc) if isinstance(exc, registry.RegistryError) else type(exc).__name__
        text = f"nie moge przyjac wynikow badania z research/results.json ({reason}), zostaja poprzednie"
        warn(text, f"study:{now:%Y-%m-%d}")
        return None
    if report is not None and report.quarter is not None:
        months = report.quarter.year * 12 + report.quarter.month + 2
        if now.date() >= date(months // 12, months % 12 + 1, 1):
            text = f"badanie strategii bylo na kwartal od {report.quarter}, pora je powtorzyc"
            warn(text, f"study:{now:%Y-%m}")
    return report


# -- the process ---------------------------------------------------------------------------------------


def _terminal(settings: Settings, clock: Clock) -> Mt5Broker:
    return Mt5Broker(settings.broker, clock, gold=settings.symbols.get("XAUUSD", ""))


def _once_more(end: datetime, now: datetime) -> datetime:
    """Until when positions are closed, after the first look. One answer may have taken all the time."""
    return now + _FAREWELL if now - end > _PATIENCE - _FAREWELL else end


def _close_all(
    way_out: Exit, market: Broker, clock: Clock, until: datetime, *, wait: bool = False
) -> tuple[dict[int, str], str]:
    """Close every position of the desk without its books. Says what is left, or else why nobody knows it.

    A terminal that has only just reached its broker may not have the positions yet, so one empty list is
    not enough, and two are only when no time is left. `wait` until the end for an order whose fate nobody
    knows: it may open something meanwhile.
    """
    looks = empty = 0
    while True:
        left, trouble = dict[int, str](), ""
        way_out.hurry()
        try:
            left = way_out.step()
        except Offline as exc:
            trouble = str(exc)
        except BrokerError as exc:  # perhaps it was never connected, or is not any more
            trouble = str(exc)
            with suppress(BrokerError):
                market.connect()
        looks, empty = looks + 1, 0 if left or trouble else empty + 1
        if looks == 1:
            until = _once_more(until, clock.now())
        over = clock.now() >= until
        if (over and empty > 1) or (empty >= _SURE and not wait):
            return {}, ""
        if not empty and over and looks >= _LAST_LOOKS:
            return left, trouble
        clock.sleep(PAUSE)


def _ended(left: str, trouble: str, held: str = _UNKNOWN, asked: str = "") -> str:
    """How `_close_all` has ended, in words.

    `held` and `asked`: symbols in which the books know a position, or an order without an answer.
    """
    if trouble and not held:
        return f"{_MIGHT}: {asked} ({trouble})" if asked else _FLAT
    if trouble or left:
        text = f"NIE UDALO SIE zamknac pozycji: {left or f'{held} ({trouble})'}"
        return f"{text}; {_MIGHT if trouble else _MAY}: {asked}" if asked else text
    return f"{_FLAT}, ale {_MAY}: {asked}" if asked else _FLAT


def _to_the_end[T](farewell: Callable[[], T]) -> T:
    """Somebody may ask the program to stop, once, while it does so by itself. That changes nothing."""
    with suppress(KeyboardInterrupt):  # outside of it nothing holds a change of the database open any more
        return farewell()
    return farewell()


def rescue(settings: Settings, clock: Clock) -> str:
    """For a desk whose database cannot be opened: nothing stays open. Says how that has ended."""
    with closing(_terminal(settings, clock)) as market:
        way_out, until = Exit(market, settings.broker.magic, clock), clock.now() + _FAREWELL
        left, trouble = _to_the_end(lambda: _close_all(way_out, market, clock, until))
        return _ended("; ".join(left.values()), trouble)


def run(ctx: Context, market: Broker | None = None) -> None:
    """Trade until interrupted."""
    market = market or _terminal(ctx.settings, ctx.clock)
    with closing(market):
        desk = Trader(ctx, market)
        try:
            with suppress(KeyboardInterrupt):
                while True:
                    desk.step()
                    ctx.clock.sleep(PAUSE)
            desk.leave()  # not before the interrupted step has let go of the database
        except Exception as exc:
            _to_the_end(partial(desk.abandon, exc))
            raise


def prepare(ctx: Context, *, start: date, days: int) -> Recording:
    """Find prices of past sessions for the strategies of the study. The books must still be empty."""
    db = ctx.db
    if db.one("SELECT 1 FROM equity") or db.one("SELECT 1 FROM intents"):
        raise ValueError(f"w katalogu {ctx.state_dir} jest juz inne odtwarzanie, podaj inny --state")
    db.query("PRAGMA synchronous = OFF")  # what is lost in a power cut can be played again
    # a day that still runs would end with the last price that the collector has so far
    over = sessions(start, trading_day(ctx.clock.now()) - timedelta(days=1))[:days]
    if not over:
        raise ValueError(f"od {start} nie ma jeszcze zakonczonej sesji. Wpisz wczesniejszy dzien")
    if len(over) < days:  # a week with a holiday has less than five
        raise ValueError(f"zakonczonych sesji od {start} jest dopiero: {len(over)}. Wpisz --days {len(over)}")
    learn(db, ctx.settings.home, opening(over[0]))
    return recordings.find(ctx.store, registry.entries(db), over)


def replay(ctx: Context, recording: Recording, *, speed: float) -> None:
    """Play recorded prices to the whole desk."""
    first, last = recording.sessions[0], recording.sessions[-1]
    begin, end = opening(first), opening(last + timedelta(days=1))
    # whoever opens these books later has to see as well whose prices they come from
    ctx.db.log("trader", "system", {"message": recordings.describe(recording)}, now=begin)
    clock = ReplayClock(begin + timedelta(seconds=1), speed)
    market = ReplayMarket(ctx.store, clock, recording.markets, last, recording.feed)
    # every recording has the names of the lab, also when the owner had to write down one of the broker's
    settings = ctx.settings.model_copy(update={"symbols": {}})
    desk = Trader(replace(ctx, clock=clock, settings=settings), market)
    while (now := clock.now()) < end:
        desk.step()
        pause = 60 if is_market_open(now) else 900
        clock.sleep(pause - (now.timestamp() - 1) % pause)
    desk.leave()


__all__ = ["Trader", "learn", "load", "prepare", "replay", "run"]
