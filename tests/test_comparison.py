"""Did the working desk hear the same signals as a replay of its days, and what is not a difference?"""

import shutil
import sqlite3
import threading
from datetime import UTC, date, datetime, timedelta

import pytest

from desk import registry
from desk.comparison import compare, describe
from desk.lab import report as lab
from desk.lab.universe import trials
from desk.performance import opening
from desk.store.db import Database, iso
from tests.factories import decision, intent, work
from tests.wishes import published

#: Monday and Tuesday, 12 and 13 October 2026.
START, END = opening(date(2026, 10, 12)), opening(date(2026, 10, 14))
#: Half past four in the afternoon in Poland.
T = datetime(2026, 10, 12, 14, 30, tzinfo=UTC)
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
GOLD, INDEX = (next(t for t in trials() if t.cell == cell) for cell in ("trend-gold", "noise-indices"))


class Books:
    """The journal of one desk: of the replay, or of the one that works."""

    def __init__(self, folder, *known) -> None:
        self.db = Database(folder / "desk.db")
        published(dict.fromkeys(known, "EXPERIMENT"), folder)
        registry.sync(self.db, lab.load(folder / "research" / "results.json"), now=START)

    def decides(self, *moments: datetime, trial=GOLD, **more) -> None:
        for moment in moments:
            decision(self.db, moment, strategy=trial.id, **more)


@pytest.fixture
def replay(tmp_path):
    books = Books(tmp_path / "replay", GOLD, INDEX)
    yield books
    books.db.close()


@pytest.fixture
def desk(tmp_path):
    """It works for the three hours around T."""
    books = Books(tmp_path / "var", GOLD, INDEX)
    work(books.db, T - HOUR, T + 2 * HOUR)
    yield books
    books.db.close()


def look(replay, desk, end=END):
    return compare(replay.db.path, desk.db.path, START, end)


def excuses(found) -> list[str]:
    return [s.excuse for s in found.alone]


def test_the_same_signals_agree_whatever_the_gate_made_of_them(replay, desk):
    replay.decides(T, T + HOUR)
    replay.decides(T, trial=INDEX, market="SPXUSD", side=-1)
    desk.decides(T, T + HOUR, ok=False)
    desk.decides(T, trial=INDEX, market="SPXUSD", side=-1)
    found = look(replay, desk)
    assert (found.both, found.alone) == (3, ())
    text = describe(found)
    assert "zgodne" in text
    assert "3" in text
    assert "tylko" not in text


@pytest.mark.parametrize("change", [{"trial": INDEX}, {"market": "XAGUSD"}, {"side": -1}])
def test_a_signal_is_the_same_only_when_everything_agrees(replay, desk, change):
    replay.decides(T)
    desk.decides(T, **change)
    found = look(replay, desk)
    assert found.both == 0
    assert sorted(s.replayed for s in found.alone) == [False, True]
    assert excuses(found) == ["", ""]


@pytest.mark.parametrize("replayed", [True, False])
def test_a_signal_that_only_one_of_the_two_has_is_told_with_its_polish_time(replay, desk, replayed):
    replay.decides(T + HOUR)
    desk.decides(T + HOUR)
    (replay if replayed else desk).decides(T, side=-1)
    found = look(replay, desk)
    [alone] = found.alone
    assert (alone.time, alone.strategy, alone.market, alone.side) == (T, GOLD.id, "XAUUSD", -1)
    assert (alone.replayed, alone.excuse) == (replayed, "")
    text = describe(found)
    where = "tylko w odtworzeniu" if replayed else "tylko w dzienniku"
    assert f"12.10.2026 16:30 XAUUSD, {GOLD.id}, sprzedaz: {where}" in text
    assert "zgodne" not in text
    assert "nie licze" not in text


