"""The notice board between processes: signs of life, and the latest views posted by the trader.

The trader is the only process that talks to the account. Everybody else (panel, supervisor, agents)
reads what it posted, together with the time, and must treat an old row as old.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict

from desk.store.db import Database, iso, parse

#: Longest silence after which a process still counts as alive.
SILENCE = {
    "trader": timedelta(seconds=60),
    "collector": timedelta(minutes=5),
    "agents": timedelta(minutes=5),
    "api": timedelta(minutes=2),
    "supervisor": timedelta(minutes=2),
}
#: A process that waits for an outside answer (an order takes up to three minutes) says so first.
BUSY = timedelta(seconds=300)
STATUSES = ("ok", "busy", "degraded", "error")
#: Mark of the journal entry with which the trader asks the supervisor to start the terminal anew.
MUTE = "mute"
#: Mark of the last words of a trader that has closed trades (`trades`) without the books.
CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Beat:
    process: str
    time: datetime
    pid: int
    status: str
    detail: str

    def alive(self, now: datetime) -> bool:
        limit = SILENCE[self.process]
        return now - self.time <= (max(limit, BUSY) if self.status == "busy" else limit)


def beat(
    db: Database, process: str, now: datetime, *, status: str = "ok", detail: str = "", pid: int = 0
) -> None:
    if process not in SILENCE:
        raise ValueError(f"nieznany proces: {process}")
    if status not in STATUSES:
        raise ValueError(f"nieznany status: {status}")
    with db.write() as con:
        con.execute(
            "INSERT INTO heartbeats(process, ts, pid, status, detail) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(process) DO UPDATE SET"
            " ts = excluded.ts, pid = excluded.pid, status = excluded.status, detail = excluded.detail",
            (process, iso(now), pid, status, detail),
        )


def closed(db: Database) -> set[str]:
    """Trades that are closed at the broker, by the last note of a trader. The books may not know it yet."""
    last = db.events(ref=CLOSED, limit=1)
    return set(last[0].payload["trades"]) if last else set()


def beats(db: Database) -> dict[str, Beat]:
    rows = db.query("SELECT * FROM heartbeats ORDER BY process")
    return {
        r["process"]: Beat(r["process"], parse(r["ts"]), r["pid"], r["status"], r["detail"]) for r in rows
    }


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AccountView(_View):
    source: Literal["mt5", "paper", "replay"]
    """`paper` is the simulated account of DRY_RUN on live quotes, `replay` runs on old quotes. Neither
    may ever be shown as the broker's account."""
    server: str
    login: str
    """Masked, last digits only."""
    currency: str
    balance: float
    equity: float
    margin_free: float
    beyond: float
    """What else is on the account. The desk leaves it alone, and it is not in the numbers above."""
    is_demo: bool
    hedging: bool


class TerminalView(_View):
    connected: bool
    trade_allowed: bool
    build: int
    ping_ms: float


class PositionView(_View):
    intent_id: str
    strategy_id: str
    market: str
    symbol: str
    side: int
    volume: float
    entry: float
    sl: float
    tp: float
    price: float | None
    """At which it could be closed now; None without a quote."""
    profit: float
    r: float
    risk: float
    opened: datetime
    hold_until: datetime


class PositionsView(_View):
    rows: list[PositionView]


class RiskView(_View):
    """Every limit in money next to its present use, for the worst case of all stops being hit."""

    halted: str
    over: str
    """Why nothing opens any more today; it ends with the trading day."""
    per_trade: float
    open_risk: float
    open_limit: float
    day_start: float
    day_worst: float
    """Loss of the day if every open stop were hit; negative when the day is safely positive."""
    day_limit: float
    peak: float
    drawdown_worst: float
    drawdown_limit: float
    trades_today: int
    trades_limit: int
    positions: int
    positions_limit: int
    risky: bool = False
    """The mode in which the whole account is at stake."""


class SymbolView(_View):
    market: str
    symbol: str
    bid: float
    ask: float
    quote_time: datetime | None
    spread: float
    usual_spread: float | None
    state: str
    """Empty when the instrument can be traded now, otherwise the reason why not."""
    next_release: datetime | None


class SymbolsView(_View):
    rows: list[SymbolView]


class GateView(_View):
    """Conditions that hold for every order at this moment, independent of any signal."""

    mode: Literal["DRY_RUN", "DEMO"]
    open: bool
    blocked_by: list[str]
    """Reasons in words, ready to be shown."""


class SettingsView(_View):
    """With what the trader works until it is started anew, whatever its settings file says by now."""

    account: str
    """`switches.mark` of the broker's account."""


@dataclass(frozen=True, slots=True)
class Posted[T]:
    value: T
    time: datetime


def post(db: Database, view: _View, now: datetime) -> None:
    post_all(db, (view,), now)


def post_all(db: Database, views: Iterable[_View], now: datetime) -> None:
    """Views of the same moment, written together: a reader sees all of them or none."""
    with db.write() as con:
        con.executemany(
            "INSERT INTO board(name, ts, payload) VALUES (?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET ts = excluded.ts, payload = excluded.payload",
            [(type(view).__name__, iso(now), view.model_dump_json()) for view in views],
        )


def read[V: _View](db: Database, view: type[V]) -> Posted[V] | None:
    row = db.one("SELECT ts, payload FROM board WHERE name = ?", (view.__name__,))
    return None if row is None else Posted(view.model_validate_json(row["payload"]), parse(row["ts"]))
