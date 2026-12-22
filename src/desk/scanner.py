"""Which markets can be traded sensibly now. Plain measurements, no predictions.

A market is eligible when its history is long enough to know it, the smallest position fits the risk
limit, the costs are small against the stop and the spread is near its usual value. The score only sorts.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import polars as pl

from desk.clock import NEW_YORK
from desk.data.schema import BAR_SCHEMA
from desk.domain import Quote, SymbolSpec
from desk.markets import MARKETS
from desk.quant.bars import Bars, from_micros, resample
from desk.quant.daily import average_range, rank_in_past
from desk.quant.regime import classify
from desk.quant.strategies.common import RANGE_DAYS, calendar_days
from desk.store.db import Database, dumps, iso, log, parse

#: Typical stop of a day trade, in average daily ranges.
STOP = 0.4
#: Largest cost of a round trip, as a share of the money at risk.
MAX_COST = 0.10
#: A spread counts as widened when it exceeds the usual one by more than that one, and by this share of
#: the stop. Without the second part an account whose usual spread is zero would be refused for a tick.
NOTICEABLE = 0.01

RANK_DAYS = 250
#: With fewer days than this nobody knows what is much and what is little for a market.
FEWEST_RANK_DAYS = 60
#: The days behind the average, today, and the oldest one, of which the window may hold only a part.
NEEDED_DAYS = RANGE_DAYS + 2
#: Minutes that fill every measure.
HISTORY = timedelta(days=calendar_days(RANK_DAYS + NEEDED_DAYS))

#: Minutes that show the spread of now, and the time in which the usual one is looked up.
RECENT, SPREAD_SPAN = timedelta(minutes=15), timedelta(days=28)
FEWEST_SPREAD_MINUTES = 300
QUOTE_AGE = timedelta(minutes=5)
#: The longest regular silence of a market is a little over four days, for European indices at Easter.
BARS_AGE = timedelta(days=5)
#: Number that MetaTrader uses for "both directions may be opened and closed". The gate wants no other one.
_FULL_TRADING = 4

#: Prices that can belong to one bar; any other counts as a minute without quotes. A damaged file can hold
#: every number, NaN and infinity included, and a single one would spoil the averages of three weeks.
SOUND = pl.all_horizontal(
    pl.col("bo", "bc").is_between("bl", "bh"),
    pl.col("ao", "ac").is_between("al", "ah"),
    pl.col("bl", "bh", "al", "ah").is_between(1e-6, 1e9),
    pl.col("sp").is_between(0, 1e9),
)


@dataclass(frozen=True)
class Candidate:
    market: str
    symbol: str
    """The broker's name."""
    spec: SymbolSpec | None
    quote: Quote | None
    minutes: pl.DataFrame | None
    """Finished minutes up to now in `BAR_SCHEMA`; `HISTORY` is enough. None when they cannot be read."""
    budget: float
    """Money that one trade may risk; zero when nobody knows it."""


@dataclass(frozen=True)
class Row:
    market: str
    symbol: str
    eligible: bool
    score: float
    """0 to 100: 60 for a trade that costs nothing, 40 for the most active days of this market."""
    metrics: dict[str, float]
    """What is unknown is missing here. `regime` is a code of `quant.regime.Regime`."""
    reasons: tuple[str, ...]
    """Why the market is not eligible; empty when it is."""


def scan(inputs: Iterable[Candidate], now: datetime) -> list[Row]:
    """Eligible markets first, the best on top.

    The inputs are taken one after the other: a generator keeps the bars of one market in memory, not of all.
    """
    return sorted((_examine(c, now) for c in inputs), key=lambda r: (not r.eligible, -r.score, r.symbol))


def _examine(c: Candidate, now: datetime) -> Row:
    minutes = pl.DataFrame(schema=BAR_SCHEMA) if c.minutes is None else c.minutes.filter(SOUND)
    bars = resample(minutes, c.symbol, 15, now=now)
    days = int(np.unique(bars.day).size)
    quote = c.quote if c.quote is not None and c.quote.age(now) <= QUOTE_AGE else None
    m = {"days": float(days)}
    m |= _spreads(minutes, quote, now)
    if c.budget > 0:
        m["budget"] = c.budget
    if days >= NEEDED_DAYS:
        m |= _activity(bars)
    if m.get("stop", 0) > 0:
        m |= _money(c, quote, m, float(bars.c[-1]))
    reasons = tuple(_objections(c, quote, m, bars, now))
    cheapness = min(max(1 - m.get("cost_r", MAX_COST) / MAX_COST, 0.0), 1.0)
    score = 60 * cheapness + 40 * m.get("range_rank", 0.0)
    return Row(c.market, c.symbol, not reasons, score, m, reasons)


def _spreads(minutes: pl.DataFrame, quote: Quote | None, now: datetime) -> dict[str, float]:
    """The spread of the last minutes and the usual one of the same New York hour.

    Both come from minute bars. A single quote is no match for them: MetaTrader does not say which
    spread of the minute a bar holds, and next to the smallest one every fifth gold quote looks doubled.
    """
    found = {}
    hour = pl.col("t").dt.convert_time_zone(NEW_YORK.key).dt.hour()
    here = (now - RECENT / 2).astimezone(NEW_YORK).hour
    past = minutes.filter(pl.col("t") >= now - SPREAD_SPAN, hour == here)["sp"]
    last = minutes.filter(pl.col("t") >= now - RECENT)["sp"]
    if len(last):
        found["spread"] = float(np.median(last))
    elif quote is not None:
        found["spread"] = quote.spread
    if len(past) >= FEWEST_SPREAD_MINUTES:
        found["usual_spread"] = float(np.median(past))
    if "spread" in found and found.get("usual_spread"):
        found["spread_ratio"] = found["spread"] / found["usual_spread"]
    return found


