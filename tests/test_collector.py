"""The collector on the real adapter: a stand-in terminal and internet, a real store, a real database."""

import io
import os
import re
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from desk import board, calendar_feed, scanner
from desk.broker.base import BrokerError
from desk.broker.mt5 import Mt5Broker
from desk.collector import Collector, run
from desk.config import BrokerSettings
from desk.context import Context, open_context
from desk.data.barstore import BarStore
from desk.data.schema import UTC_TIME
from desk.domain import Quote
from desk.markets import MARKETS
from desk.store.db import Database, Event, parse
from tests.broker.fake_mt5 import FakeMt5, ManualClock
from tests.quant.market import random_market
from tests.test_calendar_feed import FED, FOREXFACTORY, Web, offline, ok

NOW = datetime(2026, 12, 22, 15, 0, 30, tzinfo=UTC)  # a Tuesday, 10:00 in New York
END = NOW.replace(second=0)
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
#: Longest period that may be asked for without a sign of life just before.
LONG = timedelta(days=5)
BOTH = ("EURUSD", "XAUUSD")


class Watched(Mt5Broker):
    """The real adapter. It remembers the questions for minutes and how the collector looked just then."""

    def __init__(self, db: Database, clock: ManualClock, api: FakeMt5) -> None:
        super().__init__(BrokerSettings(), clock, api)
        self.db, self.clock = db, clock
        self.asked: list[tuple[str, datetime, datetime]] = []
        self.silent: list[str] = []
        """Long questions that were asked without a warning to the supervisor."""
        self.slowness = timedelta(0)
        """What one long question takes."""
        self.broken: dict[str, BaseException] = {}
        """What goes wrong when the minutes of a symbol are read."""
        self.windows: list[int] = []
        """Number of quiet windows that the trader could read when minutes were asked for."""
        self.beats: list[tuple[str, timedelta]] = []
        """State and age of the sign of life when quotes were asked for."""

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        if symbol in self.broken:
            raise self.broken[symbol]
        self.asked.append((symbol, start, end))
        self.windows.append(len(self.db.query("SELECT id FROM blackouts")))
        if end - start > LONG:
            beat = board.beats(self.db).get("collector")
            if beat is None or (beat.status, beat.time) != ("busy", self.clock.now()):
                self.silent.append(symbol)
            self.clock.time += self.slowness
        return super().minutes(symbol, start, end)

    def quote(self, symbol: str) -> Quote:
        beat = board.beats(self.db)["collector"]
        self.beats.append((beat.status, self.clock.now() - beat.time))
        return super().quote(symbol)


class World:
    """Everything around the collector. `start` is a new process that finds the files of the last one."""

    def __init__(self, folder: Path, web: Web, db: Database) -> None:
        self.clock, self.web, self.db = ManualClock(NOW), web, db
        self.api = FakeMt5(self.clock)
        self.store = BarStore(folder / "bars")
        self.broker = Watched(db, self.clock, self.api)
        self.broker.connect()
        self.clock.time = NOW

    def start(self, *markets: str, **symbols: str) -> Collector:
        """With gold, or with the given markets; `XAUUSD="GOLD.x"` gives the broker's name as well."""
        names = {m: m for m in markets} | symbols or {"XAUUSD": "XAUUSD"}
        return Collector(self.broker, self.store, self.db, self.clock, names, self.web.client, lambda: 100.0)

    def bars(self, market: str = "XAUUSD") -> pl.DataFrame:
        return self.store.load("broker", market)

    def assert_complete(self, start: datetime, end: datetime, market: str = "XAUUSD") -> None:
        """The store holds exactly the finished minutes that the broker shows, each of them once."""
        truth = Mt5Broker.minutes(self.broker, market, start, end)
        assert truth.height > 0
        assert_frame_equal(self.bars(market), truth)

    def errors(self, severity: str = "") -> list[Event]:
        """Journal entries about failures, oldest first."""
        found = reversed(self.db.events(kind="error"))
        return [e for e in found if not severity or e.severity == severity]

    @property
    def beat(self) -> board.Beat:
        return board.beats(self.db)["collector"]

    def let_pass(self, collector: Collector, minutes: int) -> None:
        """Whole minutes with one look in each of them."""
        for _ in range(minutes):
            self.clock.advance(minutes=1)
            collector.step()


@pytest.fixture
def web() -> Iterator[Web]:
    web = Web()
    with web.client:
        yield web


@pytest.fixture
def world(tmp_path: Path, web: Web) -> Iterator[World]:
    with Database(tmp_path / "desk.db") as db:
        yield World(tmp_path, web, db)


# -- minute bars -----------------------------------------------------------------------------------


def test_the_first_start_stores_the_last_30_days_of_finished_minutes(world):
    world.start(*BOTH).step()
    for market in ("XAUUSD", "EURUSD"):
        world.assert_complete(END - 30 * DAY, END, market)
        assert world.bars(market)["t"].max() == END - MINUTE  # the running minute is not finished


def test_bars_are_kept_under_the_name_of_the_lab(world):
    world.api.add("GOLD.x", 3600.0)
    world.start(XAUUSD="GOLD.x").step()
    assert [p.name for p in (world.store.root / "broker").iterdir()] == ["XAUUSD"]
    assert {symbol for symbol, _, _ in world.broker.asked} == {"GOLD.x"}


def test_every_minute_adds_the_one_that_has_ended(world):
    collector = world.start()
    collector.step()
    questions = len(world.broker.asked)
    world.clock.advance(seconds=25)
    collector.step()  # still the same minute: nothing new can have ended
    assert len(world.broker.asked) == questions
    world.clock.advance(seconds=5)
    collector.step()
    assert world.bars()["t"].max() == END
    recent = [start for _, start, end in world.broker.asked[questions:] if end == END + MINUTE]
    assert recent == [END + MINUTE - 2 * HOUR]  # little to ask, because this happens every minute


def test_a_minute_that_the_broker_corrects_later_is_corrected_here(world):
    prices = random_market(days=32, start=END - 31 * DAY)
    world.api.history("XAUUSD", prices)
    collector = world.start()
    collector.step()
    wrong = pl.col("t") == END - 90 * MINUTE
    fixed = prices.with_columns(pl.when(wrong).then(pl.col("bh") + 7).otherwise(pl.col("bh")).alias("bh"))
    world.api.history("XAUUSD", fixed)
    world.let_pass(collector, 1)
    before, after = (f.filter(wrong)["bh"][0] for f in (prices, world.bars()))
    assert after == before + 7


def test_nothing_is_written_when_nothing_is_new(world):
    world.api.first_bar = NOW - 40 * DAY
    collector = world.start(*BOTH)
    world.clock.time = NOW + 4 * DAY  # a Saturday
    collector.step()
    world.let_pass(collector, 3)
    files = {p: p.stat().st_mtime_ns for p in world.store.root.rglob("*.parquet")}
    assert len(files) == 4
    world.let_pass(collector, 3)
    assert {p: p.stat().st_mtime_ns for p in world.store.root.rglob("*.parquet")} == files


def test_a_symbol_without_quotes_is_asked_for_the_last_days_only(world):
    """A delisted one, for example. A long question for it would keep the others waiting every minute."""
    world.api.history("EURUSD", random_market(days=20, start=END - 31 * DAY))
    collector = world.start("EURUSD")
    collector.step()
    world.let_pass(collector, 3)
    _, start, end = world.broker.asked[-1]
    assert end - start <= 4 * DAY + MINUTE


def outage(world: World, length: timedelta, start: datetime = END, market: str = "XAUUSD") -> pl.DataFrame:
    """The terminal gets nothing for so long, from now on by default. Returns what it will have missed."""
    prices = random_market(days=60, start=END - 31 * DAY)
    missed = pl.col("t").is_between(start, start + length, closed="left")
    world.api.history(market, prices.filter(~missed))
    return prices


