"""How far away the stops of the admitted strategies stood: measured once, published, read by the doctor."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from desk.clock import is_session
from desk.data.barstore import BarStore
from desk.lab import cli, report, stops
from desk.lab.study import Study
from desk.lab.universe import trials
from tests.wishes import published as publish

RESEARCH = Path(__file__).parents[2] / "research"


# -- the published file ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def study() -> report.LabReport:
    found = report.load(RESEARCH / "results.json")
    assert found is not None
    return found


@pytest.fixture(scope="module")
def known(study) -> stops.Stops:
    found = stops.load(RESEARCH / "stops.json", study)
    assert found is not None, "research/stops.json belongs to another study: run desk lab stops"
    return found


def test_the_published_file_counts_the_signals_of_the_published_study(study, known):
    months = ((known.end - known.start).days + 1) / 365.25 * 12
    admitted = [t for t in study.trials if t.verdict != "REJECTED"]
    assert admitted
    for trial in admitted:
        assert (known.start, known.end) == (trial.holdout.start, trial.holdout.end)
        mine = [s for s in known.signals if s.trial == trial.id]
        assert [s.symbol for s in mine] == trial.symbols
        assert sum(s.monthly for s in mine) * months == pytest.approx(trial.holdout.trades, abs=0.1)


def test_the_published_stops_are_those_that_the_strategies_ask_for(known):
    """One family always takes the same share of the daily range, another one keeps it between two shares."""
    for found in known.signals:
        assert len(found.stops) == stops.STEPS
        assert found.stops == sorted(found.stops)
        assert found.stops[0] > 0
        if found.trial.startswith("noise"):
            assert set(found.stops) == {0.4}
        if found.trial.startswith("breakout"):
            assert 0.2 <= found.stops[0] <= found.stops[-1] <= 0.5


def test_the_published_spreads_are_those_that_the_study_paid(known):
    """The indices get their ask price from the other published file, gold has a real one."""
    assert known.spreads.keys() == {s.symbol for s in known.signals}
    given = cli.profiles()
    for symbol, spread in known.spreads.items():
        assert len(spread) == 24
        if symbol in given:
            assert [bp for h, bp in enumerate(spread) if h != 17] == [
                bp for h, bp in enumerate(given[symbol].bp) if h != 17
            ]  # at 17 in New York the American indices do not trade
    assert 1 < min(known.spreads["XAUUSD"]) < max(known.spreads["XAUUSD"]) < 3


# -- measuring ------------------------------------------------------------------------------------


def one_bar_a_day(first: date, ranges: list[float]) -> pl.DataFrame:
    """A market of 2000 dollars with one minute at noon in New York, whose range is that of the whole day."""
    days = [d for i in range(3 * len(ranges)) if is_session(d := first + timedelta(days=i))][: len(ranges)]
    frame = pl.DataFrame({"t": [datetime(d.year, d.month, d.day, 17, tzinfo=UTC) for d in days], "r": ranges})
    bid = dict.fromkeys(("bo", "bl", "bc"), pl.lit(2000.0)) | {"bh": 2000.0 + pl.col("r")}
    ask = {f"a{name[1]}": price + 0.2 for name, price in bid.items()}
    return frame.select("t", **bid, **ask, sp=0.2, n=1)


def sealed(days: list[date], trades: list[tuple[str, date, float]]) -> Study:
    """What the study has stored of its sealed period: for every trade its strategy, its day and its stop."""
    frame = pl.DataFrame(
        [{"trial": t, "symbol": "XAUUSD", "day": d.toordinal(), "stop": far} for t, d, far in trades]
    )
    ordinals = np.array([d.toordinal() for d in days])
    return Study(sorted({t for t, *_ in trades}), ordinals, {}, np.zeros((len(days), 1), np.int64), {}, frame)


def test_a_stop_counts_in_the_average_daily_range_of_its_own_day(tmp_path):
    store, first = BarStore(tmp_path / "bars"), date(2024, 1, 2)
    store.write("histdata", "XAUUSD", one_bar_a_day(date(2023, 12, 4), [10.0] * 40 + [20.0] * 60))
    calm, wild = date(2024, 1, 10), date(2024, 4, 10)
    trial = next(t for t in trials() if t.id == "trend-8366-gold")
    publish({trial: "EXPERIMENT"}, tmp_path)
    found = report.load(tmp_path / "research" / "results.json")
    trades = [(trial.id, calm, 5.0), (trial.id, wild, 5.0), (trial.id, wild, 6.0), ("another", wild, 99.0)]
    measured = stops.measure(store, found, sealed([first, date(2024, 4, 30)], trades))
    assert (measured.code, measured.start, measured.end) == (found.code, first, date(2024, 4, 30))
    [mine] = measured.signals
    assert (mine.trial, mine.symbol) == (trial.id, "XAUUSD")
    assert (mine.stops[0], mine.stops[10], mine.stops[-1]) == (0.25, 0.3, 0.5)
    assert mine.monthly == pytest.approx(3 / 3.94, abs=0.01)
    assert measured.spreads == {"XAUUSD": [1.0] * 24}  # 0.20 of 2000, and no other hour is known


def test_a_strategy_without_any_signal_keeps_its_place(tmp_path):
    store = BarStore(tmp_path / "bars")
    store.write("histdata", "XAUUSD", one_bar_a_day(date(2023, 12, 4), [10.0] * 60))
    quiet, busy = [t for t in trials() if t.id in ("trend-0994-gold", "trend-8366-gold")]
    publish({quiet: "APPROVED", busy: "EXPERIMENT"}, tmp_path)
    found = report.load(tmp_path / "research" / "results.json")
    days = [date(2024, 1, 2), date(2024, 1, 31)]
    measured = stops.measure(store, found, sealed(days, [(busy.id, days[1], 5.0)]))
    assert [(s.trial, s.stops[:1], s.share(9.0)) for s in measured.signals] == [
        (quiet.id, [], 0.0),
        (busy.id, [0.5], 1.0),
    ]


def test_the_share_of_the_signals_that_fit():
    """Two thirds of the stops stand at 0.2 of the daily range, the others up to 0.3."""
    found = stops.Signals(trial="x", symbol="XAUUSD", monthly=10, stops=[0.2, 0.2, 0.2, 0.3])
    assert [found.share(reach) for reach in (0.0, 0.19, 0.2, 0.25, 0.3, 5.0)] == pytest.approx(
        [0.0, 0.0, 2 / 3, 5 / 6, 1.0, 1.0]
    )


# -- the file and the study it belongs to ---------------------------------------------------------


def test_a_file_of_another_study_does_not_count(tmp_path, study, known):
    path = tmp_path / "stops.json"
    assert stops.load(path, study) is None  # nobody has made it yet
    report.save(known, path)
    assert stops.load(path, study) == known
    assert stops.load(path, study.model_copy(update={"code": "inny"})) is None

    def with_verdict(old: str, new: str) -> report.LabReport:
        n = next(n for n, t in enumerate(study.trials) if t.verdict == old)
        changed = study.trials[n].model_copy(update={"verdict": new})
        return study.model_copy(update={"trials": [*study.trials[:n], changed, *study.trials[n + 1 :]]})

    assert stops.load(path, with_verdict("EXPERIMENT", "REJECTED")) is None
    assert stops.load(path, with_verdict("REJECTED", "EXPERIMENT")) is None
    assert stops.load(path, with_verdict("EXPERIMENT", "APPROVED")) == known
    path.write_text(path.read_text("utf-8")[:-20], encoding="utf-8")
    assert stops.load(path, study) is None


@pytest.mark.parametrize("day", [None, [1.0] * 23])
def test_a_file_without_the_costs_of_a_market_does_not_count(tmp_path, study, known, day):
    lacking = {s: hours for s, hours in known.spreads.items() if s != "XAUUSD"} | (
        {"XAUUSD": day} if day else {}
    )
    path = tmp_path / "stops.json"
    report.save(known.model_copy(update={"spreads": lacking}), path)
    assert stops.load(path, study) is None
