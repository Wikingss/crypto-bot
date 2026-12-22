"""Run trials over a period and keep every single result, the bad ones included."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, time, timedelta
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from desk.clock import is_session
from desk.data.barstore import BarStore
from desk.lab.simulate import FillModel, Minutes, Trades, simulate
from desk.lab.stats import by_day
from desk.lab.universe import Trial, Unit
from desk.markets import MARKETS
from desk.quant.bars import Floats, Ints, resample
from desk.releases import avoid, official, windows

#: The vendor delivered only pieces of these months, for every market.
OUTAGE = (date(2023, 2, 20), date(2023, 7, 31))
#: Days for which the vendor's file of a market holds something else: the first of them, and the first good
#: one after them. The DAX file continues with the Euro Stoxx 50, at a quarter of the price.
WRONG = {"GRXEUR": (date(2020, 6, 14), date(2023, 12, 3))}
#: Spread and slippage as recorded, half as much again, and twice as much.
SCENARIOS = {"base": 1.0, "stress": 1.5, "double": 2.0}


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    """Last day, included."""

    def days(self) -> Ints:
        """Ordinals of the trading days that count."""
        span = (self.end - self.start).days + 1
        every = (self.start + timedelta(days=i) for i in range(span))
        return np.array(
            [d.toordinal() for d in every if is_session(d) and not OUTAGE[0] <= d <= OUTAGE[1]],
            dtype=np.int64,
        )


#: Everything may be looked at here, as often as wanted.
RESEARCH = Period(date(2010, 1, 4), date(2023, 12, 29))
#: Sealed: opened once, after the choice was made, and every opening is recorded.
HOLDOUT = Period(date(2024, 1, 2), date(2026, 11, 13))


@dataclass(frozen=True)
class Study:
    ids: list[str]
    days: Ints
    daily: dict[str, Floats]
    """Per cost scenario: one row per day, one column per trial, in R averaged over the trial's markets."""
    count: Ints
    """Trades per day and trial, all markets together."""
    per_trade: dict[str, Floats]
    """Per cost scenario: net result of an average trade of every trial."""
    trades: pl.DataFrame
    """Every trade at base costs."""

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.trades.write_parquet(folder / "trades.parquet", compression="zstd")
        about: dict[str, Any] = {"ids": np.array(self.ids), "days": self.days, "count": self.count}
        about |= self.daily | {f"per_trade_{name}": x for name, x in self.per_trade.items()}
        np.savez_compressed(folder / "daily.npz", **about)

    def only(self, ids: Sequence[str]) -> Study:
        """The results of these trials alone."""
        columns = [self.ids.index(i) for i in ids]
        return Study(
            list(ids),
            self.days,
            {name: x[:, columns] for name, x in self.daily.items()},
            self.count[:, columns],
            {name: x[columns] for name, x in self.per_trade.items()},
            self.trades.filter(pl.col("trial").is_in(list(ids))),
        )

    @classmethod
    def load(cls, folder: Path) -> Study:
        with np.load(folder / "daily.npz") as saved:
            daily = {name: saved[name] for name in SCENARIOS}
            per_trade = {name: saved[f"per_trade_{name}"] for name in SCENARIOS}
            ids, days, count = saved["ids"].tolist(), saved["days"], saved["count"]
        return cls(ids, days, daily, count, per_trade, pl.read_parquet(folder / "trades.parquet"))


@dataclass(frozen=True)
class _Market:
    """What one worker returns: the results of one market."""

    symbol: str
    known: Floats
    """1 on days with prices, 0 on days without."""
    daily: dict[tuple[str, str], Floats]
    """Per trial and cost scenario: sum of the results of every day."""
    number: dict[tuple[str, str], int]
    count: dict[str, Floats]
    trades: list[pl.DataFrame]


def run(
    store: BarStore,
    trials: Sequence[Trial],
    period: Period,
    *,
    workers: int = 2,
    progress: Callable[[str], None] = lambda _: None,
) -> Study:
    work: dict[str, list[tuple[str, Unit]]] = defaultdict(list)
    for trial in trials:
        for unit in trial.units:
            work[unit.symbol].append((trial.id, unit))
    jobs = [(store, symbol, units, period) for symbol, units in work.items()]
    if workers == 1:
        parts = map(_run_market, jobs)
        return _combine(trials, period, parts, progress)
    # a fresh interpreter per worker: forking a process that runs polars threads can hang
    with ProcessPoolExecutor(workers, mp_context=get_context("spawn"), max_tasks_per_child=1) as pool:
        return _combine(trials, period, pool.map(_run_market, jobs), progress)