@pytest.mark.parametrize("length", [5 * HOUR, 3 * DAY])
def test_minutes_missed_during_an_outage_are_fetched_afterwards(world, length):
    prices = outage(world, length)
    collector = world.start()
    collector.step()
    world.let_pass(collector, 2)
    world.clock.time = NOW + length
    collector.step()
    assert world.bars()["t"].max() < END
    world.api.history("XAUUSD", prices)
    world.let_pass(collector, 1)
    missed = prices.filter(pl.col("t").is_between(END, END + length + MINUTE, closed="left"))["t"]
    assert missed.is_in(world.bars()["t"].implode()).all()


def test_a_gap_that_the_terminal_fills_late_is_closed_within_six_hours(world):
    """After an outage the terminal shows the newest bars first and downloads the missed ones later."""
    prices = outage(world, 5 * HOUR)
    collector = world.start()
    collector.step()
    world.clock.time = NOW + 5 * HOUR + 10 * MINUTE
    collector.step()
    assert world.bars()["t"].max() == END + 5 * HOUR + 9 * MINUTE
    world.api.history("XAUUSD", prices)
    world.let_pass(collector, 1)
    world.clock.time = NOW + 11 * HOUR + 11 * MINUTE
    collector.step()
    kept = world.bars().filter(pl.col("t") >= END)["t"]
    assert kept.to_list() == prices.filter(pl.col("t").is_between(END, kept[-1]))["t"].to_list()


@pytest.mark.parametrize("pause", [3 * MINUTE, 45 * DAY])
def test_a_new_process_goes_on_from_the_last_stored_minute(world, pause):
    world.start().step()
    world.clock.time = NOW + pause
    world.start().step()
    world.assert_complete(END - 30 * DAY, END + pause)


def test_the_past_that_the_scanner_needs_is_fetched_month_by_month(world):
    collector = world.start()
    collector.step()
    for _ in range(3):
        before = world.bars()["t"].min()
        world.let_pass(collector, 1)
        assert timedelta(days=27) < before - world.bars()["t"].min() < timedelta(days=35)
    world.let_pass(collector, 9)
    assert world.bars()["t"].min() < NOW - scanner.HISTORY + 4 * DAY
    assert min(start for _, start, _ in world.broker.asked) >= NOW - scanner.HISTORY - MINUTE
    questions = len(world.broker.asked)
    world.let_pass(collector, 3)
    assert len(world.broker.asked) == questions + 3  # only the newest minutes from now on
    world.assert_complete(world.bars()["t"].min(), END + 15 * MINUTE)


def test_a_broker_without_an_older_past_is_asked_again_only_after_hours(world):
    world.api.first_bar = NOW - 40 * DAY
    collector = world.start()
    collector.step()
    world.let_pass(collector, 4)
    assert world.bars()["t"].min() < NOW - 37 * DAY
    questions = len(world.broker.asked)
    world.let_pass(collector, 5)
    assert len(world.broker.asked) == questions + 5
    world.api.first_bar = NOW - 60 * DAY  # the terminal has downloaded more in the meantime
    world.clock.advance(hours=6)
    collector.step()
    world.let_pass(collector, 3)
    assert world.bars()["t"].min() < NOW - 57 * DAY


def test_the_stored_past_is_not_asked_for_again(world):
    world.api.first_bar = NOW - 100 * DAY
    collector = world.start()
    collector.step()
    world.let_pass(collector, 6)
    (world.store.root / "broker" / "XAUUSD" / "2026-10.parquet").write_bytes(b"")
    world.let_pass(world.start(), 1)  # repairs the file
    world.broker.asked.clear()
    world.let_pass(world.start(), 5)
    looked = [start for _, start, _ in world.broker.asked if start < NOW - 31 * DAY]
    assert len(looked) == 1  # whether the broker has something older by now


def test_a_past_that_the_terminal_downloads_in_parts_has_no_hole(world):
    world.api.first_bar = NOW - 40 * DAY
    collector = world.start()
    collector.step()
    world.let_pass(collector, 1)
    world.api.first_bar = NOW - 100 * DAY
    world.let_pass(collector, 5)
    world.assert_complete(NOW - 100 * DAY, END + 6 * MINUTE)


def test_a_clock_that_is_set_back_does_not_stop_the_collection(world):
    collector = world.start()
    collector.step()
    world.clock.advance(hours=-3)
    collector.step()
    world.let_pass(collector, 1)
    assert END - 3 * HOUR + MINUTE in [end for _, _, end in world.broker.asked]
    world.clock.advance(hours=4)
    collector.step()
    world.assert_complete(world.bars()["t"].min(), END + HOUR + MINUTE)


def test_the_supervisor_is_warned_before_every_long_question(world):
    world.broker.slowness = timedelta(seconds=100)
    collector = world.start()
    collector.step()
    world.let_pass(collector, 2)
    world.clock.advance(days=70)
    collector.step()
    assert sum(end - start > LONG for _, start, end in world.broker.asked) >= 5
    assert max(end - start for _, start, end in world.broker.asked) <= timedelta(days=31)
    assert world.broker.silent == []


# -- files -----------------------------------------------------------------------------------------


def miscounted(file: bytes) -> bytes:
    """The description at the end names one row more. Polars panics at that, which is no `Exception`."""
    rows = pl.read_parquet(io.BytesIO(file)).height
    before, after = file.rsplit(varint(rows), 1)
    return before + varint(rows + 1) + after


def varint(number: int) -> bytes:
    """As the description of a Parquet file spells a number."""
    number, spelt = 2 * number, b""
    while number > 127:
        number, spelt = number >> 7, spelt + bytes([number & 127 | 128])
    return spelt + bytes([number])


def rewritten(change: Callable[[pl.DataFrame], pl.DataFrame]) -> Callable[[bytes], bytes]:
    """Damage that can still be read, or a file of another version of the program."""

    def damage(file: bytes) -> bytes:
        changed = io.BytesIO()
        change(pl.read_parquet(io.BytesIO(file))).write_parquet(changed)
        return changed.getvalue()

    return damage


TIME, HIGH = pl.col("t"), pl.col("bh")
AN_HOUR = pl.int_range(pl.len()).is_between(100, 160)


