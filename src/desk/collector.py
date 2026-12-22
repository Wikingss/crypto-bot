"""Collects what the desk knows about its markets: minute bars, contract terms, the scan and the calendar.

Everything it has to remember lies in the bar store and in the database. A new process, or a new
connection to the terminal, looks at what is there and goes on. Nothing here can place an order.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import takewhile
from pathlib import Path
from typing import Any

import httpx
import polars as pl
from pydantic import ValidationError

from desk import board, calendar_feed, quality, scanner
from desk.alerts import passed
from desk.broker.base import BrokerError, Market
from desk.broker.choose import choose
from desk.broker.mt5 import Mt5Broker
from desk.clock import Clock, is_market_open, trading_day
from desk.context import Context
from desk.data.barstore import BROKER, BarStore
from desk.data.schema import BAR_SCHEMA
from desk.markets import MARKETS
from desk.performance import sessions
from desk.reports import WARSAW
from desk.store.db import Database, dumps, iso, log, parse

#: Seconds between two looks. Nearly all of them find that nothing is due yet.
PAUSE = 5.0

#: What the first start asks for. The older past follows in steps, one a minute, as far as the scanner
#: needs it.
FIRST, STEP = timedelta(days=30), timedelta(days=31)
#: The newest bars are asked for again every minute: a late quote still changes them.
REREAD = timedelta(hours=2)
#: How far back the bars after an interruption are looked for every minute. A longer one, and gaps that
#: the terminal fills late, are found by the thorough look.
SILENCE = timedelta(days=4)
#: Symbols are chosen this often, contract terms and the last 30 days are compared with the broker, and the
#: quotes of the last week are judged.
THOROUGH = timedelta(hours=6)
SCAN_EVERY = timedelta(hours=1)
CALENDAR_EVERY, CALENDAR_AGAIN = timedelta(hours=6), timedelta(hours=1)
#: The end of a failure is journalled no sooner than this after its beginning. One that comes and goes
#: every minute would fill the journal otherwise.
STEADY = timedelta(hours=1)
#: So many wrong prices of a session are named, the others only counted.
NAMED = 3
DAY = timedelta(days=1)

TERMINAL = "terminal"

#: What a damaged file leads to. A panic of polars is no `Exception`; missed, it would end this process at
#: every start.
_UNREADABLE = (pl.exceptions.PolarsError, pl.exceptions.PanicException)
#: How a question about one market can fail, a full disk and nonsense from the terminal included.
_FAILURES = (BrokerError, OSError, *_UNREADABLE, ValueError, ArithmeticError)

#: Terms that decide about the size and the risk of a position. A change of these wakes the owner.
_RISKY = {
    "contract_size": "wielkosc kontraktu",
    "volume_min": "najmniejsza pozycja",
    "volume_step": "krok wielkosci pozycji",
    "tick_size": "krok ceny",
    "tick_value_loss": "wartosc kroku ceny",
    "currency_profit": "waluta wyniku",
}
#: The value of a tick follows the exchange rate when a market is priced in another currency than the
#: account. The smaller change is ignored, only the larger one is an alarm. That one lies above the 5% at
#: which the adapter for MetaTrader changes between the published and the measured value.
_DRIFT, _SHOCK = 0.01, 0.10
#: The broker's words about an instrument are no terms.
_WORDS = ("path", "description")


@dataclass
class _Past:
    """How much of a market is stored."""

    since: datetime
    """Beginning of the next question for new bars."""
    oldest: datetime
    """What came before has not been asked for yet."""


class Collector:
    """`step` does what is due; it is meant to be called every few seconds."""

    def __init__(
        self,
        market: Market,
        store: BarStore,
        db: Database,
        clock: Clock,
        symbols: Mapping[str, str],
        http: httpx.Client,
        budget: Callable[[], float],
        *,
        choose: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        """`symbols` holds the broker's name for each name of the lab; without any the terminal is not
        connected yet.

        `choose` finds the symbols. It is asked again and again, because brokers rename them and add others.
        """
        self._market, self._store, self._db, self._clock = market, store, db, clock
        self._symbols, self._http, self._budget = symbols, http, budget
        self._choose = choose or (lambda: symbols)
        self._minute: datetime | None = None
        self._begun: datetime | None = None
        """When the symbols were chosen; the pasts and the terms have been looked at since then."""
        self._pasts: dict[str, _Past] = {}
        self._terms_read: set[str] = set()
        self._failures: dict[str, str] = {}
        self._refreshed: datetime | None = None
        self._warnings: list[str] = []

    def step(self) -> None:
        self._refresh_calendar()  # first: the history of a dozen markets can take many minutes
        now = self._clock.now()
        minute = now.replace(second=0, microsecond=0)
        if minute != self._minute:
            self._minute = minute
            before = self._begun
            self._failures = self._ask_broker(minute)
            self._journal_failures()
            if before and self._begun == minute and TERMINAL not in self._failures:
                with suppress(*_FAILURES):  # the next thorough look judges as well
                    self._judge(min(before, minute))  # the clock may have been set back in between
            # a scan stands for an hour: none without the broker, none on the odd spreads after a break
            settled = is_market_open(now) and is_market_open(now - scanner.RECENT)
            if settled and TERMINAL not in self._failures:
                self._scan()
        problems = [*self._failures.values(), *self._warnings]
        self._beat("degraded" if problems else "ok", "; ".join(problems))

    # -- the broker --------------------------------------------------------------------------

    def _ask_broker(self, end: datetime) -> dict[str, str]:
        """Bars and terms of every market. Returns what failed, by market."""
        failures: dict[str, str] = {}
        try:
            if not self._symbols:
                self._beat("busy", "laczenie z terminalem")
                self._market.connect()
            if self._begun is None or passed(self._begun, end, THOROUGH):
                self._begin(end)
            for market, symbol in self._symbols.items():
                for part in (self._read_bars, self._read_terms):
                    try:
                        part(market, symbol, end)
                    except _FAILURES as exc:
                        self._market.terminal()  # raises when this is not the fault of one symbol
                        text = str(exc)
                        failures[market] = text if market in text else f"{market}: {text}"
            linked = self._market.terminal().connected
        except BrokerError as exc:
            self._symbols, self._begun = {}, None
            return {TERMINAL: f"brak danych od brokera: {exc}"}
        # without the broker's server the terminal goes on showing the bars that it has
        return failures if linked else {TERMINAL: "terminal nie ma polaczenia z serwerem brokera"}

    def _begin(self, now: datetime) -> None:
        """Choose the symbols and look at everything anew, as a new process would.

        The connection stays: a terminal that shows a window may refuse a new one. So do markets that are
        missing from the new choice. They may be back in a minute, and if not, their failure has to be seen.
        """
        self._beat("busy", "wybor instrumentow")
        try:
            self._symbols = {**self._symbols, **self._choose()}
        except BrokerError:
            if not self._symbols:
                raise
        self._begun = now
        self._pasts.clear()
        self._terms_read.clear()

    def _journal_failures(self) -> None:
        """Note every failure once: when it begins, when its reason changes and when it is over."""
        now, failures = self._clock.now(), self._failures
        # without a terminal nothing is known about the single markets
        for place in (TERMINAL,) if TERMINAL in failures else (TERMINAL, *self._symbols):
            ref = f"data:{place}"
            events = self._db.events(kind="error", ref=ref, limit=50)
            told = list(takewhile(lambda e: e.severity == "warning", events))
            if text := failures.get(place):
                if _shape(text) not in {_shape(e.payload["message"]) for e in told}:
                    self._note(text, ref, "warning")
            elif told and passed(told[0].ts, now, STEADY):
                self._note(f"{'broker' if place == TERMINAL else place}: dane znowu naplywaja", ref, "info")

    def _judge(self, before: datetime) -> None:
        """Say once about every session of a week what is wrong with its quotes, and when that is over.

        They had all ended at the thorough look `before` this one. So what the terminal gets late has had
        time to arrive.
        """
        readable = [market for market in self._symbols if market not in self._failures]
        last = trading_day(before) - DAY
        for day in sessions(last - 6 * DAY, last):
            ref, session = f"quotes:{day}", f"notowania z sesji {day:%d.%m.%Y}"
            told = self._db.events(kind="error", ref=ref, limit=1)
            warning = told[0].payload["message"] if told and told[0].severity == "warning" else ""
            named = {market for market in MARKETS if market in warning}
            shares = quality.shares(self._store, day, readable)
            if text := _faults(shares, quality.spikes(self._store, day, readable)):
                if not told:
                    self._note(f"{session} {text}", ref, "warning")
            elif named and named <= shares.keys():  # one that cannot be judged now may still have its hole
                self._note(f"{session} sa juz w porzadku", ref, "info")

    def _note(self, text: str, ref: str, severity: str) -> None:
        now = self._clock.now()
        self._db.log("collector", "error", {"message": text}, now=now, ref=ref, severity=severity)

    def _beat(self, status: str, detail: str) -> None:
        now = self._clock.now()
        board.beat(self._db, "collector", now, status=status, detail=detail[:300], pid=os.getpid())

    # -- bars --------------------------------------------------------------------------------

    def _read_bars(self, market: str, symbol: str, end: datetime) -> None:
        try:
            self._update(market, symbol, end)
        except _UNREADABLE:
            self._pasts.pop(market, None)  # a file has become unreadable: look at them all again
            self._update(market, symbol, end)

    def _update(self, market: str, symbol: str, end: datetime) -> None:
        thorough = market not in self._pasts
        if thorough:
            self._pasts[market] = self._look_at_files(market, end)
        past = self._pasts[market]
        start = min(past.since, end - REREAD)
        while start < end:  # month by month: a kill must leave no hole before the newest stored bar
            stop = min(_month(_month(start) + timedelta(days=32)), end)
            if (bars := self._fetch(market, symbol, start, stop)).height:
                past.since = bars["t"][-1]
            start = stop
        past.since = max(past.since, end - SILENCE)
        horizon = end - scanner.HISTORY
        if past.oldest > horizon and not thorough:
            bars = self._fetch(market, symbol, max(past.oldest - STEP, horizon), past.oldest)
            past.oldest = bars["t"][0] if bars.height else horizon

    def _look_at_files(self, market: str, end: datetime) -> _Past:
        """Find out where to go on. Damaged files are put aside, not deleted."""
        folder, since = self._store.root / BROKER / market, end - FIRST
        known: list[datetime] = []
        for month in self._store.months(BROKER, market):
            file = folder / f"{month}.parquet"
            if (times := _times(file)) is None:
                file.replace(file.with_suffix(".damaged"))
                text = f"{market}: plik swiec z {month} jest uszkodzony, pobieram ten miesiac od nowa"
                self._note(text, f"file:{market}", "warning")
            else:
                known += [times[0], times[-1]]
        if known:
            since = min(since, known[-1])
        for file in folder.glob("*.damaged"):  # also those that an earlier process did not get back
            if not file.with_suffix(".parquet").exists():
                with suppress(ValueError):  # a person may have left copies with other names
                    since = min(since, _named(file))
        since = max(since, end - scanner.HISTORY)
        return _Past(since, min([since, *known]))

    def _fetch(self, market: str, symbol: str, start: datetime, stop: datetime) -> pl.DataFrame:
        """What the broker has. The store gets those bars that it has not, or has with other prices."""
        if stop - start > SILENCE:
            self._beat("busy", f"pobieranie historii {market}")
        bars = self._market.minutes(symbol, start, stop)
        new = bars.join(self._store.load(BROKER, market, start, stop), on=list(BAR_SCHEMA), how="anti")
        # newest file first: what a kill cuts off lies before the first stored bar, and is asked for again
        self._write(market, new.sort("t", descending=True))
        return bars

    def _write(self, market: str, bars: pl.DataFrame) -> None:
        for _ in range(5):
            with suppress(OSError):  # Windows replaces no file that somebody is reading just now
                self._store.write(BROKER, market, bars)
                return
            self._clock.sleep(0.2)
        self._store.write(BROKER, market, bars)

    # -- contract terms ----------------------------------------------------------------------

    def _read_terms(self, market: str, symbol: str, end: datetime) -> None:
        if market not in self._terms_read:
            self._keep_terms(market, symbol, asdict(self._market.spec(symbol)))
            self._terms_read.add(market)

    def _keep_terms(self, market: str, symbol: str, terms: dict[str, Any]) -> None:
        """One row per distinct terms; the one with the latest time holds those in force."""
        now = stamp = self._clock.now()
        with self._db.write() as con:
            row = con.execute(
                "SELECT ts, spec FROM instruments WHERE symbol = ? ORDER BY ts DESC LIMIT 1", (symbol,)
            ).fetchone()
            if row is not None:
                # the clock may have been set back since then
                stamp = max(now, parse(row["ts"]) + timedelta(milliseconds=1))
            before = json.loads(row["spec"]) if row is not None else {}
            if before.keys() == terms.keys():  # else it is the first row, or one of another program version
                names, risky = _changes(before, terms)
                if not names:
                    return
                title = market if market == symbol else f"{market} ({symbol})"
                listed = [f"{_RISKY.get(n, n)} {_plain(before[n])} -> {_plain(terms[n])}" for n in names]
                text = f"{title}: broker zmienil warunki kontraktu: {', '.join(listed)}"
                payload = {"message": text, "market": market, "symbol": symbol}
                severity = "critical" if risky else "info"
                log(con, "collector", "instrument", payload, now=now, ref=symbol, severity=severity)
            key = dumps({name: value for name, value in terms.items() if name not in _WORDS})
            con.execute(
                "INSERT INTO instruments(symbol, hash, ts, spec) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(symbol, hash) DO UPDATE SET ts = excluded.ts",
                (symbol, hashlib.sha256(key.encode()).hexdigest()[:16], iso(stamp), dumps(terms)),
            )

    # -- scan and calendar -------------------------------------------------------------------

    def _scan(self) -> None:
        now, last = self._clock.now(), scanner.scanned_at(self._db)
        if last is None or passed(last, now, SCAN_EVERY):
            self._beat("busy", "przeglad rynkow")
            budget = self._budget()
            inputs = (self._candidate(m, s, now, budget) for m, s in self._symbols.items())
            scanner.store(self._db, scanner.scan(inputs, now), now)

    def _candidate(self, market: str, symbol: str, now: datetime, budget: float) -> scanner.Candidate:
        spec = quote = minutes = None
        with suppress(*_FAILURES):
            spec = self._market.spec(symbol)
        with suppress(*_FAILURES):
            quote = self._market.quote(symbol)
        try:
            minutes = self._store.load(BROKER, market, now - scanner.HISTORY, now)
        except _FAILURES:
            self._pasts.pop(market, None)  # the next look puts a damaged file aside
        return scanner.Candidate(market, symbol, spec, quote, minutes, budget)

    def _refresh_calendar(self) -> None:
        now, pause = self._clock.now(), CALENDAR_AGAIN if self._warnings else CALENDAR_EVERY
        if self._refreshed is None or passed(self._refreshed, now, pause):
            self._beat("busy", "pobieranie kalendarza")
            self._warnings = calendar_feed.refresh(self._db, self._http, now)
            self._refreshed = now


def _times(file: Path) -> pl.Series | None:
    """The minutes in a month file; None when it is damaged.

    It is read as a whole, because nothing else shows that a part of it is damaged. What can be read counts
    as damaged too, unless this collector can have written it: every fifth file with a block of zeros can be
    read, with wrong times or prices, and one with other columns makes the others of its market unreadable.
    A file that is only locked counts as well, but Windows will not rename it, so it stays. Polars gets the
    bytes and not the path: it would keep a file mapped that it cannot read, and that one might not be
    renamed either.
    """
    try:
        first = _named(file)
        bars = pl.read_parquet(file.read_bytes())
    except (OSError, ValueError, *_UNREADABLE):
        return None
    if bars.schema != BAR_SCHEMA or bars.is_empty():
        return None
    own = pl.col("t").is_between(first, _month(first + timedelta(days=32)), closed="left")
    whole = pl.col("t").to_physical() % 60_000_000 == 0
    sound = bars.filter(own, whole, scanner.SOUND)
    return bars["t"] if sound.height == bars.height and bars["t"].is_sorted() else None


def _named(file: Path) -> datetime:
    """Beginning of the month after which the file is named."""
    return datetime.strptime(file.stem, "%Y-%m").replace(tzinfo=UTC)


def _month(moment: datetime) -> datetime:
    """The first minute of its month."""
    return moment.replace(day=1, hour=0, minute=0)


def _faults(shares: Mapping[str, float], spikes: Sequence[quality.Spike]) -> str:
    """What is wrong with the quotes of a session; empty when nothing is."""
    parts = []
    if short := [f"{market} {share:.0%}" for market, share in shares.items() if share < quality.SHORT]:
        parts.append(f"niepelne: {', '.join(short)} zwyklej liczby minut")
    if spikes:
        largest = sorted(spikes, key=lambda s: -abs(s.size))[:NAMED]
        named = [f"{s.market} {s.time.astimezone(WARSAW):%d.%m %H:%M} {s.size:+.1%}" for s in largest]
        more = f" i jeszcze {len(spikes) - NAMED}" if len(spikes) > NAMED else ""
        parts.append(f"podejrzane, skok ceny na jedna minute: {', '.join(named)}{more}")
    return "; ".join(parts)


def _shape(text: str) -> str:
    """The text without its numbers: a price or a duration in it does not make another failure."""
    return re.sub(r"\d+", "#", text)


def _changes(before: Mapping[str, Any], terms: Mapping[str, Any]) -> tuple[list[str], bool]:
    """Names of the terms that differ, and whether the risk of a position depends on one of them."""
    drift = abs(terms["tick_value_loss"] / before["tick_value_loss"] - 1)
    same = (*_WORDS, "tick_value_loss") if drift <= _DRIFT else _WORDS
    names = [name for name, value in terms.items() if name not in same and before[name] != value]
    return names, drift > _SHOCK or any(n in _RISKY and n != "tick_value_loss" for n in names)


def _plain(value: Any) -> str:
    """With spaces between thousands; on the phone six digits in a row would look like an account number."""
    return f"{value:,.8g}".replace(",", " ") if isinstance(value, int | float) else str(value)


# -- the process ---------------------------------------------------------------------------------------


def run(ctx: Context, market: Market | None = None, http: httpx.Client | None = None) -> None:
    """Collect until interrupted. Without a terminal the calendar is kept all the same."""
    settings = ctx.settings
    market = market or Mt5Broker(settings.broker, ctx.clock, gold=settings.symbols.get("XAUUSD", ""))
    with closing(market), closing(http or httpx.Client()) as web, suppress(KeyboardInterrupt):
        choose, budget = partial(_choose, ctx, market), partial(_budget, ctx)
        collector = Collector(market, ctx.store, ctx.db, ctx.clock, {}, web, budget, choose=choose)
        while True:
            collector.step()
            ctx.clock.sleep(PAUSE)


def _choose(ctx: Context, market: Market) -> dict[str, str]:
    """The broker's symbol for every market that it offers.

    Between equal contracts the spread of the moment decides, so the trader may have chosen another one a
    minute ago. Then its choice counts, unless the owner has given a name by hand.
    """
    by_hand, view = ctx.settings.symbols, _posted(ctx.db, board.SymbolsView)
    traded = {row.market: row.symbol for row in view.rows} if view else {}
    symbols = {}
    for name, choice in choose(market, by_hand).items():
        other = traded.get(name)
        symbols[name] = other if other in choice.others and name not in by_hand else choice.symbol
    if not symbols:
        raise BrokerError("broker nie oferuje zadnego rynku, ktory zna system")
    return symbols


def _budget(ctx: Context) -> float:
    """What one trade may risk now, as the trader has posted it; zero when nobody knows."""
    view = _posted(ctx.db, board.RiskView)
    return view.per_trade if view else 0.0


def _posted[V: (board.RiskView, board.SymbolsView)](db: Database, view: type[V]) -> V | None:
    """The trader's latest view; one written by another version of the program counts as missing."""
    try:
        found = board.read(db, view)
    except ValidationError:
        return None
    return found.value if found is not None else None
