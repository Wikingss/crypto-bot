"""The scanner measures; it does not predict. Every expected number is computed here in another way."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from desk import scanner
from desk.data.schema import BAR_SCHEMA
from desk.domain import Quote
from desk.quant.regime import Regime
from desk.scanner import Candidate, Row
from desk.store.db import Database
from tests.quant.market import random_market
from tests.test_domain import gold

NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # a Wednesday, 10:00 in New York
NEW_YORK = "America/New_York"


@pytest.fixture(scope="module")
def minutes() -> pl.DataFrame:
    """Two months of a market near 2000 with a spread of 0.30."""
    return random_market(days=60, seed=3, start=NOW - timedelta(days=60))


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.db") as database:
        yield database


def candidate(bars: pl.DataFrame, **changes) -> Candidate:
    bid = float(bars["bc"][-1]) if bars.height else 2000.0
    base = Candidate(
        market="XAUUSD",
        symbol="XAUUSD.x",
        spec=gold(),
        quote=Quote("XAUUSD.x", bid, bid + 0.3, NOW - timedelta(seconds=2)),
        minutes=bars,
        budget=1000.0,
    )
    return replace(base, **changes)


def only(c: Candidate, now: datetime = NOW) -> Row:
    (row,) = scanner.scan([c], now)
    return row


def daily_range(minutes: pl.DataFrame, days: int = 14) -> float:
    """Mean range of the last finished trading days, which begin at 17:00 New York."""
    day = pl.col("t").dt.convert_time_zone(NEW_YORK).dt.replace_time_zone(None).dt.offset_by("7h").dt.date()
    ranges = minutes.group_by(day.alias("day")).agg(pl.col("bh").max() - pl.col("bl").min()).sort("day")
    return float(ranges["bh"][-days - 1 : -1].mean())


def with_spread(minutes: pl.DataFrame, spread: pl.Expr) -> pl.DataFrame:
    return minutes.with_columns(spread.alias("sp").cast(pl.Float64)).select(list(BAR_SCHEMA))


HOUR = pl.col("t").dt.convert_time_zone(NEW_YORK).dt.hour()
RECENT = pl.col("t") >= NOW - timedelta(minutes=30)


# -- the numbers ---------------------------------------------------------------------------------------


def test_a_cheap_market_that_fits_the_account_is_eligible(minutes):
    row = only(candidate(minutes))
    stop = 0.4 * daily_range(minutes)
    assert (row.market, row.symbol, row.eligible, row.reasons) == ("XAUUSD", "XAUUSD.x", True, ())
    assert row.metrics["stop"] == pytest.approx(stop)
    assert row.metrics["spread"] == pytest.approx(0.3)
    assert row.metrics["usual_spread"] == pytest.approx(0.3)
    assert row.metrics["spread_ratio"] == pytest.approx(1.0)
    assert row.metrics["cost_r"] == pytest.approx(0.3 / stop)
    assert row.metrics["range_pct"] == pytest.approx(100 * daily_range(minutes) / minutes["bc"][-1])
    assert row.metrics["min_risk"] == pytest.approx(stop)  # 0.01 lot of 100 ounces is one ounce
    assert row.metrics["budget"] == 1000.0
    assert row.metrics["regime"] in {float(r) for r in Regime if r is not Regime.UNKNOWN}


def test_the_commission_belongs_to_the_cost(minutes):
    # typical raw account for currencies: 0.6 basis points for the round trip
    free, paid = only(candidate(minutes)), only(candidate(minutes, market="EURUSD"))
    commission = 0.6 / 10_000 * (minutes["bc"][-1] + 0.15)
    assert paid.metrics["cost_r"] - free.metrics["cost_r"] == pytest.approx(
        commission / free.metrics["stop"], rel=1e-6
    )


def test_the_spread_is_compared_with_the_same_hour_of_other_days(minutes):
    nights = with_spread(minutes, pl.when(HOUR == 9).then(0.3).otherwise(0.7))
    row = only(candidate(nights))  # at 10:00 sharp the last minutes belong to the hour before
    assert row.metrics["usual_spread"] == pytest.approx(0.3)
    assert row.eligible
    evening = NOW.replace(hour=1)  # 20:00 in New York
    seen = nights.filter(pl.col("t") < evening)
    quote = Quote("XAUUSD.x", 2000.0, 2000.7, evening)
    row = only(candidate(seen, quote=quote), evening)
    assert row.metrics["usual_spread"] == pytest.approx(0.7)
    assert row.metrics["spread_ratio"] == pytest.approx(1.0)
    assert row.eligible


def test_the_activity_rank_is_the_share_of_250_days_that_were_not_more_active():
    # wild in the first year, then calmer: the days before the last 250 must not count
    bars = random_market(days=560, seed=5, start=NOW - timedelta(days=560), every="5m")
    wild = pl.col("t") < NOW - timedelta(days=380)
    bars = bars.with_columns(pl.when(wild).then(pl.col("bh") + 40).otherwise(pl.col("bh")).alias("bh"))
    day = pl.col("t").dt.convert_time_zone(NEW_YORK).dt.replace_time_zone(None).dt.offset_by("7h").dt.date()
    days = (
        bars.group_by(day.alias("day"))
        .agg(pl.col("bh").max() - pl.col("bl").min(), pl.col("bc").last())
        .sort("day")
        .with_columns(pl.col("bh").shift(1).rolling_mean(14).alias("adr") / pl.col("bc"))
    )
    percent = days["adr"].to_list()
    expected = sum(p <= percent[-1] for p in percent[-251:-1]) / 250
    assert 0 < expected < 1
    for enough in (bars, bars.filter(pl.col("t") >= NOW - scanner.HISTORY)):
        assert only(candidate(enough)).metrics["range_rank"] == pytest.approx(expected)


def test_a_short_history_has_no_activity_rank(minutes):
    # two months hold about 43 trading days, 14 of them are needed for the first average
    row = only(candidate(minutes))
    assert row.eligible
    assert "range_rank" not in row.metrics
    assert row.score == pytest.approx(60 * (1 - row.metrics["cost_r"] / 0.10))


def test_the_score_is_60_percent_cheapness_and_40_percent_activity():
    year = random_market(days=300, seed=5, start=NOW - timedelta(days=300))
    row = only(candidate(year))
    cheap = 1 - row.metrics["cost_r"] / 0.10
    assert row.score == pytest.approx(60 * cheap + 40 * row.metrics["range_rank"])
    assert 0 <= row.score <= 100


def test_gold_gets_no_bonus(minutes):
    as_gold, as_silver = only(candidate(minutes)), only(candidate(minutes, market="XAGUSD"))
    assert as_gold.score == as_silver.score


def test_the_running_day_does_not_change_the_stop(minutes):
    before = only(candidate(minutes))
    last = pl.col("t") >= NOW - timedelta(minutes=10)
    jump = minutes.with_columns(pl.when(last).then(pl.col("bh") + 500).otherwise(pl.col("bh")).alias("bh"))
    row = only(candidate(jump))
    assert row.metrics["stop"] == before.metrics["stop"]
    assert row.metrics["regime"] == Regime.HIGH_VOLATILITY


def test_an_unfinished_quarter_is_not_looked_at(minutes):
    before = only(candidate(minutes))
    crash = minutes.tail(7).with_columns(
        pl.col("t") + timedelta(minutes=7), *(pl.col(c) - 500 for c in ("bo", "bh", "bl", "bc"))
    )
    row = only(candidate(pl.concat([minutes, crash])), NOW + timedelta(minutes=7))
    for name in ("stop", "range_pct", "regime"):
        assert row.metrics[name] == before.metrics[name]


# -- every "no" has a reason ---------------------------------------------------------------------------


def refused(row: Row, *words: str) -> None:
    assert not row.eligible
    assert len(row.reasons) == 1, row.reasons
    assert row.reasons[0].isascii()
    for word in words:
        assert word in row.reasons[0]


def test_too_little_history(minutes):
    fresh = minutes.filter(pl.col("t") >= NOW - timedelta(days=15))
    refused(only(candidate(fresh)), "historii", "16")


def test_the_first_day_is_never_trusted_because_it_may_be_cut(minutes):
    """Sixteen trading days: a cut one, the fourteen behind the average, and today."""
    begin = datetime(2026, 11, 25, 20, 0, tzinfo=UTC)  # two hours before that day ends in New York
    sixteen = minutes.filter(pl.col("t") >= begin)
    row = only(candidate(sixteen))
    assert row.eligible
    assert row.metrics["days"] == 16
    assert row.metrics["stop"] == pytest.approx(0.4 * daily_range(minutes))
    fifteen = minutes.filter(pl.col("t") >= begin + timedelta(days=1))
    refused(only(candidate(fifteen)), "historii")


def test_a_minimum_lot_that_is_too_big(minutes):
    row = only(candidate(minutes, budget=2.5))
    refused(row, "najmniejsza pozycja", f"{row.metrics['min_risk']:.2f}", "2.50")


def test_the_smallest_affordable_budget_is_enough(minutes):
    needed = only(candidate(minutes)).metrics["min_risk"]
    assert only(candidate(minutes, budget=needed * 1.001)).eligible
    refused(only(candidate(minutes, budget=needed * 0.999)), "najmniejsza pozycja")


@pytest.mark.parametrize("budget", [0.0, -5.0, math.nan])
def test_an_unknown_budget_is_never_enough(minutes, budget):
    row = only(candidate(minutes, budget=budget))
    refused(row, "nie wiadomo")
    assert "budget" not in row.metrics


def test_costs_above_a_tenth_of_the_risk(minutes):
    stop = 0.4 * daily_range(minutes)
    for share, fine in ((0.099, True), (0.101, False)):
        wide = share * stop
        quote = Quote("XAUUSD.x", 2000.0, 2000.0 + wide, NOW)
        row = only(candidate(with_spread(minutes, pl.lit(wide)), quote=quote))
        assert row.eligible is fine
        if not fine:
            refused(row, "koszt", "0.10")
            assert row.score == 0.0 + 40 * row.metrics.get("range_rank", 0.0)


def test_a_spread_more_than_twice_the_usual_one(minutes):
    for factor, fine in ((1.9, True), (2.1, False)):
        now_wide = with_spread(minutes, pl.when(RECENT).then(0.3 * factor).otherwise(0.3))
        row = only(candidate(now_wide))
        assert row.eligible is fine
        if not fine:
            refused(row, "spread", "0.63", "0.3")


def test_an_account_without_spread_is_not_refused_for_a_tick(minutes):
    stop = 0.4 * daily_range(minutes)
    for recent, fine in ((0.005 * stop, True), (0.02 * stop, False)):
        raw = with_spread(minutes, pl.when(RECENT).then(recent).otherwise(0.0))
        row = only(candidate(raw, quote=Quote("XAUUSD.x", 2000.0, 2000.0 + recent, NOW)))
        assert row.eligible is fine
        assert row.metrics["usual_spread"] == 0.0
        assert "spread_ratio" not in row.metrics


def test_a_single_wide_quote_is_a_cost_but_no_reason(minutes):
    """Brokers store the smallest spread of a minute, so one quote is often twice that without any trouble."""
    quote = Quote("XAUUSD.x", 2000.0, 2000.75, NOW)
    row = only(candidate(minutes, quote=quote))
    assert row.eligible
    assert row.metrics["spread"] == pytest.approx(0.3)
    assert row.metrics["cost_r"] == pytest.approx(0.75 / row.metrics["stop"])


def test_the_quote_decides_when_the_last_minutes_are_missing(minutes):
    gap = minutes.filter(pl.col("t") < NOW - timedelta(hours=3))
    quote = Quote("XAUUSD.x", 2000.0, 2000.75, NOW)
    refused(only(candidate(gap, quote=quote)), "spread 0.75")


def test_no_usual_spread_at_this_hour(minutes):
    silent = minutes.filter(HOUR != 9)
    refused(only(candidate(silent)), "zwykly spread")


def test_no_quote_or_an_old_one(minutes):
    refused(only(candidate(minutes, quote=None)), "notowania")
    old = Quote("XAUUSD.x", 2000.0, 2000.3, NOW - timedelta(minutes=42))
    asleep = minutes.filter(pl.col("t") < old.time)
    row = only(candidate(asleep, quote=old))
    refused(row, "notowanie", "42 min")
    assert "spread" not in row.metrics  # an old spread is not the spread of now
    assert row.metrics["cost_r"] == pytest.approx(0.3 / row.metrics["stop"])  # what it usually costs
    weekend = replace(old, time=NOW - timedelta(hours=50))
    refused(only(candidate(asleep, quote=weekend)), "notowanie", "50 godz.")


def test_no_contract_terms(minutes):
    row = only(candidate(minutes, spec=None))
    refused(row, "warunkow kontraktu")
    assert "min_risk" not in row.metrics
    assert "cost_r" in row.metrics


def test_old_bars_look_old(minutes):
    later = NOW + timedelta(days=9)
    quote = Quote("XAUUSD.x", 2000.0, 2000.3, later)
    refused(only(candidate(minutes, quote=quote), later), "16.12.2026")


def test_a_market_that_has_been_silent_for_months(minutes):
    row = only(candidate(minutes, quote=None), NOW + timedelta(days=60))
    assert row.reasons == ("ostatnie swiece sa z 16.12.2026", "broker nie podal notowania")
    assert not row.metrics.keys() & {"spread", "usual_spread", "cost_r", "range_rank"}
    assert row.score == 0


def test_a_market_without_any_bars():
    row = only(candidate(pl.DataFrame(schema=BAR_SCHEMA)))
    assert not row.eligible
    assert "historii" in row.reasons[0]
    assert row.score == 0
    assert row.metrics["days"] == 0


def test_a_price_that_never_moves_has_no_stop(minutes):
    flat = minutes.with_columns(pl.lit(2000.0).alias(c) for c in ("bo", "bh", "bl", "bc"))
    row = only(candidate(flat))
    refused(row, "zmiennosc")
    assert "regime" not in row.metrics
    assert "cost_r" not in row.metrics


@pytest.mark.parametrize("age", [timedelta(minutes=1), timedelta(days=5, hours=1)], ids=["now", "days ago"])
@pytest.mark.parametrize(
    ("column", "value"),
    [
        *((c, v) for c in ("bo", "bh", "bl", "bc") for v in (math.nan, math.inf, 0.0, -1.0, 1e308, 1e-308)),
        *(("sp", v) for v in (math.nan, math.inf, -0.3, 1e308)),
    ],
)
def test_a_bar_with_an_impossible_price_counts_as_a_minute_without_quotes(minutes, column, value, age):
    """A damaged file can hold any number, and one of them would spoil every average of three weeks."""
    bar = pl.col("t") == NOW - age
    broken = minutes.with_columns(pl.when(bar).then(value).otherwise(column).alias(column))
    assert_frame_equal(broken.filter(~bar), minutes.filter(~bar))
    without = minutes.filter(~bar)
    assert without.height == minutes.height - 1
    quote = candidate(minutes).quote
    assert only(candidate(broken, quote=quote)) == only(candidate(without, quote=quote))


def test_bars_that_cannot_be_read_are_not_called_a_short_history(minutes):
    row = only(candidate(minutes, minutes=None))
    assert not row.eligible
    assert row.reasons[0] == "nie da sie odczytac swiec"
    assert "historii" not in "".join(row.reasons)
    assert row.score == 0


@pytest.mark.parametrize("mode", [0, 1, 2, 3])  # disabled, long only, short only, close only
def test_a_market_on_which_the_broker_allows_no_new_positions(minutes, mode):
    refused(only(candidate(minutes, spec=replace(gold(), trade_mode=mode))), "broker nie pozwala")


def test_every_reason_is_listed_and_every_number_is_finite(minutes):
    wide = with_spread(minutes, pl.when(RECENT).then(5.0).otherwise(0.3))
    row = only(candidate(wide, budget=0.5, quote=Quote("XAUUSD.x", 2000.0, 2005.0, NOW)))
    assert len(row.reasons) == 3
    assert all(math.isfinite(v) for v in row.metrics.values())


def test_the_best_market_comes_first(minutes):
    cheap = candidate(minutes, market="XAGUSD", symbol="SILVER")
    dear = candidate(minutes, quote=Quote("x", 2000.0, 2000.6, NOW))
    closed = candidate(minutes, market="SPXUSD", symbol="US500", quote=None)
    same = candidate(minutes, market="EURJPY", symbol="AAA")
    rows = scanner.scan([closed, dear, cheap], NOW)
    assert [r.symbol for r in rows] == ["SILVER", "XAUUSD.x", "US500"]
    assert [r.eligible for r in rows] == [True, True, False]
    rows = scanner.scan([replace(cheap, symbol="b"), replace(cheap, symbol="a"), same], NOW)
    assert [r.symbol for r in rows[:2]] == ["a", "b"]


# -- storage -------------------------------------------------------------------------------------------


def test_a_scan_comes_back_as_it_was_stored(db, minutes):
    rows = scanner.scan(
        [
            candidate(minutes),
            candidate(minutes, market="EURUSD", symbol="Euro/Dollar by hand", quote=None),  # no known name
        ],
        NOW,
    )
    scanner.store(db, rows, NOW)
    assert scanner.latest(db) == rows
    assert scanner.scanned_at(db) == NOW


def test_only_the_newest_scan_counts(db, minutes):
    scanner.store(db, scanner.scan([candidate(minutes), candidate(minutes, symbol="old")], NOW), NOW)
    newer = scanner.scan([candidate(minutes, budget=1.0)], NOW)
    scanner.store(db, newer, NOW + timedelta(hours=1))
    assert scanner.latest(db) == newer
    assert len(db.query("SELECT * FROM scans")) == 3  # the older one is kept


def test_a_scan_of_a_clock_that_was_ahead_gives_way_to_the_next_one(db, minutes):
    scanner.store(db, scanner.scan([candidate(minutes)], NOW), NOW + timedelta(days=400))
    newer = scanner.scan([candidate(minutes, budget=1.0)], NOW)
    scanner.store(db, newer, NOW)
    assert scanner.latest(db) == newer
    assert scanner.scanned_at(db) == NOW


def test_before_the_first_scan_there_is_nothing(db):
    assert scanner.latest(db) == []
    assert scanner.scanned_at(db) is None


def test_the_stored_row_can_be_read_without_this_module(db, minutes):
    scanner.store(db, scanner.scan([candidate(minutes, budget=1.0)], NOW), NOW)
    stored = db.one("SELECT * FROM scans")
    assert stored["symbol"] == "XAUUSD.x"
    assert stored["eligible"] == 0
    assert all(isinstance(v, float) for v in json.loads(stored["metrics"]).values())
    assert len(json.loads(stored["reasons"])) == 1


def test_the_journal_notes_a_scan_only_when_the_choice_of_markets_changes(db, minutes):
    good, bad = candidate(minutes), candidate(minutes, quote=None)
    for hour, c in enumerate((good, good, bad, bad, good)):
        scanner.store(db, scanner.scan([c], NOW), NOW + timedelta(hours=hour))
    events = db.events(kind="scan")
    assert [e.payload["eligible"] for e in reversed(events)] == [["XAUUSD"], [], ["XAUUSD"]]
    assert all(e.payload["message"].isascii() and e.severity == "info" for e in events)
    assert "XAUUSD" in events[0].payload["message"]