@pytest.mark.parametrize(("count", "others"), [(13, ["- i jeszcze 3"]), (10, [])])
def test_no_more_than_ten_differences_are_listed(replay, desk, count, others):
    replay.decides(*(T + i * MINUTE for i in range(count)))
    text = describe(look(replay, desk))
    assert text.count("kupno") == 10
    assert "16:39" in text
    assert "16:40" not in text
    assert [line for line in text.splitlines() if "jeszcze" in line] == others


@pytest.mark.parametrize(
    ("first", "last", "excused"),
    [
        (T - HOUR, T + HOUR, True),
        (T, T + MINUTE, True),
        (T - 15 * MINUTE, T - 14 * MINUTE, True),  # it is back, but has hardly read its histories yet
        (T - 16 * MINUTE, T - 15 * MINUTE, False),
        (T + MINUTE, T + HOUR, False),
    ],
)
def test_what_the_desk_missed_while_it_did_not_work_is_no_difference(replay, desk, first, last, excused):
    replay.decides(T)
    with desk.db.write() as con:
        con.execute("DELETE FROM equity WHERE ts >= ? AND ts < ?", (iso(first), iso(last)))
    found = look(replay, desk)
    [excuse] = excuses(found)
    assert ("nie pracowal" in excuse) == excused
    assert ("1 z odtworzenia: system wtedy nie pracowal" in describe(found)) == excused
    assert ("16:30" in describe(found)) != excused


def test_a_desk_works_in_either_mode_and_no_minute_counts_twice(replay, desk):
    """In the minute in which the owner changes the mode there is a line of both."""
    replay.decides(T)
    with desk.db.write() as con:
        con.execute("UPDATE equity SET mode = 'DEMO' WHERE ts >= ?", (iso(T - 5 * MINUTE),))
        sql = "INSERT INTO equity SELECT 'DRY_RUN', ts, balance, equity, open_risk FROM equity WHERE ts = ?"
        con.execute(sql, (iso(T - 5 * MINUTE),))
    assert excuses(look(replay, desk)) == [""]
    with desk.db.write() as con:
        con.execute("DELETE FROM equity WHERE ts = ?", (iso(T - 8 * MINUTE),))
    [excuse] = excuses(look(replay, desk))
    assert "nie pracowal" in excuse


def test_a_suspended_strategy_is_silent_and_no_difference(replay, desk):
    replay.decides(T - 20 * MINUTE, T, T + HOUR)
    registry.suspend(desk.db, GOLD.id, actor="audytor", now=T - 10 * MINUTE, reason="proba")
    registry.resume(desk.db, GOLD.id, actor="panel", now=T + 10 * MINUTE, reason="proba")
    found = look(replay, desk)
    before, during, after = excuses(found)
    assert (before, after) == ("", "")
    assert f"{GOLD.id} byla wtedy wstrzymana" in during
    assert during in describe(found)


@pytest.mark.parametrize("retired", [True, False])
def test_a_strategy_that_only_one_of_the_two_knows_is_no_difference(tmp_path, desk, retired):
    """The study has changed since then."""
    replay = Books(tmp_path / "nowe", *([GOLD, INDEX] if retired else [INDEX]))
    if retired:
        published({INDEX: "EXPERIMENT"}, tmp_path)
        study = lab.load(tmp_path / "research" / "results.json")
        registry.sync(replay.db, study, now=T - HOUR)
    desk.decides(T)
    found = look(replay, desk)
    [excuse] = excuses(found)
    assert f"nie bylo wtedy strategii {GOLD.id}" in excuse
    assert f"1 z dziennika: {excuse}" in describe(found)
    replay.db.close()


