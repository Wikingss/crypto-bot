"""The memory of the risk manager: start of the day, highest equity, and halts that stay.

`desk.risk` decides on numbers; this module makes sure that the numbers survive a restart, a clock that
jumps and money that comes from outside. A day that was lost stays lost until the next one. A halt can be
lifted only by a person, with a reason, through `desk resume`.
"""

from __future__ import annotations

import math
import sqlite3
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from desk.board import RiskView
from desk.clock import trading_day
from desk.domain import Mode
from desk.risk import EASE_FROM, Exposure, RiskLimits, RiskState, allowance
from desk.store.db import Database, insert, iso, log, parse

type _Ask = Callable[[str, Sequence[Any]], sqlite3.Row | None]

#: The terminal shows a new balance and the end of the trade behind it one after the other. Only when the
#: books agree with the broker this long after new money, it counts as paid in.
_CALM = timedelta(minutes=1)
#: Money that nobody has explained hides a loss this long at most, also while the books are in doubt.
_HIDES = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class _Look:
    """The account at one moment."""

    account: str
    day: str
    balance: float
    equity: float
    paid_in: float
    """The balance without the results of the desk's own trades."""
    certain: bool
    """`paid_in` is not off by a trade that has just ended, and that the books or the balance lack yet."""
    stood: float
    """The least money that nobody could explain at any moment of the last `_HIDES`."""
    flat: bool
    """Nothing is open, so `paid_in` does not lack costs that the broker has taken at an entry."""


@dataclass(frozen=True, slots=True)
class _Memory:
    """The row of `risk_state`, with the one of `risk_days` for its day."""

    account: str
    beyond: float
    """Money on the account that is not the desk's. Counted once: whatever happens later is the desk's."""
    day: str
    start: float
    over: str
    high_water: float
    paid_in: float
    halted: str
    fallen: int
    """The halt is about the drawdown: whoever lifts it accepts the loss."""
    eased: int = 0
    """The owner has heard that a trade may risk only a part of the usual amount."""


@dataclass(frozen=True, slots=True)
class _News:
    message: str
    ref: str = ""
    severity: str = "info"
    halted: str = ""


