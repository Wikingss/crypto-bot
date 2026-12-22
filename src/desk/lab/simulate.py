"""Replay a plan against minute bars with separate bid and ask.

Every ambiguity is resolved against the strategy: the entry waits for the next minute, a minute
that touches both levels counts as a stop, a gap through the stop fills at the worse price and a
gap through the target gives no bonus.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

import numpy as np
import numpy.typing as npt
import polars as pl

from desk.clock import flat_deadlines
from desk.domain import ExitReason
from desk.quant.bars import MINUTE, Bars, Floats, Ints
from desk.quant.strategy import Bools, Plan


@dataclass(frozen=True)
class FillModel:
    """Costs on top of the recorded spread."""

    spread_factor: float = 1.0
    """Stress: 2.0 doubles the recorded spread on every price."""
    commission_bp: float = 0.0
    """Round-trip commission in basis points of the price."""
    entry_slippage: float = 0.25
    """Extra price paid by a market entry, in spreads."""
    stop_slippage: float = 0.5
    """Extra price paid when a stop is executed, in spreads."""
    max_delay: int = 5
    """Minutes after which a signal without a price is dropped."""


@dataclass(frozen=True)
class Minutes:
    """Minute bars as plain arrays."""

    t: Ints
    bo: Floats
    bh: Floats
    bl: Floats
    bc: Floats
    sp: Floats

    @classmethod
    def of(cls, m1: pl.DataFrame) -> Minutes:
        # The ask extremes are rebuilt from the bid and the larger of the two spreads known for the
        # minute, which can only make a short's stop easier to hit.
        spread = pl.max_horizontal(pl.col("sp"), pl.col("ao") - pl.col("bo"), pl.col("ah") - pl.col("bh"))
        bid = {name: m1[name].to_numpy() for name in ("bo", "bh", "bl", "bc")}
        return cls(
            t=m1["t"].cast(pl.Int64).to_numpy(), sp=m1.select(spread.alias("s"))["s"].to_numpy(), **bid
        )


@dataclass(frozen=True)
class Trades:
    """Closed trades in time order. `r` is the net result in units of the initial risk."""

    symbol: str
    signal_time: Ints
    entry_time: Ints
    exit_time: Ints
    day: Ints
    side: Ints
    entry: Floats
    exit: Floats
    stop: Floats
    r: Floats
    cost_r: Floats
    """Spread, slippage and commission in the same unit; `r + cost_r` is the move of the mid price."""
    reason: npt.NDArray[np.str_]

    def __len__(self) -> int:
        return self.r.size

    def where(self, mask: Bools) -> Trades:
        return Trades(self.symbol, *(getattr(self, f.name)[mask] for f in fields(self)[1:]))


def _next_true(flags: Bools) -> Ints:
    """For every index the first index at or after it where the flag is set (or the length)."""
    n = flags.size
    marks = np.where(flags, np.arange(n), n)
    return np.asarray(np.minimum.accumulate(marks[::-1])[::-1], dtype=np.int64)


def simulate(m: Minutes, bars: Bars, plan: Plan, fills: FillModel) -> Trades:
    spread = m.sp * fills.spread_factor
    ao, ah, al = m.bo + spread, m.bh + spread, m.bl + spread
    last = flat_deadlines(bars.day) if len(bars) else plan.hold_until
    deadlines = np.minimum(plan.hold_until, last)
    next_exit = {1: _next_true(plan.exit_long), -1: _next_true(plan.exit_short)}
    wishes = np.flatnonzero(plan.side)
    starts = np.searchsorted(m.t, bars.close_time[wishes])

    rows: list[tuple[int | float | str, ...]] = []
    free_from = -1
    for i, j in zip(wishes.tolist(), starts.tolist(), strict=True):
        signal, side, stop = int(bars.close_time[i]), int(plan.side[i]), float(plan.stop[i])
        if signal < free_from or j >= m.t.size or m.t[j] - signal > fills.max_delay * MINUTE:
            continue
        until, reason = int(deadlines[i]), ExitReason.TIME
        if until < plan.hold_until[i]:
            reason = ExitReason.END_OF_DAY
        if m.t[j] >= until:
            continue
        k = int(next_exit[side][i + 1]) if i + 1 < len(bars) else len(bars)
        if k < len(bars) and bars.close_time[k] < until:
            until, reason = int(bars.close_time[k]), ExitReason.SIGNAL
        end = int(np.searchsorted(m.t, until))
        slip = fills.entry_slippage * spread[j]
        entry = float(ao[j] + slip if side > 0 else m.bo[j] - slip)
        level, goal = entry - side * stop, entry + side * float(plan.target[i])
        if side > 0:
            stopped, reached = m.bl[j:end] <= level, m.bh[j:end] >= goal
        else:
            stopped, reached = ah[j:end] >= level, al[j:end] <= goal
        s = int(stopped.argmax()) if stopped.any() else end - j
        g = int(reached.argmax()) if reached.any() else end - j
        left = 0
        if s < end - j and s <= g:
            x, reason = j + s, ExitReason.STOP
            worse = min(level, float(m.bo[x])) if side > 0 else max(level, float(ao[x]))
            out = (level if s == 0 else worse) - side * fills.stop_slippage * float(spread[x])
        elif g < end - j:
            x, reason, out = j + g, ExitReason.TARGET, goal
        elif end == m.t.size:
            break  # the data end while the position is open: its result is unknown
        elif m.t[end] - last[i] <= fills.max_delay * MINUTE:
            x, out = end, float(m.bo[end] if side > 0 else ao[end])
        else:
            # The market closed before the deadline. Its hours are known in advance, so nothing is held
            # into the next day: the position goes at the last price.
            x = end - 1
            out, left = float(m.bc[x] + (spread[x] if side < 0 else 0.0)), int(m.t[x]) + MINUTE
        left = left or int(m.t[x])
        commission = fills.commission_bp * 1e-4 * entry
        net = side * (out - entry) - commission
        cost = (spread[j] + spread[x]) / 2 + slip + commission
        if reason is ExitReason.STOP:
            cost += fills.stop_slippage * spread[x]
        rows.append(
            (
                signal,
                int(m.t[j]),
                left,
                int(bars.day[i]),
                side,
                entry,
                out,
                stop,
                net / stop,
                cost / stop,
                reason,
            )
        )
        free_from = left

    names = [f.name for f in fields(Trades)][1:]
    columns = dict(zip(names, zip(*rows, strict=True), strict=True)) if rows else dict.fromkeys(names, ())
    whole = {"signal_time", "entry_time", "exit_time", "day", "side"}
    return Trades(
        symbol=bars.symbol,
        reason=np.asarray(columns.pop("reason"), dtype=np.str_),
        **{k: np.asarray(v, dtype=np.int64 if k in whole else np.float64) for k, v in columns.items()},
    )
