"""One small order on the demo account, opened and closed at once, to prove the whole way of an order.

It goes through the same module as every other order but keeps books of its own. So the results of the desk
stay clean, and what a broken trial has left behind is found and closed by the next one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta

from desk import switches
from desk.broker.base import Broker, BrokerError
from desk.broker.choose import choose
from desk.broker.mt5 import masked
from desk.clock import is_market_open
from desk.context import Context
from desk.domain import QUOTE_AGE, Account, Check, ExitReason, Mode, Quote, Side, Signal, SymbolSpec
from desk.execution import Executor, Exit, Holding, intent_id
from desk.gate import MARGIN, MONEY, SLIP, Verdict
from desk.markets import MARKETS, match
from desk.reports import unsettled
from desk.riskbook import RiskBook
from desk.store.db import Database, parse

#: Name of the control with the mark of the account of the last successful trial, and of its books' folder.
KEY = "try-order"
STEPS = ("account", "market", "size", "open", "position", "close", "result")

#: Gold is what the desk trades most. Where it does not fit, currencies have the smallest positions.
_FIRST = ("XAUUSD", "EURUSD")
#: The stop is a safety net here, so it is wide: this share of the risk of a trade ...
_SHARE = 0.9
#: ... and at most this share of the price. It is no use nearer than some spreads.
_WIDEST, _SPREADS = 0.005, 5
#: An answer of the broker is waited for this long.
_PATIENCE, _PAUSE = timedelta(minutes=2), 0.5
#: When a trial breaks, closing what it may have opened is tried for this long, with these pauses in seconds:
#: the broker has to show that a position is gone before anybody closes it a second time.
_TIDYING, _BEFORE_AGAIN = timedelta(seconds=30), 2.0
#: The first market may be quiet for a moment.
_QUIET = 15
#: The clock of the desk and the times in the broker's history agree this well.
_CLOCKS = timedelta(minutes=1)
_CENTS = 0.02
_IN_DOUBT, _DONE = ("SENT", "UNKNOWN"), ("CLOSED", "REJECTED", "ABANDONED")
_BY_HAND = "zamknij ja w terminalu albo w aplikacji MetaTrader 5 na telefonie"


class _Stop(Exception):
    """The trial ends here, for this reason."""


@dataclass(frozen=True, slots=True)
class _Plan:
    market: str
    spec: SymbolSpec
    price: float
    sl: float

    @property
    def distance(self) -> float:
        return self.price - self.sl

    @property
    def risk(self) -> float:
        return self.spec.min_risk(self.distance)


def passed(ctx: Context) -> bool:
    """Has an order gone all the way on the chosen account? A trial that failed later takes it back."""
    control, chosen = ctx.db.control(KEY), ctx.settings.broker
    return control is not None and control.value == switches.mark(chosen.login, chosen.server)


def attempt(ctx: Context, broker: Broker, tell: Callable[[Check], None], *, market: str = "") -> bool:
    """Buy and sell the smallest position. Every step is told as it ends, up to the first that fails."""
    with Database(ctx.state_dir / KEY / "desk.db") as db:
        trial = _Trial(ctx, broker, db, market)
        for name in STEPS:
            try:
                detail = getattr(trial, name)()
            except (_Stop, BrokerError) as exc:
                detail = f"{exc}{trial.tidy()}"
                tell(Check(name, False, detail))
                trial.remember(detail, ok=False)
                return False
            except BaseException:
                trial.tidy()
                raise
            tell(Check(name, True, detail))
        trial.remember(detail, ok=True)
        return True


class _Trial:
    """The steps in the order of `STEPS`. Each returns what it has found or raises `_Stop`."""

    def __init__(self, ctx: Context, broker: Broker, db: Database, market: str) -> None:
        self._ctx, self._broker, self._db, self._clock = ctx, broker, db, ctx.clock
        self._asked = match(market.upper()) or market
        self._magic = ctx.settings.broker.magic
        self._name = ""
        """The trade in the books of the trial, from the moment an order may leave."""

    # -- before anything is sent -----------------------------------------------------------------

    def account(self) -> str:
        ctx, wanted = self._ctx, self._ctx.settings.broker
        if why := switches.killed(ctx.db, ctx.state_dir):
            raise _Stop(f"handel jest zatrzymany: {why}")
        if switches.mode(ctx.db) is Mode.DEMO:
            raise _Stop("na tym rachunku handluje teraz sam system; najpierw: desk mode dry")
        if count := len(unsettled(ctx.db, Mode.DEMO)):
            raise _Stop(f"system ma niezamkniete transakcje na rachunku demo: {count}; sprawdz: desk status")
        self._broker.connect()
        terminal, account = self._broker.terminal(), self._broker.account()
        shown = masked(account.login, account.server)
        if not account.is_demo:
            raise _Stop(f"rachunek {shown} nie jest na pewno kontem demo, niczego nie wysylam")
        if (account.login, account.server) != (wanted.login, wanted.server):
            raise _Stop("terminal jest zalogowany na innym koncie niz w config/desk.toml, [broker]")
        if not terminal.connected:
            raise _Stop("terminal nie ma polaczenia z serwerem brokera")
        if not terminal.trade_allowed:
            raise _Stop("handel automatyczny jest wylaczony: wlacz w terminalu przycisk Algo Trading")
        if not account.trade_allowed:
            raise _Stop(f"na rachunku {shown} programy nie moga handlowac (haslo inwestora?)")
        self._book = RiskBook(self._db, ctx.settings.risk, Mode.DEMO)
        self._forget(account)
        self._desk = Executor(
            self._db, self._broker, self._book, self._clock, mode=Mode.DEMO, magic=self._magic
        )
        found = self._finish_the_last()
        self._forget(account)
        self._account = account.without(self._book.beyond)
        return f"konto demo {shown}, saldo {account.balance:.2f} {account.currency}{found}"

    def _forget(self, account: Account) -> None:
        """Neither a halt nor a peak that comes from an earlier trial counts."""
        with self._db.write() as con:
            con.execute("DELETE FROM risk_state")
        self._book.update(account.balance, account.equity, self._clock.now())

    def _finish_the_last(self) -> str:
        """Close what an earlier trial has left behind. Any other position is a reason to stop."""
        begun = self._db.query(
            "SELECT symbol FROM intents WHERE state IN ('SENT', 'UNKNOWN', 'OPEN', 'CLOSING')"
        )
        ours = {row["symbol"] for row in begun}
        others = [
            f"{p.symbol} {p.volume:g}"
            for p in self._broker.positions()
            if p.magic != self._magic or p.symbol not in ours
        ]
        if others:
            raise _Stop(f"na rachunku sa otwarte pozycje: {', '.join(others)}; proba potrzebuje pustego")
        if not ours:
            return ""
        self._desk.reconcile()
        if any(h.position is None for h in self._desk.holdings):
            why = "; ".join(self._desk.doubts)
            raise _Stop(f"poprzednia proba jest nierozstrzygnieta: {why}; sprobuj za godzine")
        for holding in self._desk.holdings:
            self._desk.close(holding, ExitReason.TIME)
        self._until(lambda: not self._desk.holdings)
        if self._desk.holdings:
            raise _Stop(f"nie udaje sie zamknac pozycji poprzedniej proby, {_BY_HAND}")
        return "; pozycja poprzedniej proby zamknieta"

    def market(self) -> str:
        if not is_market_open(self._clock.now()):
            raise _Stop("rynek jest zamkniety (weekend albo przerwa miedzy 17:00 a 18:00 w Nowym Jorku)")
        known = choose(self._broker, self._ctx.settings.symbols)
        if self._asked and self._asked not in known:
            raise _Stop(f"broker nie ma rynku {self._asked}, mozliwe: {', '.join(known) or 'zaden'}")
        wanted = [name for name in (*_FIRST, *MARKETS) if name in known]
        reasons: dict[str, str] = {}
        for name in [self._asked] if self._asked else dict.fromkeys(wanted):
            try:
                self._plan = self._fit(name, known[name].symbol, patient=not reasons)
            except (_Stop, BrokerError) as exc:
                reasons[name] = str(exc)
                continue
            skipped = "".join(f"; {market} pominiety: {why}" for market, why in reasons.items())
            return f"{name}, u brokera {self._plan.spec.name}, cena {self._plan.price:g}{skipped}"
        said = "; ".join(f"{market}: {why}" for market, why in reasons.items())
        raise _Stop(f"nie ma na czym sprobowac. {said or 'broker nie ma zadnego ze znanych rynkow'}")

    def _fit(self, market: str, symbol: str, *, patient: bool) -> _Plan:
        """The smallest position with the widest stop that a trade on this account may have."""
        account, limits = self._account, self._ctx.settings.risk
        spec, quote = self._broker.spec(symbol), self._fresh(symbol, patient=patient)
        may_lose = _SHARE * limits.per_trade * min(account.balance, account.equity)
        widest = min(may_lose / spec.min_risk(1.0), _WIDEST * quote.mid)
        nearest = max(_SPREADS * quote.spread, 2 * spec.stops_level_points * spec.point, 10 * spec.tick_size)
        if widest < nearest:
            raise _Stop(
                f"najmniejsza pozycja ryzykuje {spec.min_risk(nearest):.2f} {account.currency},"
                f" dozwolone {may_lose:.2f}"
            )
        price = quote.entry_price(Side.LONG)
        plan = _Plan(market, spec, price, spec.round_price(price - widest))
        margin = self._broker.margin(symbol, Side.LONG, spec.volume_min, price)
        if margin > MARGIN * account.margin_free:
            raise _Stop(f"depozyt {margin:.2f} {account.currency} to za duzo na ten rachunek")
        return plan

    def _fresh(self, symbol: str, *, patient: bool) -> Quote:
        end = self._clock.now() + timedelta(seconds=_QUIET if patient else 0)
        while (quote := self._broker.quote(symbol)).age(self._clock.now()) > QUOTE_AGE:
            if self._clock.now() >= end:
                raise _Stop("brak swiezych notowan")
            self._clock.sleep(1)
        return quote

    def size(self) -> str:
        plan, currency = self._plan, self._account.currency
        volume = plan.spec.volume_min
        loss = self._broker.loss(plan.spec.name, Side.LONG, volume, plan.price, plan.sl)
        if abs(loss - plan.risk) > MONEY * plan.risk:
            raise _Stop(
                f"strata przy stopie wedlug kalkulatora brokera {loss:.2f} {currency},"
                f" a wedlug opisu kontraktu {plan.risk:.2f}"
            )
        return f"{volume:g} lota, stop loss {plan.distance:g} od ceny, ryzyko {plan.risk:.2f} {currency}"

    # -- the order -------------------------------------------------------------------------------

    def open(self) -> str:
        plan, now = self._plan, self._clock.now()
        signal = Signal("proba", "", plan.spec.name, Side.LONG, now, plan.distance, None, now + _PATIENCE)
        slip = max(1, round(SLIP * plan.distance / plan.spec.point))
        verdict = Verdict((), plan.spec.volume_min, plan.risk, plan.price, plan.sl, 0.0, slip)
        self._name = intent_id(Mode.DEMO, signal)
        self._desk.open(signal, plan.market, verdict)
        self._until(lambda: self._row()["state"] not in _IN_DOUBT)
        row = self._row()
        if row["state"] in _IN_DOUBT:
            raise _Stop(
                f"broker nie powiedzial, czy wykonal zlecenie: {row['message']} ({row['code']});"
                " za godzine uruchom jeszcze raz: desk try-order"
            )
        if row["state"] == "REJECTED" and row["code"] <= 0:
            self._name = ""
            raise _Stop(f"zlecenie nie wyszlo: {row['message']}")
        if row["state"] in ("REJECTED", "ABANDONED"):
            raise _Stop(f"broker nie przyjal zlecenia: {row['message']} ({row['code']})")
        took = (self._clock.now() - now).total_seconds()
        return f"kupione po {row['fill_price']:g}, oczekiwano {plan.price:g}, po {took:.1f} s"

    def position(self) -> str:
        """The stop must be seen at the broker. The order module itself closes a position without one."""
        self._until(lambda: (held := self._held()) is None or held.position is not None)
        if halted := self._book.state(()).halted:
            raise _Stop(halted)
        held = self._held()
        if held is None or held.position is None:
            raise _Stop("; ".join(self._desk.doubts) or "pozycja zniknela, zanim proba ja zamknela")
        return f"u brokera {held.symbol} {held.position.volume:g} ze stop lossem {held.position.sl:g}"

    def close(self) -> str:
        begun = self._clock.now()
        if held := self._held():
            self._desk.close(held, ExitReason.TIME)
        self._until(lambda: self._row()["state"] in _DONE)
        self._closed, row = self._clock.now(), self._row()
        if row["state"] != "CLOSED":
            raise _Stop("; ".join(self._desk.doubts) or "nie udalo sie zamknac pozycji")
        return f"sprzedane po {row['close_price']:g}, po {(self._closed - begun).total_seconds():.1f} s"

    def result(self) -> str:
        row, currency = self._row(), self._account.currency
        ahead = parse(row["close_time"]) - self._closed
        if abs(ahead) > _CLOCKS:
            raise _Stop(
                f"czas transakcji u brokera rozni sie od naszego o {ahead.total_seconds():+.0f} s,"
                " zle rozpoznany czas serwera"
            )
        expected = (row["close_price"] - row["fill_price"]) * self._plan.spec.min_risk(1.0)
        if abs(row["gross"] - expected) > _CENTS + MONEY * abs(expected):
            raise _Stop(
                f"broker podal wynik {row['gross']:+.2f} {currency},"
                f" a z cen i opisu kontraktu wychodzi {expected:+.2f}"
            )
        return f"wynik {row['net']:+.2f} {currency}, w tym prowizja i swap {row['costs']:+.2f}"

    # -- whatever happens ------------------------------------------------------------------------

    def tidy(self) -> str:
        """Leave no position behind. The answer names one that is still open, or is empty."""
        if not self._name:
            return ""
        end, left = self._clock.now() + _TIDYING, ["nie wiadomo"]
        way_out = Exit(self._broker, self._magic, self._clock)
        # a position can take a moment to be shown, so an empty list alone proves nothing
        while (left or self._row()["state"] not in _DONE) and self._clock.now() < end:
            try:
                way_out.step()
                self._look(_BEFORE_AGAIN)
                left = [
                    f"{p.symbol} {p.volume:g} ze stop lossem {p.sl:g}"
                    for p in self._broker.positions()
                    if p.magic == self._magic
                ]
            except BrokerError as exc:
                left = [f"nie wiadomo, bo {exc}"]
                self._clock.sleep(_BEFORE_AGAIN)
        if not left:
            return ""
        text = f"POZYCJA PROBY MOZE BYC OTWARTA: {', '.join(left)}; {_BY_HAND}"
        with suppress(sqlite3.Error):  # the text matters more than its place in the journal
            self._ctx.db.log("cli", "error", {"message": text}, now=self._clock.now(), severity="critical")
        return f". {text}"

    def remember(self, detail: str, *, ok: bool) -> None:
        """Only an order that has left the program proves anything, for better or worse."""
        if self._name:
            account = switches.mark(self._account.login, self._account.server) if ok else ""
            reason = f"{self._plan.spec.name}: {detail}"
            self._ctx.db.set_control(KEY, account, actor="cli", now=self._clock.now(), reason=reason)

    # -- small helpers ---------------------------------------------------------------------------

    def _row(self) -> sqlite3.Row:
        [row] = self._db.query("SELECT * FROM intents WHERE id = ?", (self._name,))
        return row

    def _held(self) -> Holding | None:
        return next((h for h in self._desk.holdings if h.id == self._name), None)

    def _look(self, pause: float = _PAUSE) -> None:
        self._clock.sleep(pause)
        with suppress(BrokerError):  # a broken link may come back
            self._desk.reconcile()

    def _until(self, done: Callable[[], bool]) -> None:
        """Look at the broker again and again, but not for ever."""
        end = self._clock.now() + _PATIENCE
        while not done() and self._clock.now() < end:
            self._look()
