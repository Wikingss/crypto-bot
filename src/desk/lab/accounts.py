"""What would these trades have done to an account of a given size?

Every calendar month starts with a fresh account, because that is the question a demo of one month
asks. Sizes and refusals come from the same `desk.risk.assess` that guards the live desk. Between
entry and exit the account is valued at its closed result, so the floating loss of an open position
is not seen here.

Several markets often give a signal in the same minute, and the limits let in only one of them. On the
desk gold comes first and the scanner sorts the rest. Nobody has recorded how it would have sorted them
in past years, so they come by lot here, and every number is an average over `ORDERS` such draws.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from statistics import fmean
from typing import Any

import numpy as np
import polars as pl

from desk.domain import Side, SymbolSpec
from desk.lab.report import AccountCase
from desk.markets import MARKETS, Group, bet
from desk.quant.bars import Ints
from desk.risk import Exposure, RiskLimits, RiskState, assess

ORDERS = 10


@dataclass(frozen=True)
class Terms:
    contract_size: float
    """Ounces in one lot."""
    volume_min: float


#: Gold contracts seen at brokers with MetaTrader 5, named by the smallest amount they trade.
TERMS = {"1 oz": Terms(100, 0.01), "0.1 oz": Terms(100, 0.001), "0.01 oz": Terms(1, 0.01)}


@dataclass(frozen=True)
class Case:
    balance: float
    gold: str
    """Smallest gold position, a key of `TERMS`."""
    limits: RiskLimits


@dataclass(frozen=True)
class Month:
    start: date
    result: float
    drawdown: float
    """Deepest fall from the highest balance of the month, in money."""
    offered: int
    taken: int
    halted: bool
    """The drawdown limit was reached and trading stopped until a person would have looked at it."""


@dataclass
class _Account:
    balance: float
    peak: float
    day: int = 0
    day_start: float = 0.0
    trades_today: int = 0
    drawdown: float = 0.0
    halted: str = ""
    open: list[tuple[int, float, Exposure]] = field(default_factory=list)
    """Time of the exit, result in money and the position itself."""

    def settle(self, now: int) -> None:
        for done in sorted((p for p in self.open if p[0] <= now), key=lambda p: p[0]):
            self.open.remove(done)
            self.balance += done[1]
            self.peak = max(self.peak, self.balance)
            self.drawdown = max(self.drawdown, self.peak - self.balance)

    def turn(self, day: int) -> None:
        if day != self.day:
            self.day, self.day_start, self.trades_today = day, self.balance, 0


def spec_for(symbol: str, price: float, gold: str, *, yen: float | None = None) -> SymbolSpec:
    """Typical contract terms at this price, for an account in dollars. `yen` is the USDJPY rate."""
    market = MARKETS[symbol]
    digits, lots, dollars = 2, 0.01, 1.0  # dollars: gained by one lot when the price rises by one
    if market.group is Group.GOLD:
        lots, dollars = TERMS[gold].volume_min, TERMS[gold].contract_size
    elif market.group is Group.SILVER:
        digits, dollars = 3, 5000.0
    elif market.group is Group.INDICES:
        lots, dollars = 0.1, 1.1 if symbol.endswith("EUR") else 1.0
    else:
        quote = symbol[3:]
        digits = 3 if quote == "JPY" else 5
        rate = {"USD": 1.0, "JPY": yen if symbol != "USDJPY" else price}.get(quote, price)
        if rate is None:
            raise ValueError(f"{symbol} wymaga kursu USDJPY")
        dollars = 100_000 / rate
    tick = 10.0**-digits
    return SymbolSpec(
        name=symbol,
        digits=digits,
        point=tick,
        tick_size=tick,
        tick_value_loss=tick * dollars,
        contract_size=dollars,
        volume_min=lots,
        volume_max=100.0,
        volume_step=lots,
        stops_level_points=0,
        freeze_level_points=0,
        filling_flags=2,
        trade_mode=4,
        execution_mode=2,
        currency_profit="USD",
    )


def outlook(
    days: Ints, trades: pl.DataFrame, case: Case, yen: Mapping[int, float] | None = None
) -> AccountCase:
    """The months of an account over these days. A month without any prices is not a quiet month."""
    first, last = (date.fromordinal(int(days[i])) for i in (0, -1))
    covered = {date.fromordinal(int(day)).replace(day=1) for day in days}
    draws = [
        summary([m for m in months(order, case, first, last, yen) if m.start in covered], case)
        for order in orders(trades)
    ]
    names = "traded", "month_mean", "month_p05", "month_median", "month_p95", "losing_months", "max_drawdown"
    average = {name: fmean(getattr(draw, name) for draw in draws) for name in names}
    return draws[0].model_copy(update=average | {"period": f"{first:%Y-%m} do {last:%Y-%m}"})


def orders(trades: pl.DataFrame) -> Iterator[pl.DataFrame]:
    """The same trades in time order, those of one minute by lot after gold."""
    gold = [m.name for m in MARKETS.values() if m.group is Group.GOLD]
    for seed in range(ORDERS):
        lot = pl.Series("lot", np.random.default_rng(seed).random(trades.height))
        yield trades.with_columns(lot).sort("entry_time", ~pl.col("symbol").is_in(gold), "lot").drop("lot")


def months(
    trades: pl.DataFrame, case: Case, first: date, last: date, yen: Mapping[int, float] | None = None
) -> list[Month]:
    """One result for every calendar month between the two days. `trades` come in time order."""
    rows: dict[date, list[dict[str, Any]]] = {}
    for row in trades.iter_rows(named=True):
        rows.setdefault(date.fromordinal(row["day"]).replace(day=1), []).append(row)
    current, found = first.replace(day=1), []
    while current <= last:
        found.append(_month(current, rows.get(current, []), case, yen or {}))
        current = date(current.year + current.month // 12, current.month % 12 + 1, 1)
    return found


def _month(start: date, rows: Sequence[dict[str, Any]], case: Case, yen: Mapping[int, float]) -> Month:
    account = _Account(case.balance, case.balance)
    taken = 0
    for row in rows:
        account.settle(row["entry_time"])
        account.turn(row["day"])
        side = Side(row["side"])
        spec = spec_for(row["symbol"], row["entry"], case.gold, yen=yen.get(row["day"]))
        state = RiskState(
            balance=account.balance,
            equity=account.balance,
            day_start=account.day_start,
            peak=account.peak,
            halted=account.halted,
            exposures=tuple(p[2] for p in account.open),
            trades_today=account.trades_today,
        )
        wager = bet(row["symbol"], side)
        verdict = assess(state, case.limits, spec, row["stop"], bet=wager)
        if any(c.name == "drawdown" and not c.ok for c in verdict.checks):
            account.halted = "drawdown"
        if not verdict.ok:
            continue
        taken += 1
        account.trades_today += 1
        exposure = Exposure(row["symbol"], side, verdict.risk, row["trial"], wager)
        account.open.append((row["exit_time"], row["r"] * verdict.risk, exposure))
    account.settle(np.iinfo(np.int64).max)
    result = account.balance - case.balance
    return Month(start, result, account.drawdown, len(rows), taken, bool(account.halted))


def summary(found: Sequence[Month], case: Case) -> AccountCase:
    result = np.array([m.result for m in found]) / case.balance
    low, median, high = np.quantile(result, (0.05, 0.5, 0.95))
    return AccountCase(
        balance=case.balance,
        contract=case.gold,
        risk_per_trade=case.limits.per_trade,
        months=len(found),
        traded=sum(m.taken for m in found) / max(1, sum(m.offered for m in found)),
        month_p05=float(low),
        month_median=float(median),
        month_p95=float(high),
        month_mean=float(result.mean()),
        losing_months=float((result < 0).mean()),
        max_drawdown=max(m.drawdown for m in found) / case.balance,
    )
