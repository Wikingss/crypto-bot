"""Strategies that want exactly what a test needs, and a published study that lets them run."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import ClassVar

import numpy as np

from desk.lab import report as lab
from desk.lab import stops
from desk.lab.universe import Trial, Unit
from desk.lab.verdict import judge
from desk.markets import MARKETS, Group
from desk.quant.strategies.common import make_plan, until
from desk.quant.strategy import Plan, Strategy, code_fingerprint
from desk.registry import Entry


@dataclass(frozen=True)
class Wish(Strategy):
    """Wants the same thing after every bar. Hours are those of New York."""

    family: ClassVar[str] = "wish"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15

    side: int = 1
    """9 stands for a mistake in the strategy."""
    target: float = 0.0
    leave: str = ""
    """Asks everybody to leave after the bar that ends at this hour."""
    memory: int = 10
    at: str = ""
    """Wants something only after the bars that end at these hours, separated by spaces."""
    hold: str = "16:00"
    stop: float = 5.0

    @property
    def history_days(self) -> int:
        return self.memory

    def decide(self, bars) -> Plan:
        if self.side == 9:
            raise ZeroDivisionError("a mistake in a strategy")
        never = np.zeros(len(bars), dtype=bool)
        want = np.isin(bars.ny_minute, [_minute(h) for h in self.at.split()]) if self.at else ~never
        out = bars.ny_minute == _minute(self.leave) if self.leave else never
        return make_plan(
            bars,
            long=want if self.side > 0 else never,
            short=want if self.side < 0 else never,
            stop=np.full(len(bars), self.stop),
            hold_until=until(bars, _minute(self.hold)),
            target=np.full(len(bars), self.target or np.nan),
            exit_long=out,
            exit_short=out,
        )


@dataclass(frozen=True)
class Coin(Strategy):
    """Decides by lot, but always the same for the same bar, and leaves in every possible way."""

    family: ClassVar[str] = "coin"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15

    @property
    def history_days(self) -> int:
        return 10

    def decide(self, bars) -> Plan:
        minute = bars.close_time // 60_000_000
        factors = 7919, 104_729, 15_485_863, 611_953, 48_611
        side, stop, target, hold, leave = (minute * f % 1_000_003 / 1_000_003 for f in factors)
        distance = np.round(1.5 + 5 * stop, 2)
        return make_plan(
            bars,
            long=side < 0.35,
            short=side > 0.65,
            stop=distance,
            hold_until=bars.close_time + (20 + (400 * hold).astype(np.int64)) * 60_000_000,
            target=np.where(target < 0.6, np.round(distance * (0.5 + target), 2), np.nan),
            exit_long=leave < 0.05,
            exit_short=leave > 0.95,
        )


def _minute(hour: str) -> int:
    hours, minutes = hour.split(":")
    return int(hours) * 60 + int(minutes)


def trial(*strategies: Strategy, name: str = "wish", market: str = "XAUUSD") -> Trial:
    """One strategy for each unit, all in the same market."""
    group: Group = MARKETS[market].group
    return Trial(name, {"n": len(strategies)}, group, tuple(Unit(market, s) for s in strategies))


def entry(
    *strategies: Strategy, status: str = "APPROVED", name: str = "wish", market: str = "XAUUSD"
) -> Entry:
    return Entry(trial(*strategies, name=name, market=market), status, code_fingerprint(), (market,), "")


def study(
    verdicts: Mapping[Trial, str],
    *,
    created: datetime = datetime(2026, 11, 1, tzinfo=UTC),
    code: str | None = None,
    quarter: date = date(2027, 1, 1),
) -> lab.LabReport:
    """The report of a lab that gave these trials these verdicts, with everything that they follow from."""
    score = lab.Score(
        start=date(2010, 1, 4), end=date(2023, 12, 29), trades=900, mean_r=0.05, std_r=1.5, cost_r=0.04,
        sharpe=0.8, t=2.4, profit_factor=1.1, win_rate=0.42, max_drawdown_r=20.0, positive_years=0.7,
    )  # fmt: skip
    rows = []
    for t, wanted in verdicts.items():
        numbers = {"stressed": 0.03, "adjusted_p": 0.01, "proven": True}
        picked = {"candidate": wanted != "REJECTED", "chosen": wanted == "APPROVED"}
        verdict, reasons = judge(score, score, **numbers, **picked)
        assert verdict == wanted
        rows.append(
            lab.Trial(
                id=t.id,
                family=t.family,
                params=dict(t.params),
                group=t.group.value,
                symbols=[u.symbol for u in t.units],
                research=score,
                stressed_mean_r=0.03,
                deflated=0.5,
                holdout=score,
                verdict=verdict,
                reasons=reasons,
                adjusted_p=0.01,
            )
        )
    curves = [
        lab.Curve(name=t.id, months=["2026-10"], total_r=[45.0], holdout_from="2024-01")
        for t in rows
        if t.verdict != "REJECTED"
    ]
    return lab.LabReport(
        created=created, code=code or code_fingerprint(), data={"XAUUSD": "a" * 16}, trials_counted=len(rows),
        pbo=0.2, trials=rows, portfolios=[], curves=curves, accounts=[], notes=[], quarter=quarter,
        gates=[lab.Gate(name="costs", ok=True, detail="Zarabia przy wyższych kosztach")],
    )  # fmt: skip


def published(verdicts: Mapping[Trial, str], home: Path, *, quarter: date = date(2027, 1, 1)) -> None:
    lab.save(study(verdicts, quarter=quarter), home / "research" / "results.json")


def measured(
    home: Path,
    *,
    code: str | None = None,
    paid: Mapping[str, list[float]] | None = None,
    **found: list[float],
) -> None:
    """The lab's stops beside its report: ten signals a month in each of these markets, with these stops.

    `paid` holds the spreads of the study, in basis points for every hour. Without them it was one.
    """
    folder = home / "research"
    known = lab.load(folder / "results.json")
    assert known is not None
    rows = [
        stops.Signals(trial=t.id, symbol=symbol, monthly=10.0, stops=found.get(symbol, []))
        for t in known.trials
        for symbol in t.symbols
        if t.verdict != "REJECTED"
    ]
    made = stops.Stops(
        code=code or known.code,
        start=date(2024, 1, 2),
        end=date(2026, 11, 13),
        signals=rows,
        spreads={row.symbol: [1.0] * 24 for row in rows} | dict(paid or {}),
    )
    lab.save(made, folder / "stops.json")