class RiskBook:
    def __init__(self, db: Database, limits: RiskLimits, mode: Mode) -> None:
        self._db, self._limits, self._mode = db, limits, mode
        self._balance = self._equity = 0.0
        self.beyond = 0.0
        """Money on the account that the desk leaves alone, because it plays with `RiskLimits.capital`."""
        self._paid_in: float | None = None
        """As it was at the last look."""
        self._since = datetime.min.replace(tzinfo=UTC)
        """It has been like that from here on, and the books have agreed with the broker all the time."""
        self._strange: deque[tuple[datetime, float]] = deque()
        """Money that nobody can explain, and since when it has been so much. The first one may be old."""
        self._written: datetime | None = None
        """Minute of the last write."""

    def update(
        self,
        balance: float,
        equity: float,
        now: datetime,
        *,
        account: str = "",
        exposures: Sequence[Exposure] = (),
        settled: datetime | None = None,
    ) -> None:
        """Take in the account as it is now. Call often: the peak and the halts depend on it.

        `settled` is when the books were last compared with the broker, or None when they did not agree.
        Money that no trade has earned counts as paid in when they agree `_CALM` after it has come, and the
        limits then start from the larger account. Until then it is no profit either, and after `_HIDES` no
        loss is weighed against it any more. Money that is missing counts as lost.
        """
        if not all(math.isfinite(x) and x > 0 for x in (balance, equity)):
            raise ValueError(f"niepoprawne saldo rachunku: {balance}, kapital {equity}")
        paid_in = untraded(self._db, self._mode, balance)
        if settled is not None and settled > now:
            settled = None  # by a clock that was fast
        if paid_in != self._paid_in or now < self._since or settled is None:
            self._paid_in, self._since = paid_in, now
        certain = settled is not None and settled - self._since >= _CALM
        name, day = _name(account, self._limits), trading_day(now).isoformat()
        minute, old = now.replace(second=0, microsecond=0), self._recall(self._db.one)
        explained = old.paid_in if old is not None and old.account == name else paid_in
        stood = self._stood(max(paid_in - explained, 0.0), now)
        look = _Look(name, day, balance, equity, paid_in, certain, stood, flat=not exposures)
        memory, _ = self._next(old, None, look)
        if minute != self._written or memory != old:  # every write waits for the disk
            with self._db.write() as con:
                old = self._recall(lambda sql, args: con.execute(sql, args).fetchone())
                known = con.execute(
                    "SELECT * FROM risk_days WHERE mode = ? AND day = ?", (self._mode.value, look.day)
                ).fetchone()
                memory, news = self._next(old, known, look)
                self._keep(con, memory, now)
                for item in news:
                    _tell(con, item, now)
                open_risk, beyond = sum(max(e.risk, 0.0) for e in exposures), memory.beyond
                con.execute(
                    "INSERT OR IGNORE INTO equity(mode, ts, balance, equity, open_risk)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (self._mode.value, iso(minute), balance - beyond, equity - beyond, open_risk),
                )
            self._written = minute
        self.beyond = memory.beyond
        strange = max(paid_in - memory.paid_in, 0.0)  # nobody knows yet where it comes from
        self._balance, self._equity = balance - self.beyond - strange, equity - self.beyond - strange

    def _stood(self, strange: float, now: datetime) -> float:
        """How much of the money that nobody can explain has been there for all of `_HIDES`.

        A trade that ends changes the sum for a moment, because the balance has its result before the books.
        """
        amounts = self._strange
        if amounts and now < amounts[-1][0]:  # the clock was fast
            amounts.clear()
        if not amounts or amounts[-1][1] != strange:
            amounts.append((now, strange))
        while len(amounts) > 1 and now - amounts[1][0] >= _HIDES:
            amounts.popleft()
        return min(amount for _, amount in amounts) if now - amounts[0][0] >= _HIDES else 0.0

    def _next(
        self, old: _Memory | None, known: sqlite3.Row | None, look: _Look
    ) -> tuple[_Memory, list[_News]]:
        """What to remember after this look, and what to tell. `known` is what was noted about its day."""
        gone = old is not None and _begins_anew(old.high_water, old.beyond, look.equity)
        if old is not None and old.account == look.account and not gone:
            beyond = old.beyond
        else:
            beyond = max(round(look.balance - (self._limits.capital or look.balance), 2), 0.0)
        equity, news = look.equity - beyond, list[_News]()
        if old is None:
            return _Memory(look.account, beyond, look.day, equity, "", equity, look.paid_in, "", 0), news
        if old.account != look.account or gone:  # its own money counts, but what is stopped stays so
            old = replace(old, start=equity, high_water=equity, paid_in=look.paid_in)
            text = f"inny rachunek albo inna jego czesc niz dotad, limity licza sie od {equity:.2f}"
            news.append(_News(text, f"part:{self._mode.value}"))

        extra = look.paid_in - old.paid_in
        clear = look.certain and (extra > 0 or look.flat)
        gift, strange = (max(extra, 0.0), 0.0) if clear else (0.0, max(extra, 0.0))
        if gift:
            news.append(
                _News(f"na rachunku przybylo {gift:.2f} spoza transakcji, limity licza sie z ta kwota")
            )

        day = old.day if strange else look.day  # a new one begins when it is clear whose money it is
        if day == old.day:
            start, over = old.start + gift, old.over
        elif known is None:
            start, over = equity, ""
        else:  # the clock was wrong for a while, and this day had begun before
            start, over = max(known["start"], equity), known["over"]
        sure = equity - min(strange, look.stood)
        loss, limit = start - sure, self._limits.daily_loss * start
        if not over and loss >= limit > 0:  # of a part that is gone nothing can be lost
            over = f"strata dnia {loss:.2f} przekroczyla dzienny limit {limit:.2f}"
            ref = f"phone:day:{self._mode.value}:{day}"
            news.append(_News(f"{over}, dzis nic juz nie otworze", ref, "warning"))

        peak, halted, fallen = max(old.high_water + gift, equity - strange), old.halted, old.fallen
        fall = peak - sure
        if not fallen and fall >= self._limits.drawdown * peak:
            reason = f"obsuniecie {fall:.2f} od szczytu {peak:.2f}, limit {self._limits.drawdown:.1%}"
            halted, fallen = f"{halted}; {reason}" if halted else reason, 1
            news.append(self._halting(reason))
        half = EASE_FROM * self._limits.drawdown * peak
        # it goes up and down around the border, and unexplained money hides the loss for a minute
        eased = old.eased if peak - equity + strange > half / 2 else 0
        if not eased and not halted and fall >= half:
            text = f"obsuniecie {fall:.2f} od szczytu {peak:.2f}: transakcja ryzykuje teraz o polowe mniej"
            text += ". Na malym rachunku miesci sie wtedy niewiele transakcji"
            news.append(_News(text, f"phone:eased:{self._mode.value}", "warning"))
            eased = 1
        paid_in = look.paid_in if clear else old.paid_in
        return _Memory(look.account, beyond, day, start, over, peak, paid_in, halted, fallen, eased), news

    def halt(self, reason: str, *, now: datetime, fallen: bool = False) -> None:
        """Stop all new trades until a person has looked at it. The first reason is kept.

        `fallen` marks a halt because of the drawdown.
        """
        with self._db.write() as con:
            changed = con.execute(
                "UPDATE risk_state SET halted = ?, fallen = ?, updated = ? WHERE mode = ? AND halted = ''",
                (reason, int(fallen), iso(now), self._mode.value),
            )
            if changed.rowcount:
                _tell(con, self._halting(reason), now)

    def _halting(self, reason: str) -> _News:
        return _News(f"handel zatrzymany: {reason}", self._mode.value, "critical", reason)

    def state(self, exposures: Sequence[Exposure]) -> RiskState:
        memory = self._recall(self._db.one)
        if memory is None:
            raise ValueError("stan rachunku nie byl jeszcze odczytany")
        return RiskState(
            balance=self._balance,
            equity=self._equity,
            day_start=memory.start,
            peak=memory.high_water,
            halted=memory.halted,
            over=memory.over,
            exposures=tuple(exposures),
            trades_today=self._trades(date.fromisoformat(memory.day)),
        )

    def view(self, exposures: Sequence[Exposure]) -> RiskView:
        s, limits = self.state(exposures), self._limits
        open_risk = sum(max(e.risk, 0.0) for e in exposures)
        worst = s.balance - open_risk
        return RiskView(
            halted=s.halted,
            over=s.over,
            per_trade=allowance(s, limits),
            open_risk=open_risk,
            open_limit=limits.open_total * min(s.balance, s.equity),
            day_start=s.day_start,
            day_worst=s.day_start - worst,
            day_limit=limits.daily_loss * s.day_start,
            peak=s.peak,
            drawdown_worst=s.peak - worst,
            drawdown_limit=limits.drawdown * s.peak,
            trades_today=s.trades_today,
            trades_limit=limits.trades_per_day,
            positions=len(exposures),
            positions_limit=limits.positions,
            risky=limits.risky,
        )

    def _trades(self, day: date) -> int:
        """Orders of the trading day that reached the market, or may have."""
        rows = self._db.query(
            "SELECT signal_time FROM intents WHERE mode = ? AND state NOT IN ('REJECTED', 'ABANDONED')"
            " ORDER BY signal_time DESC LIMIT 200",
            (self._mode.value,),
        )
        return sum(trading_day(parse(r["signal_time"])) == day for r in rows)

    def _recall(self, ask: _Ask) -> _Memory | None:
        row = ask(
            "SELECT s.account, s.beyond, s.day, COALESCE(d.start, s.high_water) AS start,"
            " COALESCE(d.over, '') AS over, s.high_water, s.paid_in, s.halted, s.fallen, s.eased"
            " FROM risk_state s LEFT JOIN risk_days d ON d.mode = s.mode AND d.day = s.day WHERE s.mode = ?",
            (self._mode.value,),
        )
        return _Memory(*row) if row else None

    def _keep(self, con: sqlite3.Connection, memory: _Memory, now: datetime) -> None:
        state = asdict(memory) | {"mode": self._mode.value, "updated": iso(now)}
        day = {name: state[name] for name in ("mode", "day")} | {k: state.pop(k) for k in ("start", "over")}
        con.execute("DELETE FROM risk_state WHERE mode = ?", (self._mode.value,))
        insert(con, "risk_state", state)
        con.execute("DELETE FROM risk_days WHERE mode = ? AND day = ?", (self._mode.value, memory.day))
        insert(con, "risk_days", day)


