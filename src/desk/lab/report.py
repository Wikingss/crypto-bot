"""The published result of the lab: `research/results.json`, read by the panel and by the documents.

Numbers are in R, the money risked on one trade, after all costs unless a name says otherwise.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

Verdict = Literal["REJECTED", "EXPERIMENT", "APPROVED"]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Score(_Part):
    """Results of one period."""

    start: date
    end: date
    trades: int
    mean_r: float
    """Net result of an average trade."""
    std_r: float
    """Standard deviation of the net result of one trade."""
    cost_r: float
    """Spread, slippage and commission of an average trade."""
    sharpe: float
    """Yearly Sharpe ratio of the daily results, days without trades included."""
    t: float
    profit_factor: float | None
    win_rate: float
    max_drawdown_r: float
    positive_years: float
    """Share of calendar years with a positive result."""
    buys: int | None = None
    """How many of the trades bought; the others sold."""
    buy_r: float | None = None
    """Net result of an average bought trade."""
    sell_r: float | None = None


class Trial(_Part):
    """One configuration on one group of markets: the unit that counts in the correction for luck."""

    id: str
    family: str
    params: dict[str, float | int | str]
    group: str
    symbols: list[str]
    research: Score
    stressed_mean_r: float
    """The same with spread and slippage multiplied by 1.5."""
    deflated: float
    """Deflated Sharpe ratio: probability of a true edge if this were the luckiest of all trials."""
    holdout: Score | None
    verdict: Verdict
    reasons: list[str]
    adjusted_p: float | None = None
    """Chance of a result this good without any edge, corrected for all other trials."""


class Gate(_Part):
    """One condition that the whole selection procedure had to meet, fixed before the results."""

    name: str
    ok: bool
    detail: str


class Portfolio(_Part):
    """A combination of trials, chosen by a rule fixed in advance."""

    name: str
    description: str
    research: Score
    holdout: Score | None
    probability: float
    """Probability that the true Sharpe ratio is above zero (research period)."""
    low: float
    high: float
    """95% confidence interval of the average daily result, in R."""


class Curve(_Part):
    """Running sum of daily results at month ends."""

    name: str
    months: list[str]
    total_r: list[float]
    holdout_from: str | None


class AccountCase(_Part):
    """What the same trades would have done to an account of a given size, minimum lots included."""

    balance: float
    contract: str
    """Smallest gold position the broker allows."""
    risk_per_trade: float
    months: int
    traded: float
    """Share of signals that the account could afford."""
    month_p05: float
    month_median: float
    month_p95: float
    month_mean: float | None = None
    losing_months: float
    max_drawdown: float
    """Shares of the starting balance."""
    period: str = ""


class SideCheck(_Part):
    """The same configuration on a market kept aside. For information: nothing is chosen from it."""

    id: str
    family: str
    params: dict[str, float | int | str]
    symbols: list[str]
    research: Score
    holdout: Score | None


class Opening(_Part):
    """One look at the sealed period. The more there are, the less its result is worth."""

    ts: datetime
    reason: str
    code: str


class LabReport(_Part):
    created: datetime
    code: str
    data: dict[str, str]
    """Fingerprint of the prices of every symbol."""
    trials_counted: int
    pbo: float | None
    """Probability that the best trial of the research period is below the median afterwards."""
    trials: list[Trial]
    portfolios: list[Portfolio]
    curves: list[Curve]
    accounts: list[AccountCase]
    """With the trades of the rule, which held other strategies in every quarter."""
    running: list[AccountCase] = []
    """With the trades of the strategies that may trade now: the same accounts for the period in which they
    were searched, then for the sealed one."""
    notes: list[str]
    spa: float | None = None
    """Chance that the best trial looks this good although no trial has an edge."""
    winner_loses: float | None = None
    """How often the best trial of one half of the days loses money in the other half."""
    gates: list[Gate] = []
    checks: list[SideCheck] = []
    openings: list[Opening] = []
    quarter: date | None = None
    """First day of the quarter for which the approved strategies were chosen."""


def load(path: Path) -> LabReport | None:
    """The report, or None when the lab has not published one yet."""
    return LabReport.model_validate_json(path.read_text("utf-8")) if path.exists() else None


def save(report: BaseModel, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(report.model_dump_json(indent=1) + "\n", encoding="utf-8")
    os.replace(partial, path)  # the panel never sees half a report