@pytest.mark.parametrize(
    "damage",
    [
        lambda b: b"",
        lambda b: bytes(len(b)),
        lambda b: b[: len(b) // 2],
        lambda b: b[: len(b) // 2] + bytes(512) + b[len(b) // 2 + 512 :],
        miscounted,
        rewritten(lambda bars: bars.with_columns(pl.when(AN_HOUR).then(TIME + 3 * DAY).otherwise(TIME))),
        rewritten(lambda bars: bars.with_columns(TIME.replace(TIME.last(), TIME.last() + 40 * DAY))),
        rewritten(lambda bars: bars.with_columns(TIME.replace(TIME.last(), pl.lit(2**62).cast(UTC_TIME)))),
        rewritten(lambda bars: bars.with_columns(TIME + timedelta(milliseconds=180))),
        rewritten(lambda bars: bars.with_columns(HIGH.reverse())),
        rewritten(lambda bars: bars.with_columns(pl.col("al").reverse())),
        rewritten(lambda bars: bars.with_columns(TIME.replace(TIME.first(), None))),
        rewritten(lambda bars: bars.with_columns(HIGH.replace(HIGH.last(), None))),
        rewritten(lambda bars: bars.drop("n")),
        rewritten(lambda bars: bars.clear()),
    ],
    ids=[
        "empty",
        "zeros",
        "cut",
        "one sector",
        "miscounted",
        "disordered",
        "another month",
        "no date at all",
        "between the minutes",
        "bids of other minutes",
        "asks of other minutes",
        "no time",
        "no price",
        "other columns",
        "no rows",
    ],
)
def test_a_month_file_that_is_damaged_is_put_aside_and_fetched_anew(world, damage):
    world.start(*BOTH).step()
    folder = world.store.root / "broker" / "XAUUSD"
    file = folder / "2026-11.parquet"
    file.write_bytes(damage(file.read_bytes()))
    world.clock.advance(minutes=1)
    world.start(*BOTH).step()
    world.assert_complete(datetime(2026, 11, 1, tzinfo=UTC), END + MINUTE)
    world.assert_complete(END - 30 * DAY, END + MINUTE, "EURUSD")
    assert (folder / "2026-11.damaged").exists()
    [event] = world.errors()
    assert event.severity == "warning"
    assert "XAUUSD" in event.payload["message"]
    assert "2026-11" in event.payload["message"]
    assert world.beat.status == "ok"


def test_a_file_that_breaks_while_the_collector_runs_is_repaired_as_well(world):
    collector = world.start(*BOTH)
    collector.step()
    file = world.store.root / "broker" / "XAUUSD" / "2026-12.parquet"
    file.write_bytes(miscounted(file.read_bytes()))
    world.let_pass(collector, 2)
    world.assert_complete(world.bars()["t"].min(), END + 2 * MINUTE)
    world.assert_complete(world.bars("EURUSD")["t"].min(), END + 2 * MINUTE, "EURUSD")
    [event] = world.errors()
    assert "2026-12 jest uszkodzony" in event.payload["message"]


def fails_for(monkeypatch: pytest.MonkeyPatch, method: str, file: Path, error: OSError) -> None:
    """Windows refuses this method for the file, and for no other."""
    real = getattr(Path, method)

    def refuse(path: Path, *args: Any) -> Any:
        if path == file:
            raise error
        return real(path, *args)

    monkeypatch.setattr(Path, method, refuse)


def test_a_file_on_a_bad_sector_is_put_aside_and_fetched_anew(world, monkeypatch):
    world.start().step()
    file = world.store.root / "broker" / "XAUUSD" / "2026-11.parquet"
    fails_for(monkeypatch, "read_bytes", file, OSError(22, "Data error (cyclic redundancy check)"))
    world.clock.advance(minutes=1)
    world.start().step()
    world.assert_complete(datetime(2026, 11, 1, tzinfo=UTC), END + MINUTE)
    assert file.with_suffix(".damaged").exists()
    assert world.beat.status == "ok"


def test_a_file_that_another_program_has_locked_stays_where_it_is(world, monkeypatch):
    """Windows neither reads nor renames it."""
    world.start(*BOTH).step()
    file = world.store.root / "broker" / "XAUUSD" / "2026-11.parquet"
    before = file.read_bytes()
    for method in ("read_bytes", "replace"):
        fails_for(monkeypatch, method, file, PermissionError(13, "The process cannot access the file"))
    world.clock.advance(minutes=1)
    collector = world.start(*BOTH)
    collector.step()
    assert "XAUUSD" in world.beat.detail
    world.assert_complete(END - 30 * DAY, END + MINUTE, "EURUSD")
    monkeypatch.undo()
    assert file.read_bytes() == before
    world.let_pass(collector, 1)
    world.assert_complete(world.bars()["t"].min(), END + 2 * MINUTE)
    assert world.beat.status == "ok"


@pytest.mark.parametrize("name", ["2026-11 - Kopia.damaged", "2026-13.parquet"])
def test_a_file_with_an_odd_name_disturbs_nobody(world, name):
    world.start().step()
    (world.store.root / "broker" / "XAUUSD" / name).write_bytes(b"")
    world.clock.advance(minutes=1)
    world.start().step()
    world.assert_complete(world.bars()["t"].min(), END + MINUTE)
    assert world.beat.status == "ok"


class Killed(BarStore):
    """The process ends right after it has written so many month files."""

    def __init__(self, root: Path, after: int) -> None:
        super().__init__(root)
        self.left = after

    def write(self, feed: str, symbol: str, bars: pl.DataFrame) -> int:
        for _, month in bars.group_by(pl.col("t").dt.strftime("%Y-%m"), maintain_order=True):
            super().write(feed, symbol, month)
            self.left -= 1
            if not self.left:
                raise KeyboardInterrupt
        return bars.height


@pytest.mark.parametrize("files", range(1, 6))
def test_a_kill_between_two_files_leaves_no_hole(world, files):
    world.api.first_bar = NOW - 100 * DAY
    world.store = Killed(world.store.root, files)
    collector = world.start()
    with pytest.raises(KeyboardInterrupt):
        world.let_pass(collector, 9)
    world.store = BarStore(world.store.root)
    collector = world.start()
    collector.step()
    world.let_pass(collector, 6)
    end = world.clock.now().replace(second=0)
    world.assert_complete(NOW - 100 * DAY, end)


def test_a_kill_after_months_without_the_program_leaves_no_hole(world):
    world.api.first_bar = NOW - 100 * DAY
    world.clock.time = NOW - 95 * DAY
    world.start().step()
    world.clock.time = NOW
    world.store = Killed(world.store.root, 1)
    with pytest.raises(KeyboardInterrupt):
        world.start().step()
    world.store = BarStore(world.store.root)
    world.start().step()
    world.assert_complete(NOW - 100 * DAY, END)


@pytest.mark.parametrize("files", range(1, 3))
def test_a_kill_during_the_repair_of_two_files_leaves_no_hole(world, files):
    world.api.first_bar = NOW - 130 * DAY
    collector = world.start()
    collector.step()
    world.let_pass(collector, 6)
    folder = world.store.root / "broker" / "XAUUSD"
    for month in ("2026-09", "2026-11"):
        (folder / f"{month}.parquet").write_bytes(b"")
    world.clock.advance(hours=1)
    world.store = Killed(world.store.root, files)
    with pytest.raises(KeyboardInterrupt):
        world.start().step()
    world.store = BarStore(world.store.root)
    world.start().step()
    world.assert_complete(NOW - 130 * DAY, END + 6 * MINUTE + HOUR)


def test_a_damaged_file_that_nobody_needs_any_more_is_not_fetched_again(world):
    folder = world.store.root / "broker" / "XAUUSD"
    folder.mkdir(parents=True)
    (folder / "2023-05.parquet").write_bytes(b"")
    world.start().step()
    assert (folder / "2023-05.damaged").exists()
    assert min(start for _, start, _ in world.broker.asked) >= END - scanner.HISTORY


class Reluctant(BarStore):
    """A disk that refuses to write gold for as long as `refuses` says so."""

    def __init__(self, root: Path, error: OSError, refuses: Callable[[], bool]) -> None:
        super().__init__(root)
        self.error, self.refuses = error, refuses

    def write(self, feed: str, symbol: str, bars: pl.DataFrame) -> int:
        if symbol == "XAUUSD" and self.refuses():
            raise self.error
        return super().write(feed, symbol, bars)


@pytest.mark.parametrize(
    "error",
    [PermissionError(13, "Access is denied"), OSError(22, "a user-mapped section is open")],
    ids=["open", "mapped"],
)
def test_a_file_that_somebody_is_reading_is_written_a_moment_later(world, error):
    """Windows replaces no file that is open somewhere or still mapped into memory."""
    read = NOW + timedelta(seconds=0.5)
    world.store = Reluctant(world.store.root, error, lambda: world.clock.now() < read)
    world.start().step()
    world.assert_complete(END - 30 * DAY, END)
    assert world.errors() == []


def test_a_full_disk_is_reported_and_the_minutes_follow_later(world):
    room = NOW + timedelta(minutes=2.5)
    full = OSError(28, "No space left on device")
    world.store = Reluctant(world.store.root, full, lambda: world.clock.now() < room)
    collector = world.start(*BOTH)
    collector.step()
    assert world.beat.status == "degraded"
    assert "XAUUSD: [Errno 28] No space left" in world.beat.detail
    world.assert_complete(END - 30 * DAY, END, "EURUSD")
    world.let_pass(collector, 3)
    world.assert_complete(world.bars()["t"].min(), END + 3 * MINUTE)
    assert len(world.errors("warning")) == 1


# -- sessions with holes or wrong prices -----------------------------------------------------------


#: A morning in New York, in the session that was the last one to end before the collector starts.
MONDAY = datetime(2026, 12, 21, 13, tzinfo=UTC)
HOLE = "notowania z sesji 21.12.2026 niepelne: XAUUSD 87% zwyklej liczby minut"


def look(world: World, collector: Collector, times: int = 1) -> list[str]:
    """Thorough looks, six hours after each other. Returns what the journal says afterwards."""
    for _ in range(times):
        six_hours_later(world, collector)
    return [e.payload["message"] for e in world.errors()]


def test_a_session_with_holes_is_told_once_with_all_its_markets(world):
    world.api.add("GBPUSD", 1.27)
    outage(world, 3 * HOUR, MONDAY)
    outage(world, 12 * HOUR, MONDAY - 6 * HOUR, "EURUSD")
    collector = world.start("GBPUSD", *BOTH)
    collector.step()
    text = "notowania z sesji 21.12.2026 niepelne: EURUSD 48%, XAUUSD 87% zwyklej liczby minut"
    assert look(world, collector, 2) == [text]
    assert look(world, world.start(*BOTH), 2) == [text]
    [event] = world.errors()
    assert (event.actor, event.severity) == ("collector", "warning")
    assert not event.ref.startswith("phone:")
    assert world.beat.status == "ok"  # nothing is out of order now


def test_missed_minutes_have_six_hours_to_arrive_before_a_session_is_judged(world):
    """After a start the terminal may still be about to fetch what it has missed."""
    prices = outage(world, 3 * HOUR, MONDAY)
    collector = world.start()
    collector.step()
    world.let_pass(collector, 2)
    assert world.errors() == []
    world.api.history("XAUUSD", prices)
    assert look(world, collector, 3) == []


def test_a_session_is_judged_after_its_end_and_not_while_it_runs(world):
    outage(world, 3 * HOUR)
    collector = world.start()
    collector.step()
    assert look(world, collector, 2) == []  # at 4 and 10 p.m. in New York, and it ends at 5
    assert look(world, collector) == [HOLE.replace("21.", "22.", 1)]


def test_a_session_that_is_filled_up_after_its_warning_is_told_as_well(world):
    prices = outage(world, 3 * HOUR, MONDAY)
    collector = world.start()
    collector.step()
    look(world, collector)
    world.api.history("XAUUSD", prices)
    assert look(world, collector, 3) == [HOLE, "notowania z sesji 21.12.2026 sa juz w porzadku"]
    assert [e.severity for e in world.errors()] == ["warning", "info"]


def test_the_sessions_of_a_week_without_the_program_are_judged_afterwards(world):
    outage(world, 3 * HOUR)
    world.clock.advance(days=7)
    collector = world.start()
    collector.step()
    assert look(world, collector) == [HOLE.replace("21.", "22.", 1)]


def test_a_clock_that_was_ahead_lets_no_running_session_be_judged(world):
    world.api.history("XAUUSD", random_market(days=31, start=END - 31 * DAY))
    world.clock.time = NOW + 2 * DAY
    collector = world.start()
    collector.step()
    world.clock.time = NOW
    collector.step()
    assert world.errors() == []


def wild(world: World, sizes: dict[datetime, float], prices: pl.DataFrame | None = None) -> list[float]:
    """The terminal shows so many times the price in some minutes. Returns the percentages that are told."""
    bars = random_market(days=60, start=END - 31 * DAY) if prices is None else prices
    times = pl.col("t").replace_strict(sizes, default=1.0, return_dtype=pl.Float64)
    high, low = times.clip(lower_bound=1), times.clip(upper_bound=1)
    world.api.history(
        "XAUUSD", bars.with_columns(pl.col("bh") * high, pl.col("bl") * low, pl.col("bc") * times)
    )
    collector = world.start()
    collector.step()
    [text] = look(world, collector, 2)
    return [float(found) for found in re.findall(r"([-+][\d.]+)%", text)]


def test_a_price_that_is_wrong_for_a_minute_is_told_in_polish_time(world):
    assert wild(world, {MONDAY + 5 * HOUR: 10}) == pytest.approx([900], abs=1)
    said = "notowania z sesji 21.12.2026 podejrzane, skok ceny na jedna minute: XAUUSD 21.12 19:00 +"
    assert world.errors()[0].payload["message"].startswith(said)


@pytest.mark.parametrize(
    ("times", "named", "end"),
    [
        ([1.2, 1.3, 1.4, 0.5, 1.6, 1.1, 1.3, 1.2], [60, -50, 40], " i jeszcze 5"),
        ([1.2, 3.0, 1.4], [200, 40, 20], "%"),
    ],
)
def test_of_many_wrong_prices_the_largest_are_named_and_the_others_counted(world, times, named, end):
    many = {MONDAY + n * 10 * MINUTE: times for n, times in enumerate(times)}
    assert wild(world, many) == pytest.approx(named, abs=1)
    assert world.errors()[0].payload["message"].endswith(end)


def test_a_session_with_a_hole_and_a_wrong_price_has_one_warning(world):
    hole = pl.col("t").is_between(MONDAY, MONDAY + 3 * HOUR, closed="left")
    prices = random_market(days=60, start=END - 31 * DAY).filter(~hole)
    assert wild(world, {MONDAY + 5 * HOUR: 10}, prices) == pytest.approx([900], abs=1)
    assert world.errors()[0].payload["message"].startswith(f"{HOLE}; podejrzane, skok ceny")


def test_a_market_that_cannot_be_read_is_judged_when_it_can_be(world):
    outage(world, 3 * HOUR, MONDAY, "EURUSD")
    collector = world.start(*BOTH)
    collector.step()
    world.broker.broken["EURUSD"] = OSError(5, "Input/output error")
    hole = HOLE.replace("XAUUSD", "EURUSD")
    assert hole not in look(world, collector)
    del world.broker.broken["EURUSD"]
    assert look(world, collector)[-1] == hole
    world.broker.broken["EURUSD"] = OSError(5, "Input/output error")
    assert not any("w porzadku" in text for text in look(world, collector))


def test_a_session_is_not_called_in_order_while_nobody_looks_at_the_market_with_the_hole(world):
    """The broker may stop to offer it, or fail to show it at the next start."""
    outage(world, 3 * HOUR, MONDAY, "EURUSD")
    collector = world.start(*BOTH)
    collector.step()
    told = look(world, collector)
    assert told == [HOLE.replace("XAUUSD", "EURUSD")]
    collector = world.start("XAUUSD")
    collector.step()
    assert look(world, collector, 2) == told


def test_a_session_with_a_locked_file_is_judged_at_the_next_look(world):
    outage(world, 3 * HOUR, MONDAY)
    world.store = Held(world.store.root, NOW - 32 * DAY)
    collector = world.start()
    collector.step()
    assert look(world, collector) == []
    world.store.until = NOW - 60 * DAY
    assert look(world, collector) == [HOLE]


def test_no_session_is_judged_without_the_broker(world):
    """The terminal shows only what it has got so far."""
    outage(world, 3 * HOUR, MONDAY)
    collector = world.start()
    collector.step()
    world.api.disconnect()
    look(world, collector)
    assert [e.ref for e in world.errors()] == ["data:terminal"]


# -- failures of the broker ------------------------------------------------------------------------


def test_one_failing_symbol_does_not_stop_the_others_and_is_journalled_once(world):
    del world.api.symbols["EURUSD"]
    collector = world.start(*BOTH)
    collector.step()
    world.let_pass(collector, 5)
    world.assert_complete(world.bars()["t"].min(), END + 5 * MINUTE)
    [event] = world.errors()
    assert (event.actor, event.severity) == ("collector", "warning")
    assert "EURUSD" in event.payload["message"]
    assert "broker tego nie ma" in event.payload["message"]
    assert world.beat.status == "degraded"
    assert "EURUSD" in world.beat.detail


@pytest.mark.parametrize(
    "error",
    [
        OSError(5, "Input/output error"),
        ValueError("czas bez strefy"),
        OverflowError("date value out of range"),
        pl.exceptions.ComputeError("cannot cast"),
        pl.exceptions.PanicException("assertion failed"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_no_kind_of_failure_of_one_market_stops_the_others(world, error):
    world.broker.broken["EURUSD"] = error
    world.start(*BOTH).step()
    world.assert_complete(END - 30 * DAY, END)
    [event] = world.errors()
    assert event.payload["message"] == f"EURUSD: {error}"


def test_the_end_of_a_failure_is_journalled_and_the_next_one_is_a_new_one(world):
    eurusd = world.api.symbols.pop("EURUSD")
    collector = world.start(*BOTH)
    collector.step()
    world.api.symbols["EURUSD"] = eurusd
    world.let_pass(collector, 1)
    assert (world.beat.status, world.beat.detail) == ("ok", "")
    world.clock.advance(hours=1)
    collector.step()
    assert [e.severity for e in world.errors()] == ["warning", "info"]
    assert "EURUSD" in world.errors()[-1].payload["message"]
    del world.api.symbols["EURUSD"]
    world.let_pass(collector, 2)
    assert [e.severity for e in world.errors()] == ["warning", "info", "warning"]


def test_a_failure_that_comes_and_goes_does_not_flood_the_journal(world):
    world.api.first_bar = NOW - DAY
    collector = world.start("EURUSD")
    eurusd = world.api.symbols["EURUSD"]
    for look in range(60):
        world.api.symbols.pop("EURUSD", None)
        if look % 2:
            world.api.symbols["EURUSD"] = eurusd
        world.clock.advance(minutes=3)
        collector.step()
    assert 3 <= len(world.errors()) <= 6


def test_a_reason_with_other_numbers_is_the_same_failure(world):
    """The terminal's calculator is broken: its answer makes no sense at any price."""
    world.api.rates["USD"] = 0.0
    world.api.history("XAUUSD", random_market(days=32, start=END - 31 * DAY))
    collector = world.start()
    for minute in range(4):
        world.api.price("XAUUSD", 3600.0 + minute)
        world.let_pass(collector, 1)
    [event] = world.errors()
    assert "nie przynosi straty" in event.payload["message"]
    world.assert_complete(world.bars()["t"].min(), END + 4 * MINUTE)  # bars need no contract terms


def test_a_new_process_does_not_report_a_known_failure_again(world):
    del world.api.symbols["EURUSD"]
    world.start(*BOTH).step()
    world.clock.advance(minutes=1)
    world.start(*BOTH).step()
    assert len(world.errors()) == 1


def test_a_terminal_that_is_gone_is_one_failure_and_not_one_per_market(world):
    collector = world.start(*BOTH)
    collector.step()
    world.api.kill()
    world.api.start_error = -10003
    questions = len(world.broker.asked)
    world.let_pass(collector, 6)
    assert len(world.broker.asked) == questions + 1  # a dead terminal can take a minute for every answer
    assert [e.ref for e in world.errors()] == ["data:terminal"] * 2  # it broke off, it does not start
    assert "nie udalo sie uruchomic terminala" in world.errors()[-1].payload["message"]
    assert world.beat.status == "degraded"
    assert "nie udalo sie uruchomic terminala" in world.beat.detail
    world.api.start_error = None
    world.let_pass(collector, 2)
    assert world.beat.status == "ok"
    world.assert_complete(world.bars()["t"].min(), END + 8 * MINUTE)
    world.assert_complete(world.bars("EURUSD")["t"].min(), END + 8 * MINUTE, "EURUSD")


def test_another_symbol_after_a_new_connection_is_read_from_the_beginning(world):
    world.api.add("GOLD.x", 3700.0)
    names = iter(["XAUUSD", "GOLD.x"])
    collector = Collector(
        world.broker,
        world.store,
        world.db,
        world.clock,
        {},
        world.web.client,
        lambda: 100.0,
        choose=lambda: {"XAUUSD": next(names)},
    )
    collector.step()
    assert world.bars()["bc"].mean() == pytest.approx(3600, abs=10)
    world.api.kill()
    world.let_pass(collector, 2)
    recent = world.bars().filter(pl.col("t") >= END - 29 * DAY)
    assert recent["bc"].min() > 3650
    assert len(terms(world, "GOLD.x")) == 1


def test_a_terminal_that_answers_but_has_lost_the_broker_is_reported(world):
    """It still shows its stored bars, so nothing fails and nothing new arrives."""
    eurusd = world.api.symbols.pop("EURUSD")
    collector = world.start(*BOTH)
    collector.step()
    world.api.symbols["EURUSD"] = eurusd
    world.clock.advance(hours=1)
    world.api.disconnect()
    world.let_pass(collector, 3)
    assert world.beat.status == "degraded"
    assert "polaczenia z serwerem brokera" in world.beat.detail
    assert [e.ref for e in world.errors()] == ["data:EURUSD", "data:terminal"]  # nobody knows about EURUSD
    world.api.reconnect()
    world.let_pass(collector, 1)
    assert world.beat.status == "ok"


def test_many_failures_are_cut_to_what_a_phone_shows(world):
    world.api.symbols.clear()
    world.start(*MARKETS).step()
    assert len(world.errors()) == len(MARKETS)
    assert len(world.beat.detail) == 300


def test_a_sign_of_life_follows_every_look(world):
    collector = world.start()
    collector.step()
    assert world.beat == board.Beat("collector", world.clock.now(), os.getpid(), "ok", "")
    world.clock.advance(seconds=5)
    collector.step()
    assert world.beat.time == NOW + timedelta(seconds=5)


# -- contract terms --------------------------------------------------------------------------------


def terms(world: World, symbol: str = "XAUUSD") -> list[Any]:
    """Stored terms, those in force last."""
    return world.db.query("SELECT * FROM instruments WHERE symbol = ? ORDER BY ts", (symbol,))


def changes(world: World) -> list[Event]:
    return world.db.events(kind="instrument")[::-1]


def six_hours_later(world: World, collector: Collector) -> None:
    world.clock.advance(hours=6)
    collector.step()


def test_terms_are_stored_at_the_start_and_unchanged_ones_only_once(world):
    collector = world.start(*BOTH)
    collector.step()
    world.api.symbols["XAUUSD"]["volume_min"] = 0.1  # for some hours only, between two looks
    world.clock.advance(hours=5, minutes=59)
    collector.step()
    world.api.symbols["XAUUSD"]["volume_min"] = 0.01
    world.let_pass(collector, 1)
    world.start(*BOTH).step()
    [row] = terms(world)
    assert parse(row["ts"]) == NOW
    assert '"contract_size":100.0' in row["spec"]
    assert len(terms(world, "EURUSD")) == 1
    assert changes(world) == []


@pytest.mark.parametrize(
    ("field", "value", "said"),
    [
        ("trade_contract_size", 10_000.0, "wielkosc kontraktu 100 -> 10 000"),
        ("volume_min", 0.1, "najmniejsza pozycja 0.01 -> 0.1"),
        ("volume_step", 0.1, "krok wielkosci pozycji 0.01 -> 0.1"),
        ("trade_tick_size", 0.05, "krok ceny 0.01 -> 0.05"),
        ("currency_profit", "EUR", "waluta wyniku USD -> EUR"),
    ],
)
def test_a_change_of_the_terms_that_decide_about_risk_wakes_the_owner(world, field, value, said):
    collector = world.start()
    collector.step()
    world.api.symbols["XAUUSD"][field] = value
    six_hours_later(world, collector)
    [event] = changes(world)
    assert (event.severity, event.ref) == ("critical", "XAUUSD")
    assert said in event.payload["message"]
    assert "XAUUSD" in event.payload["message"]
    assert len(terms(world)) == 2
    six_hours_later(world, collector)
    assert len(changes(world)) == 1


def test_the_new_and_the_old_symbol_name_are_both_mentioned(world):
    world.api.add("GOLD.x", 3600.0)
    collector = world.start(XAUUSD="GOLD.x")
    collector.step()
    world.api.symbols["GOLD.x"]["volume_min"] = 0.1
    six_hours_later(world, collector)
    [event] = changes(world)
    assert event.ref == "GOLD.x"
    assert "XAUUSD (GOLD.x)" in event.payload["message"]


def test_another_condition_is_noted_without_waking_the_owner(world):
    collector = world.start()
    collector.step()
    world.api.symbols["XAUUSD"]["trade_stops_level"] = 50
    six_hours_later(world, collector)
    [event] = changes(world)
    assert event.severity == "info"
    assert len(terms(world)) == 2


def test_other_words_of_the_broker_are_no_other_terms(world):
    collector = world.start()
    collector.step()
    world.api.symbols["XAUUSD"] |= {"description": "Gold vs US Dollar", "path": "Metals\\XAUUSD"}
    six_hours_later(world, collector)
    assert len(terms(world)) == 1


@pytest.mark.parametrize(
    ("rate", "rows", "severities"),
    [(0.00652, 1, []), (0.0067, 2, ["info"]), (0.0063, 2, ["info"]), (0.0055, 2, ["critical"])],
    ids=["a day", "a month up", "a month down", "a shock"],
)
def test_a_tick_value_follows_the_exchange_rate_without_an_alarm(world, rate, rows, severities):
    """The value of a tick of USDJPY in dollars changes with every quote of the yen."""

    def yen(value: float) -> None:
        world.api.rates["JPY"] = value
        world.api.symbols["USDJPY"]["trade_tick_value_loss"] = 100 * value

    world.api.add("USDJPY", 153.0, digits=3, contract=100_000.0, profit="JPY")
    yen(0.0065)
    collector = world.start("USDJPY")
    collector.step()
    yen(rate)
    six_hours_later(world, collector)
    assert len(terms(world, "USDJPY")) == rows
    assert [e.severity for e in changes(world)] == severities


def test_terms_that_come_back_are_the_ones_in_force(world):
    collector = world.start()
    collector.step()
    for size in (10.0, 100.0):
        world.api.symbols["XAUUSD"] |= {"trade_contract_size": size, "description": f"Gold, {size} ounces"}
        six_hours_later(world, collector)
    assert len(terms(world)) == 2
    assert '"contract_size":100.0' in terms(world)[-1]["spec"]
    six_hours_later(world, collector)
    assert [e.severity for e in changes(world)] == ["critical", "critical"]


def test_a_change_after_the_clock_was_ahead_is_told_once(world):
    world.clock.advance(days=3)
    collector = world.start()
    collector.step()
    world.clock.advance(days=-3)
    world.api.symbols["XAUUSD"]["volume_min"] = 0.1
    collector.step()
    six_hours_later(world, collector)
    assert len(changes(world)) == 1
    assert '"volume_min":0.1' in terms(world)[-1]["spec"]


def test_terms_of_another_version_of_the_program_are_no_basis_for_an_alarm(world):
    old = {"symbol": "XAUUSD", "hash": "0", "ts": "2026-12-20T10:00:00.000+00:00", "spec": '{"lot": 100.0}'}
    world.db.insert("instruments", old)
    collector = world.start()
    collector.step()
    assert changes(world) == []
    assert '"contract_size":100.0' in terms(world)[-1]["spec"]
    world.api.symbols["XAUUSD"]["volume_min"] = 0.1
    six_hours_later(world, collector)
    assert len(changes(world)) == 1


def test_terms_that_cannot_be_read_are_asked_for_again_the_next_minute(world):
    world.api.symbols["XAUUSD"]["volume_min"] = 0.0
    collector = world.start()
    collector.step()
    assert terms(world) == []
    assert "volume_min" in world.beat.detail
    world.assert_complete(END - 30 * DAY, END)
    world.api.symbols["XAUUSD"]["volume_min"] = 0.01
    world.let_pass(collector, 1)
    assert len(terms(world)) == 1


# -- the scan --------------------------------------------------------------------------------------


def scans(world: World) -> list[datetime]:
    return [parse(r["ts"]) for r in world.db.query("SELECT DISTINCT ts FROM scans ORDER BY ts")]


def reasons(world: World, market: str) -> tuple[str, ...]:
    """What speaks against the market in the last scan."""
    (row,) = [r for r in scanner.latest(world.db) if r.market == market]
    return row.reasons


def test_every_market_is_scanned_on_the_bars_that_have_just_arrived(world):
    world.start(*BOTH).step()
    gold, euro = sorted(scanner.latest(world.db), key=lambda r: r.market, reverse=True)
    assert (gold.market, euro.market) == ("XAUUSD", "EURUSD")
    assert gold.eligible
    assert gold.metrics["budget"] == 100.0
    assert gold.metrics["spread"] == pytest.approx(0.18)
    # one percent up and down every day, and 0.01 lots of 100 ounces
    assert gold.metrics["min_risk"] == pytest.approx(0.4 * 36, rel=0.01)


def test_the_scan_is_repeated_every_hour_also_by_a_new_process(world):
    collector = world.start()
    collector.step()
    world.clock.advance(minutes=59)
    collector.step()
    world.start().step()
    assert scans(world) == [NOW]
    world.let_pass(collector, 1)
    assert scans(world) == [NOW, NOW + HOUR]


def test_a_clock_that_was_ahead_leaves_no_scan_of_a_time_to_come(world):
    collector = world.start()
    world.clock.advance(days=1)
    collector.step()
    world.clock.advance(days=-1)
    world.let_pass(collector, 5)
    assert scans(world) == [NOW + MINUTE]


@pytest.mark.parametrize("closed", [7 * HOUR + 5 * MINUTE, 4 * DAY], ids=["the daily break", "Saturday"])
def test_a_closed_market_is_not_scanned(world, closed):
    world.clock.time = NOW + closed
    collector = world.start()
    collector.step()
    assert scans(world) == []
    world.clock.time = NOW + 6 * DAY
    collector.step()
    assert scans(world) == [NOW + 6 * DAY]


def test_the_first_scan_after_the_daily_break_waits_for_its_spreads(world):
    """At 18:00 New York the last minutes belong to the break, and no spread is usual at that time."""
    world.api.first_bar = NOW - 25 * DAY
    collector = world.start()
    before, opening = NOW + 6 * HOUR + 40 * MINUTE, NOW + 8 * HOUR
    for minute in (before, opening, *(opening + m * MINUTE for m in (1, 14, 15, 16))):
        world.clock.time = minute
        collector.step()
    assert scans(world) == [before, opening + 15 * MINUTE]
    assert [r.reasons for r in scanner.latest(world.db)] == [()]
    assert len(world.db.events(kind="scan")) == 1  # the choice of markets has not changed


def test_a_scan_waits_until_the_terminal_has_the_broker_back(world):
    """Without the broker every quote is old, and that answer would stand for an hour."""
    collector = world.start()
    collector.step()
    world.let_pass(collector, 50)
    world.api.disconnect()
    world.let_pass(collector, 20)
    world.api.reconnect()
    world.let_pass(collector, 1)
    assert scans(world) == [NOW, NOW + 71 * MINUTE]
    assert reasons(world, "XAUUSD") == ()


def test_the_supervisor_is_warned_before_a_scan(world):
    world.broker.slowness = timedelta(seconds=100)
    world.start(*BOTH).step()
    assert world.broker.beats == [("busy", timedelta(0))] * 2


def test_what_the_broker_does_not_say_becomes_a_reason(world):
    world.api.price("EURUSD", 1.08, 1.07)  # an ask below the bid is no quote
    world.start(*BOTH).step()
    euro = next(r for r in scanner.latest(world.db) if r.market == "EURUSD")
    assert not euro.eligible
    assert "broker nie podal notowania" in euro.reasons


def test_a_quote_with_an_impossible_time_is_no_quote(world):
    world.api.skew = 3_000_000 * DAY
    world.start(*BOTH).step()
    assert [r.reasons for r in scanner.latest(world.db)] == [("broker nie podal notowania",)] * 2


def test_a_scan_survives_a_file_that_cannot_be_read(world):
    world.api.first_bar = NOW - 60 * DAY
    collector = world.start(*BOTH)
    collector.step()
    world.let_pass(collector, 4)  # the past is complete: from now on only the scan reads the old files
    file = world.store.root / "broker" / "XAUUSD" / "2026-11.parquet"
    file.write_bytes(miscounted(file.read_bytes()))
    world.clock.advance(hours=1)
    collector.step()
    assert len(scans(world)) == 2
    assert reasons(world, "XAUUSD")[0] == "nie da sie odczytac swiec"
    assert reasons(world, "EURUSD") == ()
    world.let_pass(collector, 1)
    world.assert_complete(NOW - 60 * DAY, END + HOUR + 5 * MINUTE)
    assert world.beat.status == "ok"


class Held(BarStore):
    """Another program has locked the old files of gold, as a backup or a virus scanner does in Windows."""

    def __init__(self, root: Path, until: datetime) -> None:
        super().__init__(root)
        self.until = until

    def load(self, feed: str, symbol: str, start: datetime | None = None, end: datetime | None = None) -> Any:
        if symbol == "XAUUSD" and start is not None and start < self.until:
            raise PermissionError(13, "The process cannot access the file")
        return super().load(feed, symbol, start, end)


def test_a_scan_survives_a_file_that_is_locked(world):
    world.store = Held(world.store.root, NOW - 60 * DAY)
    world.start(*BOTH).step()
    assert reasons(world, "XAUUSD")[0] == "nie da sie odczytac swiec"
    assert reasons(world, "EURUSD") == ()


# -- the calendar ----------------------------------------------------------------------------------


def test_the_quiet_windows_are_there_before_the_first_long_download(world):
    """History of a dozen markets can take many minutes, and the trader needs the windows at once."""
    world.start().step()
    assert world.broker.windows[0] >= 4


def test_the_calendar_is_refreshed_at_the_start_and_every_six_hours(world):
    collector = world.start()
    collector.step()
    assert world.web.count(FOREXFACTORY) == 1
    assert calendar_feed.upcoming(world.db, NOW, 60 * DAY)
    world.clock.advance(hours=5, minutes=59)
    collector.step()
    assert world.web.count(FOREXFACTORY) == 1
    world.let_pass(collector, 1)
    assert world.web.count(FOREXFACTORY) == 2


def test_a_calendar_that_did_not_arrive_is_told_and_asked_for_after_an_hour(world):
    offline(world.web)
    collector = world.start()
    collector.step()
    assert world.beat.status == "degraded"
    assert "ForexFactory" in world.beat.detail
    world.web.answers |= Web().answers
    world.clock.advance(hours=1)
    collector.step()
    assert world.web.count(FOREXFACTORY) == 2
    assert "ForexFactory" not in world.beat.detail


def test_the_supervisor_is_warned_before_a_download(world):
    seen = []

    def answer() -> httpx.Response:
        seen.append(world.beat.status)
        return ok(b"[]")

    world.web.answers = {FOREXFACTORY: answer, FED: answer}
    world.start().step()
    assert seen == ["busy", "busy"]


# -- the process -----------------------------------------------------------------------------------


class Script(ManualClock):
    """A clock that changes the world at given moments; `stop` is Ctrl+C."""

    def __init__(self, now: datetime) -> None:
        super().__init__(now)
        self.plan: list[tuple[datetime, Callable[[], object]]] = []

    def at(self, moment: datetime, action: Callable[[], object]) -> None:
        self.plan.append((moment, action))

    def stop(self, moment: datetime) -> None:
        def interrupt() -> None:
            raise KeyboardInterrupt

        self.at(moment, interrupt)

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        due = [entry for entry in self.plan if entry[0] <= self.time]
        self.plan = [entry for entry in self.plan if entry[0] > self.time]
        for _, action in due:
            action()


class Process:
    """The collector as the command line starts it, with its own settings file."""

    def __init__(self, ctx: Context, clock: Script, web: Web) -> None:
        self.ctx, self.clock, self.web = ctx, clock, web
        self.api = FakeMt5(clock)
        self.broker = Mt5Broker(
            ctx.settings.broker, clock, self.api, gold=ctx.settings.symbols.get("XAUUSD", "")
        )

    def run_for(self, length: timedelta) -> None:
        self.clock.stop(self.clock.now() + length)
        run(self.ctx, self.broker, self.web.client)

    def closes(self, market: str) -> pl.Series:
        return self.ctx.store.load("broker", market)["bc"]


@pytest.fixture
def launch(tmp_path: Path) -> Iterator[Callable[..., Process]]:
    opened = []

    def launch(settings: str = "") -> Process:
        config = tmp_path / "config" / "desk.toml"
        config.parent.mkdir()
        config.write_text(settings, encoding="utf-8")
        clock = Script(NOW)
        context = open_context(config, clock=clock)
        opened.append(context)
        return Process(context.__enter__(), clock, Web())

    yield launch
    for context in opened:
        context.__exit__(None, None, None)


def test_the_process_collects_until_it_is_interrupted(launch):
    process = launch()
    process.run_for(3 * MINUTE)
    db, store = process.ctx.db, process.ctx.store
    for market in ("XAUUSD", "EURUSD"):
        assert store.load("broker", market)["t"].max() == END + 2 * MINUTE
    assert store.root == process.ctx.settings.data_dir / "bars"
    assert {r.market for r in scanner.latest(db)} == {"XAUUSD", "EURUSD"}
    assert len(db.query("SELECT * FROM instruments")) == 2
    assert calendar_feed.upcoming(db, NOW, DAY)
    assert board.beats(db)["collector"].status == "ok"
    assert process.clock.now() - board.beats(db)["collector"].time <= timedelta(seconds=10)
    with pytest.raises(BrokerError):
        process.broker.terminal()  # the connection is closed


def test_the_command_line_needs_to_give_only_the_context(launch, monkeypatch):
    """The program finds the terminal's package itself, and gold under the name that the owner has given."""
    process = launch('[symbols]\nXAUUSD = "ZLOTO"\n')
    process.api.add("ZLOTO", 3800.0)
    del process.api.symbols["XAUUSD"]
    monkeypatch.setitem(sys.modules, "MetaTrader5", process.api)
    monkeypatch.setattr(httpx, "Client", lambda: process.web.client)
    process.clock.stop(NOW + 1 * MINUTE)
    run(process.ctx)
    assert process.closes("XAUUSD").mean() == pytest.approx(3800, abs=10)
    assert process.web.client.is_closed


def test_without_a_terminal_the_calendar_is_kept_and_the_panel_says_why(launch):
    process, tries = launch(), []
    initialize = process.api.initialize
    process.api.initialize = lambda **options: tries.append(1) or initialize(**options)
    process.api.start_error = -10005
    process.run_for(5 * MINUTE)
    assert len(tries) == 6  # one in every minute from 15:00 to 15:05: each may start a program
    beat = board.beats(process.ctx.db)["collector"]
    assert beat.status == "degraded"
    assert "zaloguj sie recznie" in beat.detail
    assert calendar_feed.upcoming(process.ctx.db, NOW, DAY)
    assert len(process.ctx.db.events(kind="error")) == 1
    assert scanner.latest(process.ctx.db) == []


def test_the_connection_is_made_as_soon_as_the_terminal_is_there(launch):
    process = launch()
    process.api.start_error = -10005
    process.clock.at(NOW + 4 * MINUTE, partial(setattr, process.api, "start_error", None))
    process.run_for(7 * MINUTE)
    assert process.closes("XAUUSD").len() > 20_000
    assert board.beats(process.ctx.db)["collector"].status == "ok"


def test_a_terminal_that_is_restarted_is_found_again(launch):
    process = launch()
    process.clock.at(NOW + 2 * MINUTE, process.api.kill)
    process.run_for(6 * MINUTE)
    assert process.ctx.store.load("broker", "XAUUSD")["t"].max() >= END + 4 * MINUTE
    assert board.beats(process.ctx.db)["collector"].status == "ok"


def test_connecting_and_choosing_symbols_are_two_long_calls(launch):
    process, ages = launch(), []
    initialize, symbols_get = process.api.initialize, process.api.symbols_get

    def silence() -> timedelta:
        return process.clock.now() - board.beats(process.ctx.db)["collector"].time

    def start_slowly(**options: Any) -> bool:
        ages.append(silence())
        process.clock.advance(seconds=200)
        return initialize(**options)

    def list_symbols() -> Any:
        ages.append(silence())
        return symbols_get()

    def answer_slowly() -> httpx.Response:
        process.clock.advance(seconds=10)
        return ok(b"[]")

    process.web.answers[FOREXFACTORY] = answer_slowly
    process.api.initialize, process.api.symbols_get = start_slowly, list_symbols
    process.run_for(4 * MINUTE)
    starting, looking_for_the_clock, choosing = ages
    assert starting == choosing == timedelta(0)
    assert looking_for_the_clock >= timedelta(seconds=200)


def test_a_broker_without_any_known_market_is_reported(launch):
    process = launch()
    process.api.add("GOLDEN APPLES", 5.0)
    for name in ("XAUUSD", "EURUSD"):
        process.api.symbols[name]["trade_mode"] = process.api.SYMBOL_TRADE_MODE_DISABLED
    process.run_for(2 * MINUTE)
    assert "zadnego rynku" in board.beats(process.ctx.db)["collector"].detail


def posted(process: Process, symbol: str) -> None:
    """What the trader writes on the board about the symbols it works with."""
    row = board.SymbolView(
        market="XAUUSD",
        symbol=symbol,
        bid=3700.0,
        ask=3700.18,
        quote_time=NOW,
        spread=0.18,
        usual_spread=None,
        state="",
        next_release=None,
    )
    board.post(process.ctx.db, board.SymbolsView(rows=[row]), NOW)


def test_of_equal_symbols_the_one_of_the_trader_is_collected(launch):
    process = launch()
    process.api.add("XAUUSD.r", 3500.0)  # by the spread of this moment the other one would be chosen
    posted(process, "XAUUSD.r")
    process.run_for(1 * MINUTE)
    assert process.closes("XAUUSD").mean() == pytest.approx(3500, abs=10)


def test_a_symbol_that_the_broker_no_longer_has_is_not_taken_from_the_trader(launch):
    process = launch()
    posted(process, "GOLD.old")
    process.run_for(1 * MINUTE)
    assert process.closes("XAUUSD").mean() == pytest.approx(3600, abs=10)


def test_a_name_from_the_settings_wins(launch):
    process = launch('[symbols]\nXAUUSD = "ZLOTO"\n')
    process.api.add("ZLOTO", 3800.0)
    posted(process, "XAUUSD")
    process.run_for(1 * MINUTE)
    assert process.closes("XAUUSD").mean() == pytest.approx(3800, abs=10)


@pytest.fixture
def changing(launch, monkeypatch) -> Callable[..., Process]:
    """The process looks every twenty minutes for six and a half hours, and something changes after one."""
    monkeypatch.setattr("desk.collector.PAUSE", 1200.0)

    def changing(change: Callable[[Process], object], settings: str = "") -> Process:
        process, starts = launch(settings), []
        initialize = process.api.initialize
        process.api.initialize = lambda **options: starts.append(1) or initialize(**options)
        # a short history saves time, but the server's clock is learnt from a year of it
        process.clock.at(NOW, partial(setattr, process.api, "first_bar", NOW - 2 * DAY))
        process.clock.at(NOW + HOUR, partial(change, process))
        process.run_for(6 * HOUR + 30 * MINUTE)
        assert len(starts) == 1  # a new connection could be refused, for example while a window is open
        return process

    return changing


def assert_up_to_date(process: Process, market: str) -> None:
    assert process.ctx.store.load("broker", market)["t"].max() > process.clock.now() - 25 * MINUTE


def test_a_symbol_that_the_broker_renames_is_found_again(changing):
    def rename(process: Process) -> None:
        process.api.add("GOLD.x", 3700.0)
        del process.api.symbols["XAUUSD"]

    process = changing(rename)
    assert_up_to_date(process, "XAUUSD")
    recent = process.ctx.store.load("broker", "XAUUSD", NOW - 29 * DAY)
    assert recent["bc"].min() > 3650  # the last 30 days are those of one symbol
    assert board.beats(process.ctx.db)["collector"].status == "ok"


def test_the_collector_follows_the_trader_to_another_symbol(changing):
    def switch(process: Process) -> None:
        process.api.add("XAUUSD.r", 3500.0)
        posted(process, "XAUUSD.r")

    assert changing(switch).closes("XAUUSD")[-1] == pytest.approx(3500, abs=50)


def test_a_symbol_that_the_broker_withdraws_stays_a_failure_that_is_seen(changing):
    process = changing(lambda p: p.api.symbols.pop("EURUSD"))
    beat = board.beats(process.ctx.db)["collector"]
    assert beat.status == "degraded"
    assert "EURUSD" in beat.detail
    assert_up_to_date(process, "XAUUSD")


def test_a_wrong_name_in_the_settings_does_not_stop_the_other_markets(changing):
    process = changing(lambda p: p.api.symbols.pop("XAUUSD"), settings='[symbols]\nXAUUSD = "XAUUSD"\n')
    assert_up_to_date(process, "EURUSD")
    assert "XAUUSD" in board.beats(process.ctx.db)["collector"].detail


def test_a_market_that_the_broker_closes_for_new_positions_is_collected_all_the_same(changing):
    process = changing(lambda p: p.api.symbols["EURUSD"].update(trade_mode=p.api.SYMBOL_TRADE_MODE_CLOSEONLY))
    assert_up_to_date(process, "EURUSD")
    (row,) = [r for r in scanner.latest(process.ctx.db) if r.market == "EURUSD"]
    assert "broker nie pozwala otwierac pozycji w obie strony" in row.reasons


def risk_view(**values: float) -> board.RiskView:
    fields = {name: 0 for name in board.RiskView.model_fields} | {"halted": "", "over": ""} | values
    return board.RiskView.model_validate(fields)


def budget(process: Process) -> float | None:
    process.run_for(1 * MINUTE)
    return scanner.latest(process.ctx.db)[0].metrics.get("budget")


def test_the_scan_uses_the_risk_limit_that_the_trader_has_posted(launch):
    process = launch()
    board.post(process.ctx.db, risk_view(per_trade=7.5), NOW)
    assert budget(process) == 7.5


def test_before_the_first_word_of_the_trader_nothing_is_guessed(launch):
    assert budget(launch()) is None


def test_a_view_of_another_version_of_the_program_counts_as_none(launch):
    process = launch()
    for name in ("RiskView", "SymbolsView"):
        row = {"name": name, "ts": "2026-12-22T14:00:00.000+00:00", "payload": '{"other": 1}'}
        process.ctx.db.insert("board", row)
    assert budget(process) is None
