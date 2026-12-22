"""The memory of the risk manager: start of the day, highest equity, and halts that stay.

`desk.risk` decides on numbers; this module makes sure that the numbers survive a restart. A halt can
be lifted only by a person, with a reason, through `desk resume`.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from datetime import date, datetime

from desk.board import RiskView
from desk.clock import trading_day
from desk.domain import Mode
from desk.risk import Exposure, RiskLimits, RiskState, allowance
from desk.store.db import Database, insert, iso, log, parse


class RiskBook:
    def __init__(self, db: Database, limits: RiskLimits, mode: Mode) -> None:
        self._db, self._limits, self._mode = db, limits, mode
        self._balance = self._equity = 0.0
        self._written: datetime | None = None
        """Minute of the last write."""

    def update(
        self, balance: float, equity: float, now: datetime, *, exposures: Sequence[Exposure] = ()
    ) -> None:
        """Take in the account as it is now. Call often: the peak and the halts depend on it."""
        if not all(math.isfinite(x) and x > 0 for x in (balance, equity)):
            raise ValueError(f"niepoprawne saldo rachunku: {balance}, kapital {equity}")
        self._balance, self._equity = balance, equity
        day, minute = trading_day(now), now.replace(second=0, microsecond=0)
        if minute == self._written and not self._news(equity, day):
            return
        with self._db.write() as con:
            row = _row(con, self._mode)
            if row is None:
                first = {"mode": self._mode.value, "day": day.isoformat(), "day_start_equity": equity}
                insert(con, "risk_state", {**first, "high_water": equity, "updated": iso(now)})
            else:
                start = row["day_start_equity"]
                if day > date.fromisoformat(row["day"]):
                    start = equity
                else:
                    day = date.fromisoformat(row["day"])
                peak = max(row["high_water"], equity)
                con.execute(
                    "UPDATE risk_state SET day = ?, day_start_equity = ?, high_water = ?, updated = ?"
                    " WHERE mode = ?",
                    (day.isoformat(), start, peak, iso(now), self._mode.value),
                )
                fall = peak - equity
                if not row["halted"] and fall >= self._limits.drawdown * peak:
                    reason = f"obsuniecie {fall:.2f} od szczytu {peak:.2f}, limit {self._limits.drawdown:.1%}"
                    _halt(con, self._mode, reason, now)
            self._snapshot(con, minute, sum(max(e.risk, 0.0) for e in exposures))
        self._written = minute

    def _news(self, equity: float, day: date) -> bool:
        """Is there anything that cannot wait for the next minute? Every write waits for the disk."""
        row = self._db.one("SELECT * FROM risk_state WHERE mode = ?", (self._mode.value,))
        if row is None or day > date.fromisoformat(row["day"]) or equity > row["high_water"]:
            return True
        fall: float = row["high_water"] - equity
        return not row["halted"] and fall >= self._limits.drawdown * row["high_water"]

    def halt(self, reason: str, *, now: datetime) -> None:
        """Stop all new trades until a person has looked at it. The first reason is kept."""
        with self._db.write() as con:
            row = _row(con, self._mode)
            if row is not None and not row["halted"]:
                _halt(con, self._mode, reason, now)

    def state(self, exposures: Sequence[Exposure]) -> RiskState:
        row = self._db.one("SELECT * FROM risk_state WHERE mode = ?", (self._mode.value,))
        if row is None:
            raise ValueError("stan rachunku nie byl jeszcze odczytany")
        return RiskState(
            balance=self._balance,
            equity=self._equity,
            day_start=row["day_start_equity"],
            peak=row["high_water"],
            halted=row["halted"],
            exposures=tuple(exposures),
            trades_today=self._trades(date.fromisoformat(row["day"])),
        )

    def day_is_over(self, now: datetime) -> str:
        """Why everything must be closed for today, or an empty text."""
        row = self._db.one("SELECT * FROM risk_state WHERE mode = ?", (self._mode.value,))
        if row is None or date.fromisoformat(row["day"]) != trading_day(now):
            return ""
        loss = row["day_start_equity"] - self._equity
        limit = self._limits.daily_loss * row["day_start_equity"]
        return f"strata dnia {loss:.2f} przekroczyla dzienny limit {limit:.2f}" if loss >= limit else ""

    def view(self, exposures: Sequence[Exposure]) -> RiskView:
        s, limits = self.state(exposures), self._limits
        open_risk = sum(max(e.risk, 0.0) for e in exposures)
        worst = s.balance - open_risk
        return RiskView(
            halted=s.halted,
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
        )

    def _trades(self, day: date) -> int:
        """Orders of the trading day that reached the market, or may have."""
        rows = self._db.query(
            "SELECT signal_time FROM intents WHERE mode = ? AND state NOT IN ('REJECTED', 'ABANDONED')"
            " ORDER BY signal_time DESC LIMIT 200",
            (self._mode.value,),
        )
        return sum(trading_day(parse(r["signal_time"])) == day for r in rows)

    def _snapshot(self, con: sqlite3.Connection, minute: datetime, open_risk: float) -> None:
        con.execute(
            "INSERT OR IGNORE INTO equity(mode, ts, balance, equity, open_risk) VALUES (?, ?, ?, ?, ?)",
            (
                self._mode.value,
                iso(minute),
                self._balance,
                self._equity,
                open_risk,
            ),
        )


def resume(db: Database, mode: Mode, *, actor: str, now: datetime, reason: str) -> None:
    """Lift a halt. The drawdown is then counted anew from the present equity."""
    if not reason.strip():
        raise ValueError("podaj powod wznowienia")
    with db.write() as con:
        row = _row(con, mode)
        if row is None or not row["halted"]:
            raise ValueError("nie ma blokady do zdjecia")
        # zero is below any equity, so the next look at the account sets the new peak
        con.execute(
            "UPDATE risk_state SET halted = '', high_water = 0, updated = ? WHERE mode = ?",
            (iso(now), mode.value),
        )
        payload = {"halted": "", "was": row["halted"], "reason": reason}
        log(con, actor, "risk", payload, now=now, ref=mode.value, severity="warning")


def _row(con: sqlite3.Connection, mode: Mode) -> sqlite3.Row | None:
    row: sqlite3.Row | None = con.execute("SELECT * FROM risk_state WHERE mode = ?", (mode.value,)).fetchone()
    return row


def _halt(con: sqlite3.Connection, mode: Mode, reason: str, now: datetime) -> None:
    con.execute(
        "UPDATE risk_state SET halted = ?, updated = ? WHERE mode = ?", (reason, iso(now), mode.value)
    )
    payload = {"halted": reason, "message": f"handel zatrzymany: {reason}"}
    log(con, "ryzyko", "risk", payload, now=now, ref=mode.value, severity="critical")