def _activity(bars: Bars) -> dict[str, float]:
    """The average daily range, its place among those of the past, and the kind of market."""
    ranges = average_range(bars, RANGE_DAYS)
    percent = 100 * ranges / bars.c
    found = {"stop": STOP * float(ranges[-1]), "range_pct": float(percent[-1])}
    closing = np.append(bars.day[1:] != bars.day[:-1], True)
    known = int(np.isfinite(ranges[closing]).sum())
    if known > FEWEST_RANK_DAYS:
        found["range_rank"] = float(rank_in_past(percent, closing, bars.day, days=min(known, RANK_DAYS))[-1])
    if regime := int(classify(bars)[-1]):
        found["regime"] = float(regime)
    return found


def _money(c: Candidate, quote: Quote | None, m: dict[str, float], close: float) -> dict[str, float]:
    found = {}
    spreads = [m[name] for name in ("spread", "usual_spread") if name in m]
    if quote is not None:
        spreads.append(quote.spread)
    if spreads:
        commission = MARKETS[c.market].commission_bp / 10_000 * (quote.mid if quote is not None else close)
        found["cost_r"] = (max(spreads) + commission) / m["stop"]
    if c.spec is not None:
        found["min_risk"] = c.spec.min_risk(m["stop"])
    return found


def _objections(
    c: Candidate, quote: Quote | None, m: dict[str, float], bars: Bars, now: datetime
) -> Iterator[str]:
    """Everything that speaks against the market now, in words for the owner."""
    stop, usual = m.get("stop", 0.0), m.get("usual_spread")
    if c.minutes is None:
        yield "nie da sie odczytac swiec"
    elif m["days"] < NEEDED_DAYS:
        yield f"za malo historii: {m['days']:.0f} dni z potrzebnych {NEEDED_DAYS}"
    elif now - (last := from_micros(int(bars.close_time[-1]))) > BARS_AGE:
        yield f"ostatnie swiece sa z {last:%d.%m.%Y}"
    elif stop <= 0:
        yield "ze swiec nie wynika zadna zmiennosc"
    if c.spec is None:
        yield "broker nie podal warunkow kontraktu"
    elif c.spec.trade_mode != _FULL_TRADING:
        yield "broker nie pozwala otwierac pozycji w obie strony"
    if c.quote is None:
        yield "broker nie podal notowania"
    elif quote is None:
        yield f"notowanie sprzed {_span(c.quote.age(now))}"
    elif usual is None:
        yield "nieznany zwykly spread o tej godzinie"
    elif m["spread"] - usual > max(usual, NOTICEABLE * stop):
        yield f"spread {m['spread']:.5g}, a zwykle o tej godzinie {usual:.5g}"
    if m.get("cost_r", 0.0) > MAX_COST:
        yield f"koszt wejscia i wyjscia {m['cost_r']:.3f} R, dozwolone {MAX_COST:.3f} R"
    if "budget" not in m:
        yield "nie wiadomo, ile wolno zaryzykowac"
    elif c.spec is not None and stop > 0 and c.spec.volume_for(c.budget, stop) == 0:
        yield f"najmniejsza pozycja ryzykuje {m['min_risk']:.2f}, dozwolone {c.budget:.2f}"


def _span(age: timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} godz."


# -- storage -------------------------------------------------------------------------------------------


def store(db: Database, rows: Sequence[Row], now: datetime) -> None:
    """Keep a scan. The journal hears of it when the list of eligible markets has changed."""
    chosen = sorted(r.market for r in rows if r.eligible)
    # the table has no column for the lab's name of a market, so the journal remembers it
    choice = {"eligible": chosen, "symbols": {r.symbol: r.market for r in rows}}
    text = f"Rynki nadajace sie teraz do handlu: {', '.join(chosen) or 'zaden'}"
    changed = choice != _last_choice(db)
    with db.write() as con:
        # a clock that was ahead has left scans of a time to come, and they would stay the newest
        con.execute("DELETE FROM scans WHERE ts > ?", (iso(now),))
        con.executemany(
            "INSERT OR REPLACE INTO scans(ts, symbol, eligible, score, metrics, reasons)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (iso(now), r.symbol, r.eligible, r.score, dumps(r.metrics), dumps(list(r.reasons)))
                for r in rows
            ],
        )
        if changed:
            log(con, "collector", "scan", {"message": text, **choice}, now=now, ref="markets")


def _last_choice(db: Database) -> dict[str, Any]:
    found = db.events(kind="scan", ref="markets", limit=1)
    return {name: found[0].payload[name] for name in ("eligible", "symbols")} if found else {}


def latest(db: Database) -> list[Row]:
    rows = db.query(
        "SELECT * FROM scans WHERE ts = (SELECT MAX(ts) FROM scans)"
        " ORDER BY eligible DESC, score DESC, symbol"
    )
    names = _last_choice(db).get("symbols", {})
    return [
        Row(
            names.get(r["symbol"], r["symbol"]),
            r["symbol"],
            bool(r["eligible"]),
            r["score"],
            json.loads(r["metrics"]),
            tuple(json.loads(r["reasons"])),
        )
        for r in rows
    ]


def scanned_at(db: Database) -> datetime | None:
    row = db.one("SELECT MAX(ts) AS ts FROM scans")
    return parse(row["ts"]) if row is not None and row["ts"] else None
