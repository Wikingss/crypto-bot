"""Risk manager. Every limit is applied to the worst case: all open stops are hit, the new one too."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

from desk.domain import Check, Side, SymbolSpec

_ROUNDING = 1 + 1e-9

#: Past this share of the drawdown limit every trade risks half. A losing streak then takes twice as
#: long to reach the limit, while a system with an edge gives up little.
EASE_FROM = 0.5
EASED_RISK = 0.5


#: No settings file can go beyond these shares.
HIGHEST: Mapping[str, float] = {
    "per_trade": 0.01,
    "open_total": 0.02,
    "daily_loss": 0.03,
    "drawdown": 0.10,
    "margin": 0.5,
}
#: The same for the risky mode, which the owner of the desk has asked for. It can lose the whole account.
HIGHEST_RISKY: Mapping[str, float] = {
    "per_trade": 0.10,
    "open_total": 0.35,
    "daily_loss": 0.35,
    "drawdown": 1.0,
    "margin": 0.9,
}
#: What the risky mode does as long as the file says nothing else: a third of the account in a day.
RISKY: Mapping[str, float] = {
    "per_trade": 0.10,
    "open_total": 0.30,
    "daily_loss": 0.30,
    "drawdown": 1.0,
    "margin": 0.9,
}


class RiskLimits(BaseModel):
    """Shares of capital. The upper bounds are hard: no configuration file can go beyond them."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    capital: float | None = Field(None, ge=100)
    """Money that the desk plays with, in the currency of the account. None: with all that is there."""
    risky: StrictBool = False
    """The numbers of `RISKY` instead of the careful ones below, and higher bounds."""
    per_trade: float = Field(0.0025, gt=0)
    open_total: float = Field(0.005, gt=0)
    daily_loss: float = Field(0.01, gt=0)
    drawdown: float = Field(0.05, gt=0)
    """Fall from the highest equity that stops trading until a person has looked at it. With 1 none does."""
    margin: float = Field(0.5, gt=0)
    """Share of the free margin that one position may block."""
    positions: int = Field(4, ge=1, le=8)
    trades_per_day: int = Field(12, ge=1, le=40)

    @model_validator(mode="before")
    @classmethod
    def _of_the_mode(cls, given: Any) -> Any:
        return {**RISKY, **given} if isinstance(given, dict) and given.get("risky") else given

    @field_validator(*HIGHEST)
    @classmethod
    def _bounded(cls, value: float, info: ValidationInfo) -> float:
        risky = info.data.get("risky", False)
        highest = (HIGHEST_RISKY if risky else HIGHEST)[str(info.field_name)]
        if value > highest:
            raise ValueError(f"najwyzej {highest:g}{'' if risky else ' (bez risky = true)'}")
        return value

    @model_validator(mode="after")
    def _nested(self) -> RiskLimits:
        if not self.per_trade <= self.open_total <= self.daily_loss <= self.drawdown:
            raise ValueError("limity musza spelniac: per_trade <= open_total <= daily_loss <= drawdown")
        return self


@dataclass(frozen=True, slots=True)
class Exposure:
    """An open position as risk: what is lost, counted from its entry, if its stop is hit."""

    symbol: str
    side: Side
    risk: float
    strategy_id: str
    bet: str
    """What the position hopes for, see `desk.markets.bet`. Several hopes stand between commas."""


@dataclass(frozen=True, slots=True)
class RiskState:
    balance: float
    equity: float
    day_start: float
    """Equity at the start of the trading day."""
    peak: float
    """Highest equity ever seen."""
    halted: str
    """Reason of a stop that only a person can lift; empty when there is none."""
    exposures: tuple[Exposure, ...]
    trades_today: int
    over: str = ""
    """Why nothing more may be opened on this day; empty while it goes on."""


@dataclass(frozen=True, slots=True)
class Assessment:
    volume: float
    risk: float
    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)


def allowance(state: RiskState, limits: RiskLimits) -> float:
    """Money that one new trade may risk now."""
    capital = min(state.balance, state.equity)
    eased = state.peak - capital >= EASE_FROM * limits.drawdown * state.peak
    return limits.per_trade * capital * (EASED_RISK if eased else 1.0)


def assess(
    state: RiskState,
    limits: RiskLimits,
    spec: SymbolSpec,
    stop_distance: float,
    *,
    bet: str,
    most: float = math.inf,
) -> Assessment:
    """Size a new position and check it against every limit. The size is never rounded up.

    `most` is the largest volume that anything but its risk allows.
    """
    numbers = (state.balance, state.equity, state.day_start, state.peak, stop_distance)
    if not all(math.isfinite(x) and x > 0 for x in numbers):
        return Assessment(0.0, 0.0, (Check("numbers", False, "niepoprawny stan rachunku albo stop loss"),))

    capital, budget = min(state.balance, state.equity), allowance(state, limits)
    volume = spec.volume_for(budget, stop_distance, most)
    risk = volume * spec.loss_per_lot(stop_distance)
    open_risk = sum(max(e.risk, 0.0) for e in state.exposures)
    worst = state.balance - open_risk - risk

    def within(name: str, amount: float, limit: float, what: str) -> Check:
        return Check(name, amount <= limit * _ROUNDING, f"{what} {amount:.2f}, limit {limit:.2f}")

    minimum = spec.min_risk(stop_distance)
    checks = (
        Check("halt", not state.halted, state.halted or "brak blokady"),
        Check(
            "volume",
            volume > 0,
            f"wielkosc {volume:g} lota"
            if volume > 0
            else f"najmniejsza pozycja ryzykuje {minimum:.2f}, dozwolone {budget:.2f}",
        ),
        within("open_risk", open_risk + risk, limits.open_total * capital, "laczne otwarte ryzyko"),
        within(
            "daily_loss", state.day_start - worst, limits.daily_loss * state.day_start, "najgorszy wynik dnia"
        ),
        within("drawdown", state.peak - worst, limits.drawdown * state.peak, "najgorsze obsuniecie"),
        Check(
            "symbol_free",
            all(e.symbol != spec.name for e in state.exposures),
            "jedna pozycja na instrument, bez usredniania",
        ),
        Check(
            "same_bet",
            all(set(e.bet.split(", ")).isdisjoint(bet.split(", ")) for e in state.exposures),
            f"najwyzej jedna pozycja na ten sam zaklad: {bet}",
        ),
        Check(
            "positions",
            len(state.exposures) < limits.positions,
            f"otwarte pozycje: {len(state.exposures)} z {limits.positions}",
        ),
        Check(
            "trades_today",
            state.trades_today < limits.trades_per_day,
            f"transakcje dzisiaj: {state.trades_today} z {limits.trades_per_day}",
        ),
    )
    return Assessment(volume, risk, checks)