def resume(db: Database, mode: Mode, *, actor: str, now: datetime, reason: str) -> float:
    """Lift a halt and return the peak from which the drawdown counts.

    After a halt for the drawdown that is zero: it is counted anew from the present equity.
    """
    if not reason.strip():
        raise ValueError("podaj powod wznowienia")
    with db.write() as con:
        row = con.execute("SELECT * FROM risk_state WHERE mode = ?", (mode.value,)).fetchone()
        if row is None or not row["halted"]:
            raise ValueError("nie ma blokady do zdjecia")
        # zero is below any equity, so the next look at the account sets the new peak
        peak = 0.0 if row["fallen"] else row["high_water"]
        con.execute(
            "UPDATE risk_state SET halted = '', fallen = 0, high_water = ?, updated = ? WHERE mode = ?",
            (peak, iso(now), mode.value),
        )
        payload = {"halted": "", "was": row["halted"], "reason": reason}
        log(con, actor, "risk", payload, now=now, ref=mode.value, severity="warning")
    return peak


def _tell(con: sqlite3.Connection, news: _News, now: datetime) -> None:
    payload = {"message": news.message} | ({"halted": news.halted} if news.halted else {})
    log(con, "ryzyko", "risk", payload, now=now, ref=news.ref, severity=news.severity)


def untraded(db: Database, mode: Mode, balance: float) -> float:
    """The balance without what the desk's own trades have brought. Only paying in or out changes it."""
    [trades] = db.query("SELECT TOTAL(net) AS net FROM intents WHERE mode = ?", (mode.value,))
    left: float = balance - trades["net"]
    return round(left, 2)  # so that only money can make a difference


def seen(db: Database, mode: Mode, limits: RiskLimits, account: str, equity: float) -> sqlite3.Row | None:
    """What is remembered of this account and this part of it. None when the next look begins anew."""
    names = (mode.value, _name(account, limits))
    row = db.one("SELECT * FROM risk_state WHERE mode = ? AND account = ?", names)
    return None if row and _begins_anew(row["high_water"], row["beyond"], equity) else row


def _name(account: str, limits: RiskLimits) -> str:
    """Another part of the same account is remembered on its own."""
    return account if limits.capital is None else f"{account}, {limits.capital:.2f}"


def _begins_anew(high_water: float, beyond: float, equity: float) -> bool:
    """Nothing is left of the desk's part, and by lifting the halt somebody has decided to go on."""
    return not high_water and equity <= beyond