def _run_market(job: tuple[BarStore, str, list[tuple[str, Unit]], Period]) -> _Market:
    store, symbol, units, period = job
    market, days = MARKETS[symbol], period.days()
    m1 = prices(store, symbol, period, warm_up=max(u.strategy.history_days for _, u in units))
    minutes, quiet = Minutes.of(m1), windows(official())
    bars = {n: resample(m1, symbol, n) for n in {u.strategy.minutes for _, u in units}}
    del m1
    seen = np.unique(next(iter(bars.values())).day)
    daily: dict[tuple[str, str], Floats] = {}
    number: dict[tuple[str, str], int] = {}
    count: dict[str, Floats] = {}
    frames = []
    for trial, unit in units:
        signal = bars[unit.strategy.minutes]
        plan = avoid(signal, unit.strategy.decide(signal), quiet)
        for scenario, factor in SCENARIOS.items():
            fills = FillModel(spread_factor=factor, commission_bp=market.commission_bp)
            trades = simulate(minutes, signal, plan, fills)
            trades = trades.where(np.isin(trades.day, days))
            daily[trial, scenario] = by_day(trades.r, trades.day, days)
            number[trial, scenario] = len(trades)
            if scenario == "base":
                count[trial] = by_day(np.ones(len(trades)), trades.day, days)
                frames.append(_frame(trial, trades))
    return _Market(symbol, np.isin(days, seen).astype(np.float64), daily, number, count, frames)


def prices(store: BarStore, symbol: str, period: Period, *, warm_up: int) -> pl.DataFrame:
    """Minute bars of the period and of so many days before it."""
    feed = MARKETS[symbol].feed
    days = _usable(symbol, period.start - timedelta(days=warm_up), period.end + timedelta(days=1))
    m1 = store.load(feed, symbol, *(datetime.combine(d, time(), UTC) for d in days))
    if m1.is_empty():
        raise FileNotFoundError(f"brak danych {symbol} ({feed}) w okresie {period.start} - {period.end}")
    return m1


def _usable(symbol: str, first: date, after: date) -> tuple[date, date]:
    """The part of a period with prices of this market, all from before or all from after a mistake.

    The two are never joined: the strategies would remember prices that are years old.
    """
    if symbol not in WRONG:
        return first, after
    begin, end = WRONG[symbol]
    return (first, min(after, begin)) if first < begin else (max(first, end), after)


def _frame(trial: str, trades: Trades) -> pl.DataFrame:
    columns = {f.name: getattr(trades, f.name) for f in fields(Trades) if f.name != "symbol"}
    return pl.DataFrame(columns).select(
        pl.lit(trial).alias("trial"), pl.lit(trades.symbol).alias("symbol"), pl.all()
    )


def _combine(
    trials: Sequence[Trial], period: Period, parts: Iterable[_Market], progress: Callable[[str], None]
) -> Study:
    markets = {}
    for part in parts:
        markets[part.symbol] = part
        progress(part.symbol)
    days = period.days()
    daily = {name: np.zeros((days.size, len(trials))) for name in SCENARIOS}
    per_trade = {name: np.zeros(len(trials)) for name in SCENARIOS}
    count = np.zeros((days.size, len(trials)), dtype=np.int64)
    for k, trial in enumerate(trials):
        members = [markets[u.symbol] for u in trial.units]
        open_markets = np.maximum(sum((m.known for m in members), np.zeros(days.size)), 1.0)
        for name in SCENARIOS:
            total = sum((m.daily[trial.id, name] for m in members), np.zeros(days.size))
            daily[name][:, k] = total / open_markets
            per_trade[name][k] = total.sum() / max(1, sum(m.number[trial.id, name] for m in members))
        count[:, k] = sum((m.count[trial.id] for m in members), np.zeros(days.size))
    frames = [f for m in markets.values() for f in m.trades]
    trades = pl.concat(frames).sort("trial", "entry_time")
    return Study([t.id for t in trials], days, daily, count, per_trade, trades)
