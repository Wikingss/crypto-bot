"""A desk with an empty state, a clock that stands still, and a client that asks the panel's API."""

from collections.abc import Iterator
from dataclasses import fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from desk.api.app import create_app
from desk.config import Secrets
from desk.context import Context, open_context
from desk.lab.report import AccountCase, Curve, LabReport, Portfolio, Score, Trial, Verdict, save

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
"""A Tuesday, 10:00 in New York."""
HOME = "http://127.0.0.1:8000"


class StoppedClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def now(self) -> datetime:
        return self.moment

    def sleep(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> StoppedClock:
    return StoppedClock(NOW)


@pytest.fixture(autouse=True)
def _no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer's own keys must not decide a test."""
    for field in fields(Secrets):
        monkeypatch.delenv(field.metadata["env"], raising=False)


@pytest.fixture
def ctx(tmp_path: Path, clock: StoppedClock) -> Iterator[Context]:
    with open_context(tmp_path / "config" / "desk.toml", clock=clock) as context:
        yield context


@pytest.fixture
def client(ctx: Context) -> TestClient:
    return TestClient(create_app(ctx), base_url=HOME)


def lab_report(*names: str, verdict: Verdict = "REJECTED", code: str = "abc") -> LabReport:
    score = Score(
        start=date(2009, 1, 1), end=date(2020, 1, 1), trades=1200, mean_r=0.05, std_r=1.5, cost_r=0.04,
        sharpe=0.7, t=2.1, profit_factor=None, win_rate=0.4, max_drawdown_r=30, positive_years=0.6,
    )  # fmt: skip
    found = [
        Trial(
            id=name, family="noise", params={"band": 1.5, "anchor": "NY"}, group="GOLD", symbols=["XAUUSD"],
            research=score, stressed_mean_r=0.03, deflated=0.4, holdout=None, verdict=verdict,
            reasons=["za malo dowodow"],
        )
        for name in names
    ]  # fmt: skip
    return LabReport(
        created=NOW, code=code, data={"XAUUSD": "f00"}, trials_counted=29, pbo=0.4, trials=found,
        portfolios=[Portfolio(name="p", description="d", research=score, holdout=score, probability=0.8,
                              low=-0.1, high=0.2)],
        curves=[Curve(name="p", months=["2009-01"], total_r=[1.5], holdout_from=None)],
        accounts=[AccountCase(balance=1000, contract="0.01", risk_per_trade=0.0025, months=100, traded=0.4,
                              month_p05=-0.03, month_median=0.0, month_p95=0.04, losing_months=0.5,
                              max_drawdown=0.2)],
        notes=["uwaga"],
    )  # fmt: skip


def publish(ctx: Context, report: LabReport) -> None:
    save(report, ctx.settings.home / "research" / "results.json")
