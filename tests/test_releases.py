"""Scheduled releases: the lab and the live desk must stay out of the market at the same moments."""

from datetime import UTC, datetime, timedelta

import numpy as np

from desk.quant.bars import from_micros, resample, to_micros
from desk.quant.strategy import Plan
from desk.releases import Release, Window, avoid, missing, official, windows
from tests.quant.market import random_market


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


def test_official_list_holds_the_known_dates_in_utc():
    known = {(r.time, r.kind) for r in official()}
    assert (utc(2027, 1, 8, 13, 30), "NFP") in known
    assert (utc(2027, 1, 13, 13, 30), "CPI") in known
    assert (utc(2027, 1, 27, 19, 0), "FOMC") in known
    assert (utc(2026, 9, 4, 12, 30), "NFP") in known  # summer time
    assert (utc(2012, 8, 1, 18, 15), "FOMC") in known  # a meeting that began in July
    times = [r.time for r in official()]
    assert times == sorted(times)


def test_every_year_has_its_releases():
    count: dict[tuple[str, int], int] = {}
    for r in official():
        count[r.kind, r.time.year] = count.get((r.kind, r.time.year), 0) + 1
    for year in range(2010, 2028):
        assert count["NFP", year] == (11 if year == 2025 else 12)  # the 2025 shutdown cancelled one
        assert count["CPI", year] == (11 if year == 2025 else 12)
        assert count["FOMC", year] == (7 if year == 2020 else 8)


def test_windows_open_an_hour_early_and_last_longer_after_the_fed():
    (jobs,) = windows([Release(utc(2027, 1, 8, 13, 30), "NFP")])
    assert (jobs.start, jobs.flat, jobs.stop) == (
        utc(2027, 1, 8, 12, 30), utc(2027, 1, 8, 13, 20), utc(2027, 1, 8, 14, 0),
    )  # fmt: skip
    (fed,) = windows([Release(utc(2027, 1, 27, 19, 0), "FOMC")])
    assert fed.stop == utc(2027, 1, 27, 20, 30)  # the press conference starts half an hour after


def test_missing_reports_a_calendar_that_ends_too_early():
    now = utc(2026, 12, 22, 12, 0)
    assert missing(official(), now) == []
    only_fed = [r for r in official() if r.kind == "FOMC"]
    assert [m.split()[0] for m in missing(only_fed, now)] == ["NFP", "CPI"]
    assert "FOMC" in " ".join(missing(official(), utc(2027, 12, 20, 12, 0)))


def test_avoid_drops_entries_in_the_window_and_shortens_earlier_positions():
    bars = resample(random_market(days=3), "X", 15)
    n = len(bars)
    release = from_micros(int(bars.close_time[n // 2])) + timedelta(minutes=5)
    window = Window(release - timedelta(hours=1), release - timedelta(minutes=10), release, "NFP")
    plan = Plan.idle(n)
    side = np.ones(n, dtype=np.int64)
    hold = bars.close_time + 4 * 3600 * 1_000_000
    wished = Plan(side, np.ones(n), plan.target, hold, plan.exit_long, plan.exit_short)

    result = avoid(bars, wished, [window])

    start, flat, stop = map(to_micros, (window.start, window.flat, window.stop))
    inside = (bars.close_time >= start) & (bars.close_time < stop)
    assert inside.any()
    assert (result.side[inside] == 0).all()
    assert (result.side[~inside] == 1).all()
    before = (bars.close_time < start) & (hold > flat)
    assert before.any()
    assert (result.hold_until[before] == flat).all()
    untouched = ~inside & ~before
    assert (result.hold_until[untouched] == hold[untouched]).all()


def test_avoid_without_windows_changes_nothing():
    bars = resample(random_market(days=2), "X", 15)
    plan = Plan.idle(len(bars))
    assert avoid(bars, plan, []) is plan