@pytest.mark.parametrize("replayed", [True, False])
@pytest.mark.parametrize(
    ("trade", "excused"),
    [
        ({"opened": T - HOUR}, True),  # still open, and noted for the last time an hour before
        ({"closed": T + timedelta(seconds=20)}, True),
        ({"closed": T - MINUTE}, False),
        ({"closed": T - MINUTE, "updated": iso(T + HOUR)}, False),  # noticed an hour later
        ({"opened": T + 2 * HOUR}, False),
        ({"opened": T, "market": "XAGUSD"}, False),
        ({"opened": T, "strategy_id": INDEX.id}, False),
        ({"opened": T, "state": "ABANDONED"}, True),  # in doubt until then
        ({"opened": T - MINUTE, "state": "REJECTED"}, False),
    ],
)
def test_a_strategy_that_holds_a_trade_says_nothing_more(replay, desk, replayed, trade, excused):
    """Another capital and other contract terms allow other trades, and after them other signals follow."""
    talks, holds = (replay, desk) if replayed else (desk, replay)
    talks.decides(T)
    intent(holds.db, **{"strategy_id": GOLD.id, **trade})
    [excuse] = excuses(look(replay, desk))
    assert ("transakcja" in excuse) == excused


def test_only_what_was_played_is_compared(replay, desk):
    work(desk.db, START - HOUR, START + HOUR)
    work(desk.db, END - HOUR, END + HOUR)
    for moment in (START - MINUTE, END):
        replay.decides(moment)
        desk.decides(moment, side=-1)
    desk.decides(T + HOUR)
    assert (look(replay, desk).both, len(look(replay, desk).alone)) == (0, 1)
    assert look(replay, desk, end=T + HOUR).alone == ()  # somebody has stopped it at this moment


@pytest.mark.parametrize("missed", [(), (T - 5 * HOUR,)])
def test_without_a_signal_that_both_could_have_nothing_is_called_equal(replay, desk, missed):
    replay.decides(*missed)
    text = describe(look(replay, desk))
    assert "zgodne" not in text
    assert "nie bylo jak porownac" in text


def test_a_desk_that_did_not_work_on_these_days_cannot_be_compared(tmp_path, replay):
    replay.decides(T)
    nobody = tmp_path / "nikt" / "desk.db"
    assert compare(replay.db.path, nobody, START, END) is None
    assert not nobody.parent.exists()
    later = Books(tmp_path / "pozniej", GOLD)
    work(later.db, END, END + HOUR)
    assert look(replay, later) is None
    later.db.close()


def test_a_replay_that_is_stopped_before_the_desk_was_started_calls_no_day_missing(replay, desk):
    """The desk has worked on this very day, only later."""
    found = look(replay, desk, end=START + HOUR)
    assert "nie ma z czym porownac: w odtworzonym czasie system nie pracowal" in describe(found)


def test_the_books_of_the_desk_are_only_read(replay, desk):
    """Also while the desk itself is writing."""
    replay.decides(T)
    desk.decides(T)
    before = desk.db.path.read_bytes()
    with desk.db.write() as con:
        con.execute("DELETE FROM equity")
        assert look(replay, desk).both == 1
        assert desk.db.path.read_bytes() == before


def test_a_desk_that_is_writing_just_now_is_waited_for(replay, desk):
    """It writes all the time, and nobody wants to play the days once more because of that."""
    replay.decides(T)
    desk.decides(T)
    writer = sqlite3.connect(desk.db.path, isolation_level=None, check_same_thread=False)
    writer.execute("BEGIN EXCLUSIVE")
    ready = threading.Timer(0.3, writer.close)
    ready.start()
    assert look(replay, desk).both == 1
    ready.join()


def test_books_that_a_crash_has_cut_off_are_left_for_the_desk_to_repair(tmp_path, replay, desk):
    torn = tmp_path / "przerwana.db"
    with desk.db.write() as con:
        con.execute("PRAGMA cache_size = 1")  # so that the change reaches the file before it is complete
        con.execute("DELETE FROM equity")
        for part in ("", "-journal"):
            shutil.copy(f"{desk.db.path}{part}", f"{torn}{part}")
    before = torn.read_bytes()
    with pytest.raises(sqlite3.OperationalError):
        compare(replay.db.path, torn, START, END)
    assert torn.read_bytes() == before
