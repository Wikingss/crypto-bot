"""Results of the desk, computed from its own journal and never estimated.

The yardstick is the average net result per session over the last 20 and 60 sessions. Sessions
without a trade count as zero: a desk that rarely trades must not look better than it is.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, get_args

import numpy as np

from desk.clock import NEW_YORK, ROLLOVER, is_session, trading_day
from desk.domain import Mode
from desk.lab.simulate import FillModel
from desk.lab.stats import max_drawdown, profit_factor
from desk.markets import MARKETS
from desk.store.db import Database, iso, parse

#: Sessions of the two yardsticks.
WINDOWS = (20, 60)
#: What the study pays on top of the spread.
_STUDY = FillModel()
#: Costs so many times those of the study are worth a word, once a few trades have shown them. With the
#: spreads of 2024-2026 no month came to that; with those costs most of the strategies only lose.
_DEAR, _SOME = 1.5, 5
Dear = Literal["all", "spread"]


@dataclass(frozen=True, slots=True)
class Result:
    """One closed trade."""

    strategy_id: str
    net: float
    r: float


@dataclass(frozen=True, slots=True)
class Day:
    day: date
    results: tuple[Result, ...] = ()

    @property
    def net(self) -> float:
        return sum(r.net for r in self.results)

    @property
    def trades(self) -> int:
        return len(self.results)


@dataclass(frozen=True, slots=True)
class Metrics:
    """`None` means "cannot be known yet", which is not the same as zero."""

    sessions: int
    trades: int
    net: float
    daily_mean: float | None
    win_rate: float | None
    profit_factor: float | None
    expectancy: float | None
    expectancy_r: float | None
    max_drawdown: float
    """Deepest fall of the running result from one session to a later one, in money."""
    best_day: float | None
    worst_day: float | None


def sessions(first: date, last: date) -> list[date]:
    span = (last - first).days + 1
    return [d for d in (first + timedelta(days=i) for i in range(span)) if is_session(d)]


def days(db: Database, mode: Mode, last: date, count: int) -> list[Day]:
    """The last `count` sessions up to and including `last`, but none before the desk was started."""
    row = db.one("SELECT MIN(ts) AS ts FROM equity WHERE mode = ?", (mode.value,))
    if row is None or row["ts"] is None:
        return []
    since = trading_day(parse(row["ts"]))
    known = sessions(since, last)
    if not (wanted := known[-count:]):
        return []
    if len(known) > count:
        since = known[-count - 1] + timedelta(days=1)
    found: dict[date, list[Result]] = {d: [] for d in wanted}
    rows = db.query(
        "SELECT close_time, strategy_id, net, r_multiple FROM intents"
        " WHERE mode = ? AND state = 'CLOSED' AND close_time >= ? AND close_time < ? ORDER BY close_time",
        (mode.value, iso(opening(since)), iso(opening(wanted[-1] + timedelta(days=1)))),
    )
    for r in rows:
        day = trading_day(parse(r["close_time"]))
        # a result on a holiday is moved to the next session, never dropped
        day = next((d for d in wanted if d >= day), wanted[-1])
        found[day].append(Result(r["strategy_id"], r["net"], r["r_multiple"]))
    return [Day(d, tuple(found[d])) for d in wanted]


def opening(day: date) -> datetime:
    """A trading day begins on the evening before."""
    return datetime.combine(day - timedelta(days=1), ROLLOVER, NEW_YORK).astimezone(UTC)


def metrics(period: Sequence[Day]) -> Metrics:
    results = [r for d in period for r in d.results]
    daily = np.array([d.net for d in period], dtype=np.float64)
    net = np.array([r.net for r in results], dtype=np.float64)
    known = bool(results)
    return Metrics(
        sessions=len(period),
        trades=len(results),
        net=float(net.sum()),
        daily_mean=float(daily.mean()) if period else None,
        win_rate=float((net > 0).mean()) if known else None,
        profit_factor=profit_factor(net) if known and (net < 0).any() else None,
        expectancy=float(net.mean()) if known else None,
        expectancy_r=float(np.mean([r.r for r in results])) if known else None,
        max_drawdown=max_drawdown(daily) if period else 0.0,
        best_day=float(daily.max()) if period else None,
        worst_day=float(daily.min()) if period else None,
    )


@dataclass(frozen=True, slots=True)
class Costs:
    """What an average trade has cost in money, and what the study reckons with for the same trades."""

    trades: int
    spread: float
    rest: float
    """Slippage at the entry and at the stop, and commission. Demo accounts usually fill without slippage."""
    studied_spread: float
    studied_rest: float

    @property
    def dear(self) -> Dear | None:
        """What is far dearer than in the study: everything together, or if not that, the spread alone.

        On a demo account without slippage the sum makes a broker with a wide spread look cheap.
        """
        if self.trades < _SOME:
            return None
        return next((what for what in get_args(Dear) if self._ratio(what) > _DEAR), None)

    @property
    def times(self) -> float:
        """How many times dearer it is."""
        return self._ratio(self.dear or "all")

    def _ratio(self, what: Dear) -> float:
        if what == "spread":
            return self.spread / self.studied_spread
        return (self.spread + self.rest) / (self.studied_spread + self.studied_rest)


def costs(db: Database, mode: Mode, last: date, count: int) -> Costs | None:
    """Costs of the trades closed in the last `count` sessions; None when there is nothing to compare.

    The trader leaves two numbers with every trade: the spread of the broker at the decision, and the one
    that the study paid in this market at this hour. An exit in time at a worse price is not seen here.
    """
    first = sessions(last - timedelta(days=2 * count + 10), last)[-count:][0]
    rows = db.query(
        "SELECT *, json_extract(context, '$.quote_spread') AS paid,"
        " json_extract(context, '$.study_spread') AS studied FROM intents"
        " WHERE mode = ? AND state = 'CLOSED' AND close_time >= ? AND close_time < ?"
        " AND studied > 0",
        (mode.value, iso(opening(first)), iso(opening(last + timedelta(days=1)))),
    )
    if not rows:
        return None
    paid, rest, studied, studied_rest = np.mean([_costs(r) for r in rows], axis=0).tolist()
    return Costs(len(rows), paid, rest, studied, studied_rest)


def _costs(trade: sqlite3.Row) -> tuple[float, float, float, float]:
    # so much money when the price moves by one
    value, side = trade["risk_money"] / trade["stop_distance"], trade["side"]
    slipped = side * (trade["fill_price"] - trade["requested_price"])
    expected = _STUDY.entry_slippage * trade["studied"]
    if trade["exit_reason"] == "STOP":
        slipped += side * (trade["sl"] - trade["close_price"])
        expected += _STUDY.stop_slippage * trade["studied"]
    expected += MARKETS[trade["market"]].commission_bp / 1e4 * trade["requested_price"]
    return (
        trade["paid"] * value,
        slipped * value - trade["costs"],
        trade["studied"] * value,
        expected * value,
    )
