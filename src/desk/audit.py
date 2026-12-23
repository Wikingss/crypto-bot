"""The Performance Auditor: does a strategy earn on the account what the lab has seen?

Plain arithmetic, once a day and without any model. It can only take a strategy away. A person brings it
back, and then the counting starts again.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from desk import performance, registry
from desk.clock import trading_day
from desk.domain import Mode
from desk.lab.report import Score, Trial
from desk.store.db import Database

#: Fewer trades prove nothing, whatever their result.
FEWEST = 20
#: Standard deviations below the promise that are no longer put down to luck. One look at an honest
#: strategy is wrong in 0.6% of cases, daily looks over a quarter in 0.1% to 5%, as measured on quarters
#: drawn from the study's own trades.
SURE = 2.5
#: Smallest scatter of one trade that is believed, in R, whatever the study has seen.
_SCATTER = 0.8
#: What the owner hears about a broker that takes far more than the lab has reckoned with.
_DEAR: dict[performance.Dear, str] = {
    "all": "koszty sa {times:.1f} raza wieksze niz w badaniu (srednio z ostatnich {trades} transakcji),"
    " a z takimi badane strategie glownie traca",
    "spread": "spread jest {times:.1f} raza wiekszy niz w badaniu (srednio z ostatnich {trades}"
    " transakcji), a na prawdziwym rachunku dojdzie do niego poslizg",
}


@dataclass(frozen=True, slots=True)
class Review:
    """Trades since the strategy was last let in, in units of the planned risk."""

    strategy_id: str
    trades: int
    total_r: float
    expected_r: float
    """What so many trades would have earned in the lab, in its latest period."""
    limit_r: float
    """A result below this is not explained by bad luck."""

    @property
    def failed(self) -> bool:
        return self.trades >= FEWEST and self.total_r < self.limit_r


def review(db: Database, mode: Mode) -> list[Review]:
    """Compare every strategy of the register with what the lab has promised."""
    return [
        _judge(name, promise, _trades(db, mode, name))
        for name in (e.id for e in registry.entries(db))
        if (promise := _promise(db, name)) is not None
    ]


def enforce(db: Database, mode: Mode, now: datetime) -> None:
    """Suspend what has failed, and mention a broker that costs more than the lab has assumed."""
    active = {e.id for e in registry.entries(db) if e.status != "SUSPENDED"}
    for found in review(db, mode):
        name = found.strategy_id
        if found.failed and name in active:
            reason = (
                f"wynik {found.total_r:+.1f} R po {found.trades} transakcjach; badanie zapowiadalo"
                f" {found.expected_r:+.1f} R, a pechem da sie wytlumaczyc najwyzej {found.limit_r:+.1f} R"
            )
            registry.suspend(db, name, actor="audytor", now=now, reason=reason)
    costs = performance.costs(db, mode, trading_day(now), performance.WINDOWS[0])
    ref = f"phone:costs:{mode}:{now:%Y-%m}"
    if costs and costs.dear and not db.events(kind="strategy", ref=ref, limit=1):
        text = (
            f"{_DEAR[costs.dear].format(times=costs.times, trades=costs.trades)}: poszukaj tanszego"
            " brokera, szczegoly w desk report"
        )
        db.log("audytor", "strategy", {"message": text}, now=now, ref=ref, severity="warning")


def _promise(db: Database, name: str) -> Score | None:
    """The latest period of the study in force: the sealed years, where they have been opened."""
    row = db.one(
        "SELECT t.metrics FROM strategies s JOIN trials t ON t.run_id = json_extract(s.evidence, '$.run')"
        " WHERE s.id = ? AND json_extract(t.metrics, '$.id') = s.id",
        (name,),
    )
    if row is None:
        return None
    trial = Trial.model_validate_json(row["metrics"])
    return trial.holdout or trial.research


def _trades(db: Database, mode: Mode, name: str) -> list[sqlite3.Row]:
    """Trades of the present code since the strategy was last let in."""
    since = db.one(
        "SELECT MAX(ts) AS ts FROM events WHERE kind = 'strategy' AND ref = ?"
        " AND json_extract(payload, '$.status') IN ('APPROVED', 'EXPERIMENT')",
        (name,),
    )
    return db.query(
        "SELECT i.* FROM intents i JOIN strategies s ON s.id = i.strategy_id"
        " WHERE i.strategy_id = ? AND i.mode = ? AND i.state = 'CLOSED' AND i.created >= ?"
        " AND i.fingerprint = s.fingerprint"
        " ORDER BY i.close_time",
        (name, mode.value, (since and since["ts"]) or ""),
    )


def _judge(name: str, promise: Score, trades: list[sqlite3.Row]) -> Review:
    results = np.array([t["r_multiple"] for t in trades], dtype=np.float64)
    n = results.size
    # The scatter of the study, not of these few trades: small losses in a row look like certainty, and
    # one huge loss would widen the very limit that has to catch it.
    scatter = max(promise.std_r, _SCATTER)
    expected = n * promise.mean_r
    return Review(
        strategy_id=name,
        trades=n,
        total_r=float(results.sum()),
        expected_r=expected,
        limit_r=expected - SURE * scatter * n**0.5,
    )
