"""Orders and positions. The only module that sends anything to a broker.

Three rules keep it safe. An intent is on disk before the broker hears of it. An order without a clear
answer is never sent again: the positions and deals at the broker show what became of it. And everything
the books and the broker disagree about is a doubt, for which the trade gate refuses any new order.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from desk.broker.base import Broker, BrokerError, online
from desk.clock import Clock
from desk.domain import Deal, ExitReason, Mode, OrderRequest, OrderResult, Outcome, Position, Side, Signal
from desk.gate import SIGNAL_AGE, Verdict
from desk.markets import MARKETS, bet, match
from desk.risk import Exposure
from desk.riskbook import RiskBook
from desk.store.db import Database, dumps, insert, iso, log, parse

#: Stands in the books for a strategy when a position carries our stamp but belongs to no decision.
NO_STRATEGY = "nieznana"
_ACTOR = "egzekucja"

#: What became of an order or a position is asked this long: fills half an hour after a "timeout" have
#: been reported.
GIVE_UP = timedelta(minutes=60)
#: A fill later than this has nothing to do with the signal any more.
LATE = timedelta(minutes=5)
_TOO_LATE = "zrealizowane za pozno, by mialo sens"
#: Disagreement between the broker's clock and ours that is still normal.
SKEW = timedelta(minutes=2)

#: Doubt with a known cause: the order is on its way, or the connection broke. Any other needs a person.
_WAITING = {10008, 10011, 10012, 10028, 10031}
#: Refusals that belong to trading. All others mean a wrong setting or an error of ours.
_MARKET = {10004, 10006, 10018, 10020, 10021, 10024, 10029}
_POSITION_CLOSED = 10036
#: Seconds between attempts to close a position; the last one repeats.
_PAUSES = (2, 5, 10, 30, 60)
#: The least when the last order may still be on its way: with a hedging account, and with any other.
_PAUSE_IN_DOUBT = {True: 10, False: 60}
#: A closing that takes longer than this needs a person.
_SLOW = timedelta(minutes=1)
#: Slippage, in points, that is accepted when a position has to go.
_ANY_PRICE = 10_000
#: What the owner can do about a position that does not close. Its market may end within minutes.
_BY_HAND = ", zamknij ja teraz w terminalu albo w MetaTrader 5 na telefonie"
#: How often a question is asked again whose answer may only be late, and the seconds in between.
_LOOKS, _LOOK_PAUSE = 5, 0.5
_EXITS = {"SL": ExitReason.STOP, "TP": ExitReason.TARGET}
#: Stands for the answer to an order of another process.
_BEGUN = OrderResult(Outcome.UNKNOWN, 0, "zamykanie bylo juz zaczete")
_ACTIVE = ("SENT", "UNKNOWN", "OPEN", "CLOSING")
_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class Holding:
    """A trade that is open at the broker, or may be."""

    id: str
    strategy_id: str
    market: str
    symbol: str
    side: Side
    state: str
    """SENT and UNKNOWN when nobody knows whether it exists, OPEN, or CLOSING while it is being closed."""
    opened: datetime
    hold_until: datetime
    stop_distance: float
    volume: float
    risk: float
    """Money that this volume was allowed to lose."""
    position: Position | None
    """As the broker shows it; None while it cannot be found."""

    @property
    def at_risk(self) -> float:
        """Money lost, counted from the entry, if the stop is hit: by the real entry, stop and volume."""
        p = self.position
        if p is None or not p.sl or not self.stop_distance:
            return self.risk
        distance = (p.price_open - p.sl) * self.side
        return max(0.0, self.risk * distance / self.stop_distance * p.volume / self.volume)


@dataclass(slots=True)
class _Trouble:
    since: datetime
    alarm: timedelta | None
    """The phone rings when it lasts this long, and then ever more rarely. None: only a warning."""
    asked: datetime | None = None

    def ring(self, now: datetime, call: Callable[[], None]) -> None:
        if self.alarm is not None and now - self.since >= self.alarm:
            call()
            self.alarm *= 6  # not before: the database may be busy


@dataclass(frozen=True, slots=True)
class _Attempts:
    count: int
    last: datetime
    pause: timedelta
    doubtful: bool = False
    """The last order may still be on its way."""

    def seen(self, now: datetime) -> _Attempts:
        """Their time by the clock of today. If that was set back, the pause must not take an hour."""
        return self if self.last <= now else replace(self, last=now)

    def due(self, now: datetime) -> bool:
        """Is it time for the next one?"""
        return now - self.last >= self.pause

    def hurried(self, *, hedging: bool) -> _Attempts:
        """As after the first order, unless the last one is in doubt and could be carried out twice."""
        if self.doubtful and not hedging:
            return self
        return _Attempts(1, self.last, timedelta(seconds=_PAUSES[0]))

    @classmethod
    def of_others(cls, last: datetime, *, hedging: bool) -> _Attempts:
        """A process before this one has begun to close, and nobody knows what its last order has come to.

        The server of a hedging account finds the position by its ticket, so it does not close it twice.
        """
        pause = timedelta() if hedging else timedelta(seconds=_PAUSE_IN_DOUBT[hedging])
        return cls(0, last, pause, doubtful=not hedging)

    @classmethod
    def after(
        cls, before: _Attempts | None, answer: OrderResult, now: datetime, *, hedging: bool
    ) -> _Attempts:
        count, doubtful = before.count if before else 0, answer.outcome is Outcome.UNKNOWN
        pause = _PAUSES[min(count, len(_PAUSES) - 1)]
        if doubtful:
            pause = max(pause, _PAUSE_IN_DOUBT[hedging])
        return cls(count + 1, now, timedelta(seconds=pause), doubtful)


def intent_id(mode: Mode, signal: Signal) -> str:
    """The same for the same signal, always, and short enough for the comment of an order."""
    text = "|".join((mode.value, signal.strategy_id, signal.symbol, iso(signal.bar_close)))
    return "d" + hashlib.sha256(text.encode()).hexdigest()[:16]


class Executor:
    """Orders of one mode. There may be only one at a time for the same books, in the trader."""

    def __init__(
        self,
        db: Database,
        broker: Broker,
        book: RiskBook,
        clock: Clock,
        *,
        mode: Mode,
        magic: int,
        busy: Callable[[str], None] = lambda _: None,
        stopped: Callable[[], str] = lambda: "",
    ) -> None:
        """`busy` is called before every order, because the answer can take minutes.

        It may fail, so nothing is noted as sent before it. `stopped` says why nothing may be opened any
        more: between the consent of the gate and the order somebody can press the switch.
        """
        self._db, self._broker, self._book, self._clock = db, broker, book, clock
        self._mode, self._magic, self._busy, self._stopped = mode, magic, busy, stopped
        self._by_hand = _BY_HAND if mode is Mode.DEMO else ""  # a simulated position is in no terminal
        self.holdings: list[Holding] = []
        self.doubts: tuple[str, ...] = ()
        """What the books and the broker disagreed about in the last `reconcile`."""
        self._troubles: dict[str, _Trouble] = {}
        self._present: dict[str, tuple[_Trouble, str]] = {}
        self._attempts: dict[str, _Attempts] = {}
        self.closings = 0
        """How many orders to close something the broker has carried out."""
        self._unwritten: list[str] = []
        """Reasons to stop that the database has not taken yet. Nobody else knows them."""
        # the program has just started, so whatever the books say, nothing is being sent now
        for row in self._rows("PENDING"):
            self._set(row["id"], state="ABANDONED", message="program zatrzymal sie przed wyslaniem")
        for row in self._rows("SENT"):
            self._set(row["id"], state="UNKNOWN", message="program zatrzymal sie w trakcie wysylania")

    def exposures(self) -> list[Exposure]:
        """Open positions as risk, those in doubt included."""
        return [
            Exposure(h.symbol, h.side, h.at_risk, h.strategy_id, bet(h.market, h.side))
            if h.market in MARKETS
            else Exposure(h.symbol, h.side, h.at_risk, h.strategy_id, h.symbol)
            for h in self.holdings
        ]

    # -- orders --------------------------------------------------------------------------------

    def open(self, signal: Signal, market: str, verdict: Verdict) -> None:
        """Send the order for a signal that has passed the gate. Every signal is used once at most."""
        if not verdict.ok or verdict.volume <= 0:
            raise ValueError("zlecenie bez zgody bramki")
        name, now = intent_id(self._mode, signal), iso(self._clock.now())
        with self._db.write() as con:
            # what is still PENDING broke off before anything was sent
            con.execute("DELETE FROM intents WHERE id = ? AND state = 'PENDING'", (name,))
            if con.execute("SELECT 1 FROM intents WHERE id = ?", (name,)).fetchone():
                return
            insert(con, "intents", _row(name, now, self._mode, signal, market, verdict))
        request = OrderRequest(
            intent_id=name,
            symbol=signal.symbol,
            side=signal.side,
            volume=verdict.volume,
            sl=verdict.sl,
            tp=verdict.tp,
            max_deviation_points=verdict.deviation,
            magic=self._magic,
            price=verdict.price,
            expires=signal.bar_close + SIGNAL_AGE,
            called_off=self._stopped,
        )
        self._busy(f"zlecenie {request.symbol}")
        answer = self._check(request)
        if answer.outcome is Outcome.FILLED:
            self._set(name, state="SENT")
            answer = _ask(self._broker.send, request)
            self._judge(request, answer)
        said = {"code": answer.code, "message": answer.message, "broker_order": answer.order or None}
        if answer.outcome is Outcome.REJECTED:
            self._set(name, state="REJECTED", **said)
        elif answer.outcome is Outcome.UNKNOWN or not answer.order:  # without its number it has to be found
            self._set(name, state="UNKNOWN", **said)
        else:
            self._set(name, **said)
            price, volume = answer.price or verdict.price, answer.volume or request.volume
            self._found(self._row(name), answer.order, price, volume, self._clock.now())
        self._note("open", request, answer)
        if answer.outcome is not Outcome.REJECTED:
            self._look_for(name)

    def _check(self, request: OrderRequest) -> OrderResult:
        """What the broker thinks of an order. Nothing leaves here, so silence is simply asked again."""
        answer = _ask(self._broker.check, request)
        for _ in range(_LOOKS):
            silent = answer.code < 0  # it was the terminal that did not answer, not the broker who refused
            if not silent or (request.expires and self._clock.now() > request.expires) or self._stopped():
                break
            self._clock.sleep(_LOOK_PAUSE)
            answer = _ask(self._broker.check, request)
        return answer

    def close(self, holding: Holding, reason: ExitReason) -> None:
        """Close a position. When that does not work at once, `reconcile` keeps trying."""
        if holding.state == "OPEN" and holding.position is not None:
            self._leave(holding.id, holding.position, exit_reason=reason.value)

    def hurry(self) -> None:
        """The program is about to end, so what was refused does not wait until its turn comes.

        To be said before every look, because every refusal makes the next pause longer.
        """
        hedging = self._broker.hedging
        self._attempts = {name: a.hurried(hedging=hedging) for name, a in self._attempts.items()}

    def learn(self, way_out: Exit) -> None:
        """Take over what this process has tried without the books.

        That was because nobody knew the time of the server, and perhaps somebody has set the clock right
        since then. So the pause after an order that could be carried out twice begins now.
        """
        now, hedging = self._clock.now(), self._broker.hedging
        for row in self._rows("OPEN", "CLOSING"):
            if (tried := way_out.tried(row["position_ticket"])) is not None:
                twice = tried.doubtful and not hedging
                self._attempts[row["id"]] = replace(tried, last=now) if twice else tried

    def unsure(self, name: str) -> bool:
        """The last order to close this trade may still be on its way, as far as this process can tell."""
        attempts = self._attempts.get(name)
        return attempts is None or attempts.doubtful

    def under_way(self) -> dict[int, datetime]:
        """Positions whose last closing order from here has had no clear answer, and when that was."""
        tried = [(h.position, self._attempts.get(h.id)) for h in self.holdings]
        return {p.identifier: a.last for p, a in tried if p is not None and a is not None and a.doubtful}

    def _leave(self, name: str, position: Position, **values: Any) -> None:
        """Send a closing order. Its time stays in the books, for a process that comes after this one."""
        request = _closing(name, position, self._magic)
        self._busy(f"zlecenie {request.symbol}")
        self._set(name, state="CLOSING", **values)
        before, hedging = self._attempts.get(name), self._broker.hedging
        if not hedging:  # whoever is stopped before the answer has an order that may be on its way
            self._attempts[name] = _Attempts.after(before, _BEGUN, self._clock.now(), hedging=hedging)
        answer = _ask(self._broker.send, request)
        self.closings += answer.outcome is Outcome.FILLED
        self._attempts[name] = _Attempts.after(before, answer, self._clock.now(), hedging=hedging)
        self._judge(request, answer)
        self._note("close", request, answer)
        if answer.outcome is Outcome.UNKNOWN:  # it may have taken a minute, and the pause begins only now
            self._set(name, state="CLOSING")

    def _look_for(self, name: str) -> None:
        """The terminal shows a new position after a moment, and its stop has to be seen there."""
        for _ in range(_LOOKS):
            self.reconcile()
            if all(h.position is not None for h in self.holdings if h.id == name):
                return
            self._clock.sleep(_LOOK_PAUSE)

    def _judge(self, request: OrderRequest, answer: OrderResult) -> None:
        """This is the first thing to be written down after an answer, because nobody comes back to it."""
        if why := riddle(request, answer):
            self._halt(why)

    def _note(self, action: str, request: OrderRequest, answer: OrderResult) -> None:
        note(self._db, action, request, answer, self._clock.now())

    # -- books against broker --------------------------------------------------------------------

    def reconcile(self) -> None:
        """Compare the books with the broker, settle what has ended, go on with unfinished closings.

        Only a list of positions is needed for it. Whatever else gets no answer concerns one trade, stays
        in doubt and keeps nobody from closing the others.
        """
        self._write_halts()
        now, self._present = self._clock.now(), {}
        shown = {p.identifier: p for p in self._broker.positions()}
        for row in self._rows("PENDING"):
            self._drop(row, now)
        for row in self._rows("SENT", "UNKNOWN"):
            self._search(row, shown.values(), now)
        strangers = dict(shown)
        for row in self._rows("OPEN", "CLOSING"):
            position = strangers.pop(row["position_ticket"], None)
            if position is None:
                self._settle(row, now)
            else:
                self._tend(row, position, now)
        for position in strangers.values():
            self._meet(position, now)
        self.holdings = [_holding(r, shown.get(r["position_ticket"])) for r in self._rows(*_ACTIVE)]
        self.doubts = tuple(text for _, text in self._present.values())
        self._troubles = {key: trouble for key, (trouble, _) in self._present.items()}
        self._attempts = {h.id: self._attempts[h.id] for h in self.holdings if h.id in self._attempts}

    def _drop(self, row: sqlite3.Row, now: datetime) -> None:
        """Something broke between the note and the sending. While the signal lives, `open` can come again."""
        if now - parse(row["created"]) > SIGNAL_AGE:
            text = (
                f"zlecenia {row['id']} ({row['symbol']}) nie wyslano na czas, bo baza danych nie odpowiadala"
            )
            self._end(
                row["id"], "books", {"message": text}, severity="warning", state="ABANDONED", message=text
            )

    def _search(self, row: sqlite3.Row, shown: Iterable[Position], now: datetime) -> None:
        """Find out what became of an order that was never answered."""
        made, taken = parse(row["created"]), self._tickets()
        for p in shown:
            if p.identifier in taken or not self._is(row, p.magic, p.comment, p.symbol, p.side, p.time_open):
                continue
            if p.time_open - made > LATE:  # `_meet` deals with the position
                self._set(row["id"], state="ABANDONED", message=_TOO_LATE)
            else:
                self._found(row, p.identifier, p.price_open, p.volume, p.time_open)
            return
        waited, name = now - made, f"zlecenie {row['id']} ({row['symbol']})"
        deals = self._history(row, now)
        for d in deals or ():
            entry = d.is_entry and d.position_id not in taken
            if not entry or not self._is(row, d.magic, d.comment, d.symbol, d.side, d.time):
                continue
            if d.time - made > LATE:  # not shown, or gone already: into the books as `_meet` would do it
                self._halt(f"spozniona realizacja, {name}")
                self._adopt(f"p{d.position_id}", _opened_by(d, row["sl"], row["tp"]), now)
                self._set(row["id"], state="ABANDONED", message=_TOO_LATE)
            else:
                self._found(row, d.position_id, d.price, d.volume, d.time)
            return
        if waited < GIVE_UP or deals is None:
            text = f"{name} bez odpowiedzi brokera od {waited.total_seconds():.0f} s"
            self._doubt(row["id"], text, now, alarm=timedelta(minutes=2))
            return
        said = {"message": f"{name}: broker nie pokazal go przez godzine"}
        text = "broker nie pokazal tego zlecenia przez godzine"
        self._end(row["id"], "books", said, severity="warning", state="ABANDONED", message=text)

    def _is(
        self, row: sqlite3.Row, magic: int, comment: str, symbol: str, side: Side, moment: datetime
    ) -> bool:
        """Does this trade at the broker belong to the order? Some brokers write comments of their own."""
        if comment == row["id"]:
            return True
        same = (magic, symbol, side) == (self._magic, row["symbol"], row["side"])
        return same and moment >= parse(row["created"]) - SKEW

    def _found(self, row: sqlite3.Row, ticket: int, price: float, volume: float, moment: datetime) -> None:
        self._set(
            row["id"],
            state="OPEN",
            position_ticket=ticket,
            fill_price=price,
            fill_volume=volume,
            fill_time=iso(moment),
            risk_money=row["risk_money"] * volume / row["volume"],
        )

    def _tend(self, row: sqlite3.Row, position: Position, now: datetime) -> None:
        """Look after a position that is where the books say."""
        name, size = row["id"], f"{position.symbol} {position.volume:g}"
        if position.price_open != row["fill_price"] or (position.sl and position.sl != row["sl"]):
            self._set(name, fill_price=position.price_open, sl=position.sl or row["sl"])
        if position.volume > row["volume"] + _EPS:
            self._doubt(name + "v", f"pozycja {size} jest wieksza niz w zapisach", now)
        elif position.volume > row["fill_volume"] + _EPS:  # the rest of an order that was filled in parts
            risk = row["risk_money"] * position.volume / row["fill_volume"]
            self._set(name, fill_volume=position.volume, risk_money=risk)
        if row["state"] == "CLOSING":
            text = f"pozycja {size} nie jest jeszcze zamknieta"  # its own doubt: `_settle` counts an hour
            self._doubt(name + "c", text, now, alarm=_SLOW, hint=self._by_hand)
            others = _Attempts.of_others(parse(row["updated"]), hedging=self._broker.hedging)
            self._attempts[name] = self._attempts.get(name, others).seen(now)
            if self._attempts[name].due(now):
                self._leave(name, position)
        elif not position.sl:
            self._halt(f"pozycja {size} nie ma stop lossa u brokera, zamykam ja")
            self._leave(name, position, exit_reason=ExitReason.KILL.value)

    def _meet(self, position: Position, now: datetime) -> None:
        """Deal with a position that the books do not expect."""
        key, size = f"p{position.identifier}", f"{position.symbol} {position.volume:g}"
        if position.magic != self._magic:
            self._doubt(key, f"obca pozycja na rachunku: {size}", now)
            return
        settled = self._db.one(
            "SELECT updated FROM intents WHERE mode = ? AND position_ticket = ? AND state = 'CLOSED'",
            (self._mode.value, position.identifier),
        )
        if settled and now - parse(settled["updated"]) < timedelta(minutes=1):
            self._doubt(key, f"broker wciaz pokazuje rozliczona pozycje {size}", now)
            return
        if self._db.one("SELECT 1 FROM intents WHERE id = ?", (position.comment,)):
            self._halt(f"spozniona realizacja zlecenia {position.comment} ({size}), zamykam pozycje")
        else:
            self._halt(
                f"pozycja {size} ma znak systemu, a nie ma jej w zapisach, zamykam ja; "
                "sprawdz, czy na tym rachunku nie handluje drugi komputer"
            )
        self._adopt(key, position, now)
        self._leave(key, position)

    def _adopt(self, name: str, position: Position, now: datetime) -> None:
        """Take a position into the books, so that its result is counted, and mark it for closing."""
        risk = 0.0
        if (position.price_open - position.sl) * position.side > 0 and position.sl:
            with suppress(BrokerError):  # it has to go, whatever it may lose
                risk = self._broker.loss(
                    position.symbol, position.side, position.volume, position.price_open, position.sl
                )
        with self._db.write() as con:
            # it may have been in the books before and given up, when the broker did not show it for an hour
            con.execute("DELETE FROM intents WHERE id = ?", (name,))
            insert(
                con,
                "intents",
                {
                    "id": name,
                    "created": iso(position.time_open),
                    "updated": iso(now),
                    "mode": self._mode.value,
                    "strategy_id": NO_STRATEGY,
                    "fingerprint": "",
                    "market": match(position.symbol) or "",
                    "symbol": position.symbol,
                    "side": int(position.side),
                    "signal_time": iso(position.time_open),
                    "state": "CLOSING",
                    "volume": position.volume,
                    "stop_distance": abs(position.price_open - position.sl) if position.sl else 0.0,
                    "sl": position.sl,
                    "tp": position.tp,
                    "hold_until": iso(now),
                    "risk_money": risk,
                    "fill_price": position.price_open,
                    "fill_volume": position.volume,
                    "fill_time": iso(position.time_open),
                    "position_ticket": position.identifier,
                    "exit_reason": ExitReason.KILL.value,
                },
            )

    def _settle(self, row: sqlite3.Row, now: datetime) -> None:
        """The position is gone. Its result comes from the deals; without them it stays in doubt."""
        shown, trouble = self._history(row, now), self._troubles.get(row["id"])
        deals = [d for d in shown or () if d.position_id == row["position_ticket"]]
        entries, exits = [d for d in deals if d.is_entry], [d for d in deals if not d.is_entry]
        entered = sum(d.volume for d in entries) or row["fill_volume"]
        if not exits or sum(d.volume for d in exits) < entered - _EPS:
            text = f"pozycja {row['symbol']} zniknela, a broker nie pokazuje jej zamkniecia"
            if shown is None or trouble is None or now - trouble.since < GIVE_UP:
                self._doubt(row["id"], text, now, alarm=timedelta(seconds=30))
                return
            # no question will answer this any more, and a halt is something that a person can lift
            self._halt(f"{text} od godziny; wyniku tej transakcji nie ma w zapisach, sprawdz go w terminalu")
            self._set(row["id"], state="ABANDONED", message="broker nie pokazal zamkniecia przez godzine")
            return
        last = exits[-1]
        reason = _EXITS.get(last.reason, ExitReason.BROKER)
        if last.reason == "EXPERT" and (row["exit_reason"] or last.magic == self._magic):
            reason = ExitReason(row["exit_reason"] or ExitReason.KILL)  # by an `Exit`, without the books
        gross, costs = (round(sum(getattr(d, k) for d in deals), 6) for k in ("profit", "costs"))
        net, risk = gross + costs, row["risk_money"] * entered / row["fill_volume"]
        r = net / risk if risk else 0.0
        by_hand = "" if reason is not ExitReason.BROKER else f", zamkniete poza systemem ({last.reason})"
        payload = {
            "intent": row["id"],
            "strategy": row["strategy_id"],
            "symbol": row["symbol"],
            "reason": reason.value,
            "net": net,
            "r": r,
            "message": f"{row['symbol']} {reason.value}: {net:+.2f}, {r:+.2f} R{by_hand}",
        }
        severity = "info" if reason is not ExitReason.BROKER else "warning"
        self._end(
            row["id"],
            "trade",
            payload,
            severity="critical" if last.reason == "SO" else severity,
            state="CLOSED",
            fill_price=_average(entries) if entries else row["fill_price"],
            fill_volume=entered,
            risk_money=risk,
            close_time=iso(last.time),
            close_price=_average(exits),
            exit_reason=reason.value,
            gross=gross,
            costs=costs,
            net=net,
            r_multiple=r,
        )

    # -- small helpers ---------------------------------------------------------------------------

    def _history(self, row: sqlite3.Row, now: datetime) -> list[Deal] | None:
        """Deals since the order was made, or None when there is no answer now.

        A question that stays open is asked less often after a while.
        """
        trouble = self._troubles.get(row["id"])
        if trouble is not None:
            tired = now - trouble.since > timedelta(minutes=2)
            if tired and trouble.asked and now - trouble.asked < timedelta(seconds=10):
                return None
            trouble.asked = now
        margin = timedelta(hours=1)
        try:
            return self._broker.deals(parse(row["created"]) - margin, now + margin)
        except BrokerError:
            return None

    def _doubt(
        self, key: str, text: str, now: datetime, *, alarm: timedelta | None = None, hint: str = ""
    ) -> None:
        """`hint` tells the owner on the phone what to do about it."""
        trouble = self._troubles.get(key)
        if trouble is None:
            trouble = _Trouble(now, alarm)
            if alarm is None:
                self._log("books", {"message": text}, severity="warning")
        else:
            trouble.ring(now, lambda: self._log("books", {"message": text + hint}, severity="critical"))
        self._present[key] = (trouble, text)

    def _halt(self, reason: str) -> None:
        if reason not in self._unwritten:
            self._unwritten.append(reason)
        self._write_halts()

    def _write_halts(self) -> None:
        while self._unwritten:
            self._book.halt(self._unwritten[0], now=self._clock.now())
            del self._unwritten[0]  # not before: a busy database would swallow it

    def _log(self, kind: str, payload: Mapping[str, Any], *, ref: str = "", severity: str = "info") -> None:
        self._db.log(_ACTOR, kind, payload, now=self._clock.now(), ref=ref, severity=severity)

    def _rows(self, *states: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM intents WHERE mode = ? AND state IN (SELECT value FROM json_each(?))"
            " ORDER BY created, id",
            (self._mode.value, dumps(states)),
        )

    def _row(self, name: str) -> sqlite3.Row:
        [row] = self._db.query("SELECT * FROM intents WHERE id = ?", (name,))
        return row

    def _tickets(self) -> set[int]:
        """Positions that already belong to a trade in the books."""
        rows = self._db.query(
            "SELECT position_ticket FROM intents WHERE mode = ? AND position_ticket IS NOT NULL"
            " ORDER BY created DESC LIMIT 500",
            (self._mode.value,),
        )
        return {r["position_ticket"] for r in rows}

    def _set(self, name: str, **values: Any) -> None:
        with self._db.write() as con:
            self._change(con, name, values)

    def _end(self, name: str, kind: str, payload: Mapping[str, Any], *, severity: str, **values: Any) -> None:
        """The last change of a trade and what the journal says about it: both or neither."""
        with self._db.write() as con:
            self._change(con, name, values)
            log(con, _ACTOR, kind, payload, now=self._clock.now(), ref=name, severity=severity)

    def _change(self, con: sqlite3.Connection, name: str, values: Mapping[str, Any]) -> None:
        """The names of the columns come from this file."""
        columns = ", ".join(f"{column} = ?" for column in values)
        con.execute(
            f"UPDATE intents SET {columns}, updated = ? WHERE id = ?",  # noqa: S608
            (*values.values(), iso(self._clock.now()), name),
        )


class Exit:
    """Closes all positions of the desk without the books: these cannot be written, or not be compared.

    A list of positions is all it needs. The stops of what is still open remain at the broker.
    """

    def __init__(
        self,
        broker: Broker,
        magic: int,
        clock: Clock,
        heard: Callable[[OrderRequest, OrderResult | None], None] = lambda *_: None,
        begun: Mapping[int, datetime] | None = None,
    ) -> None:
        """`heard` gets every order right before it leaves, and once more with the broker's answer.

        `begun` says when somebody else has last tried to close a position, by its identifier.
        """
        self._broker, self._magic, self._clock, self._heard = broker, magic, clock, heard
        self._begun = begun or {}
        self._tried: dict[int, tuple[_Attempts, OrderResult]] = {}
        self._trouble: _Trouble | None = None
        self.empty = 0
        """How often in a row it has found nothing open."""

    def hurry(self) -> None:
        """As in `Executor`."""
        hedging = self._broker.hedging
        self._tried = {n: (a.hurried(hedging=hedging), answer) for n, (a, answer) in self._tried.items()}

    def tried(self, ticket: int) -> _Attempts | None:
        return self._tried[ticket][0] if ticket in self._tried else None

    def step(self) -> dict[int, str]:
        """Try every position whose turn it is. Returns those still open with the last answer to each."""
        online(self._broker)  # else the list is an old one or empty, and the next try would come late
        left = dict[int, str]()
        for position in self._broker.positions(to_close=True):
            if position.magic != self._magic:
                continue
            answer = self._try(position)
            if answer.outcome is not Outcome.FILLED:
                left[position.identifier] = f"{position.symbol} {position.volume:g}: {answer.message}"
        if not left:
            online(self._broker)
        self.empty = 0 if left else self.empty + 1
        return left

    def _try(self, position: Position) -> OrderResult:
        """Send the closing order if its turn has come. Returns the last answer."""
        ticket, hedging, now = position.identifier, self._broker.hedging, self._clock.now()
        before, answer = self._tried.get(ticket, (None, _BEGUN))
        if before is None and (last := self._begun.get(ticket)):
            before = _Attempts.of_others(last, hedging=hedging)
        if before is not None:
            before = before.seen(now)
            self._tried[ticket] = before, answer
            if not before.due(now):
                return answer
        request = _closing(f"p{ticket}", position, self._magic)
        self._heard(request, None)
        # whoever is stopped before the answer has an order that may be on its way
        self._tried[ticket] = _Attempts.after(before, _BEGUN, self._clock.now(), hedging=hedging), _BEGUN
        answer = _ask(self._broker.send, request)
        self._tried[ticket] = _Attempts.after(before, answer, self._clock.now(), hedging=hedging), answer
        self._heard(request, answer)
        return answer

    def mind(self, left: Collection[str], call: Callable[[str], None]) -> None:
        """Call the owner when positions do not close."""
        now = self._clock.now()
        self._trouble = (self._trouble or _Trouble(now, _SLOW)) if left else None
        if self._trouble is not None:
            text = f"pozycja nie jest jeszcze zamknieta{_BY_HAND}: {'; '.join(left)}"
            self._trouble.ring(now, lambda: call(text))


def riddle(request: OrderRequest, answer: OrderResult) -> str:
    """Why the desk has to stop until a person has read this answer, or an empty text."""
    if answer.outcome is not Outcome.UNKNOWN or answer.code < 0 or answer.code in _WAITING:
        return ""
    return f"nierozpoznana odpowiedz brokera na zlecenie {request.symbol}: {answer.message}"


def note(db: Database, action: str, request: OrderRequest, answer: OrderResult, now: datetime) -> None:
    """Every answer of the broker goes into the journal."""
    code, severity = answer.code, "info"
    if answer.outcome is Outcome.UNKNOWN:
        severity = "warning"
    elif answer.outcome is Outcome.REJECTED and code != _POSITION_CLOSED:
        wrong = action == "open" and code > 0 and code not in _MARKET
        severity = "critical" if wrong else "warning"
    payload = {
        "action": action,
        "intent": request.intent_id,
        "symbol": request.symbol,
        "outcome": answer.outcome.value,
        "code": code,
        "message": answer.message,
        "price": answer.price,
        "volume": answer.volume,
    }
    db.log(_ACTOR, "order", payload, now=now, ref=request.intent_id, severity=severity)


def _ask(call: Callable[[OrderRequest], OrderResult], request: OrderRequest) -> OrderResult:
    try:
        return call(request)
    except BrokerError as exc:  # by contract only for a senseless request, which has not left
        return OrderResult(Outcome.REJECTED, exc.code, str(exc))


def _opened_by(deal: Deal, sl: float, tp: float) -> Position:
    """The position that this deal has opened, with the stops of its order."""
    return Position(
        ticket=deal.position_id,
        identifier=deal.position_id,
        symbol=deal.symbol,
        side=deal.side,
        volume=deal.volume,
        price_open=deal.price,
        sl=sl,
        tp=tp,
        time_open=deal.time,
        magic=deal.magic,
        comment=deal.comment,
    )


def _closing(name: str, position: Position, magic: int) -> OrderRequest:
    return OrderRequest(
        intent_id=name,
        symbol=position.symbol,
        side=position.side.opposite,
        volume=position.volume,
        sl=0.0,
        tp=0.0,
        max_deviation_points=_ANY_PRICE,
        magic=magic,
        close_ticket=position.ticket,
    )


def _row(name: str, now: str, mode: Mode, signal: Signal, market: str, verdict: Verdict) -> dict[str, Any]:
    return {
        "id": name,
        "created": now,
        "updated": now,
        "mode": mode.value,
        "strategy_id": signal.strategy_id,
        "fingerprint": signal.fingerprint,
        "market": market,
        "symbol": signal.symbol,
        "side": int(signal.side),
        "signal_time": iso(signal.bar_close),
        "state": "PENDING",
        "volume": verdict.volume,
        "stop_distance": signal.stop_distance,
        "sl": verdict.sl,
        "tp": verdict.tp,
        "hold_until": iso(signal.hold_until),
        "risk_money": verdict.risk,
        "requested_price": verdict.price,
        "context": dumps(signal.context),
    }


def _holding(row: sqlite3.Row, position: Position | None) -> Holding:
    return Holding(
        id=row["id"],
        strategy_id=row["strategy_id"],
        market=row["market"],
        symbol=row["symbol"],
        side=Side(row["side"]),
        state=row["state"],
        opened=parse(row["fill_time"] or row["created"]),
        hold_until=parse(row["hold_until"]),
        stop_distance=row["stop_distance"],
        volume=row["fill_volume"] or row["volume"],
        risk=row["risk_money"],
        position=position,
    )


def _average(deals: Sequence[Deal]) -> float:
    """Price of several deals, weighted by their volume."""
    return sum(d.price * d.volume for d in deals) / sum(d.volume for d in deals)
