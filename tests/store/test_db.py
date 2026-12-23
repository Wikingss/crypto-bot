"""Operational database: append-only hash-chained journal, controls, unique trade intents."""

import _thread
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from desk.store.db import Database, JournalBroken

T0 = datetime(2026, 1, 14, 15, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.sqlite3") as database:
        yield database


def test_events_come_back_in_order_with_their_payload(db: Database):
    db.log("trader", "signal", {"symbol": "XAUUSD", "side": 1}, now=T0, ref="abc")
    db.log("gate", "decision", {"approved": False}, now=T0, ref="abc", severity="warning")
    events = db.events()
    assert [e.kind for e in events] == ["decision", "signal"]  # newest first
    assert events[1].payload == {"symbol": "XAUUSD", "side": 1}
    assert events[1].ts == T0


def test_events_can_be_filtered(db: Database):
    db.log("trader", "signal", {}, now=T0, ref="a")
    db.log("gate", "decision", {}, now=T0, ref="b", severity="critical")
    assert [e.ref for e in db.events(kind="signal")] == ["a"]
    assert [e.ref for e in db.events(min_severity="warning")] == ["b"]
    assert [e.ref for e in db.events(ref="b")] == ["b"]


@pytest.mark.parametrize(
    ("chosen", "index"),
    [
        ({"kind": "signal"}, "events_kind"),
        ({"ref": "a"}, "events_ref"),
        ({"kind": "signal", "ref": "a", "min_severity": "warning", "before_id": 9}, "events_ref"),
    ],
)
def test_a_search_does_not_read_the_whole_journal(db: Database, monkeypatch, chosen, index):
    asked, query = [], db.query
    monkeypatch.setattr(db, "query", lambda sql, args: asked.append((sql, args)) or query(sql, args))
    db.events(**chosen)
    [(sql, args)] = asked
    plan = " ".join(r["detail"] for r in query(f"EXPLAIN QUERY PLAN {sql}", args))
    assert f"SEARCH events USING INDEX {index}" in plan


def test_history_cannot_be_edited_or_deleted_through_sql(db: Database):
    db.log("trader", "signal", {}, now=T0)
    for statement in ("UPDATE events SET actor = 'x'", "DELETE FROM events"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.write() as con:
            con.execute(statement)


def test_verification_finds_a_tampered_event(db: Database, tmp_path: Path):
    for i in range(5):
        db.log("trader", "signal", {"i": i}, now=T0)
    assert db.verify_journal() == 5
    with closing(sqlite3.connect(tmp_path / "desk.sqlite3")) as raw:
        raw.execute("PRAGMA journal_mode = TRUNCATE")  # Windows deletes no journal file that `db` holds open
        raw.executescript(
            "DROP TRIGGER events_no_update; UPDATE events SET payload = '{\"i\":99}' WHERE id = 3;"
        )
    with pytest.raises(JournalBroken, match="3"):
        db.verify_journal()


def test_chain_stays_intact_with_concurrent_writers(db: Database, tmp_path: Path):
    def burst(worker: int) -> None:
        with Database(tmp_path / "desk.sqlite3") as mine:
            for i in range(25):
                mine.log(f"w{worker}", "tick", {"i": i}, now=T0)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(burst, range(4)))
    assert db.verify_journal() == 100


def test_failed_transaction_leaves_nothing_behind(db: Database):
    def half_done() -> None:
        with db.write() as con:
            con.execute("INSERT INTO controls(key, value, ts, actor) VALUES ('a', '1', 'now', 'me')")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        half_done()
    assert db.control("a") is None


def test_a_stop_signal_while_a_change_begins_leaves_no_transaction_open(db: Database, monkeypatch):
    """Python delivers a signal when the statement is done, and by then the change has begun."""

    class Interrupted:
        def __init__(self, con: sqlite3.Connection) -> None:
            self.con = con

        def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
            answer = self.con.execute(sql, *args)
            if sql == "BEGIN IMMEDIATE":
                raise KeyboardInterrupt
            return answer

        def __getattr__(self, name: str) -> object:
            return getattr(self.con, name)

    con = db._connection()
    monkeypatch.setattr(db._local, "con", Interrupted(con))
    with pytest.raises(KeyboardInterrupt):
        db.set_control("a", "1", actor="x", now=T0)
    assert not con.in_transaction
    monkeypatch.setattr(db._local, "con", con)
    db.set_control("a", "2", actor="x", now=T0)
    assert db.control("a").value == "2"


def test_controls_remember_who_set_them(db: Database):
    db.set_control("kill", "on", actor="operator", now=T0)
    db.set_control("kill", "off", actor="cli", now=T0)
    control = db.control("kill")
    assert control is not None
    assert (control.value, control.actor) == ("off", "cli")
    assert [e.payload["value"] for e in db.events(kind="control")] == ["off", "on"]


def test_the_same_signal_can_create_only_one_intent(db: Database):
    row = {
        "mode": "DEMO",
        "strategy_id": "s1",
        "fingerprint": "f",
        "symbol": "XAUUSD",
        "side": 1,
        "signal_time": T0.isoformat(),
        "state": "PENDING",
        "volume": 0.01,
        "stop_distance": 10.0,
        "sl": 1990.0,
        "tp": 2020.0,
        "hold_until": T0.isoformat(),
        "risk_money": 10.0,
        "created": T0.isoformat(),
        "updated": T0.isoformat(),
    }
    db.insert("intents", {"id": "one", **row})
    with pytest.raises(sqlite3.IntegrityError):
        db.insert("intents", {"id": "two", **row})


def test_naive_timestamps_are_refused(db: Database):
    with pytest.raises(ValueError, match="UTC"):
        db.log("trader", "signal", {}, now=datetime(2026, 1, 14, 15, 0))  # noqa: DTZ001


def test_reopening_an_existing_file_keeps_data_and_schema(tmp_path: Path):
    path = tmp_path / "desk.sqlite3"
    with Database(path) as first:
        first.log("trader", "signal", {}, now=T0)
    with Database(path) as second:
        assert second.verify_journal() == 1


def test_a_newer_schema_is_refused_instead_of_damaged(tmp_path: Path):
    path = tmp_path / "desk.sqlite3"
    Database(path).close()
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError, match="nowsz"):
        Database(path)


def test_backup_is_a_complete_readable_copy(db: Database, tmp_path: Path):
    db.log("trader", "signal", {"x": 1}, now=T0)
    copy = db.backup(tmp_path / "backup" / "copy.sqlite3")
    with Database(copy) as restored:
        assert restored.events()[0].payload == {"x": 1}


def test_the_write_ahead_log_is_not_used(db: Database):
    # SQLite up to 3.51.2, bundled with every Python that MetaTrader5 supports on Windows, can corrupt a
    # WAL database when two connections write and checkpoint at the same moment. We have several writers.
    assert db.query("PRAGMA journal_mode")[0][0] == "truncate"
    assert db.query("PRAGMA synchronous")[0][0] == 2  # FULL


def test_a_change_that_cannot_be_finished_leaves_the_way_free(tmp_path):
    """Somebody who reads for too long may cost one change, but not every later one of all processes."""
    path = tmp_path / "desk.db"
    with Database(path, patience=0.05) as db, closing(sqlite3.connect(path, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM events").fetchall()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            db.set_control("mode", "DEMO", actor="cli", now=T0)
        reader.execute("COMMIT")

        with Database(path, patience=0.05) as other:
            other.set_control("experiments", "on", actor="cli", now=T0)
        db.set_control("kill", "on", actor="cli", now=T0)
        assert db.control("mode") is None
        assert [e.ref for e in db.events()] == ["kill", "experiments"]
        assert db.verify_journal() == 2


def test_a_file_that_is_no_database_is_let_go_at_once(tmp_path: Path, monkeypatch):
    path, made, connect = tmp_path / "desk.db", [], sqlite3.connect
    path.write_bytes(b"to nie jest baza" * 1000)

    def remembering(*args, **kwargs):
        made.append(connect(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(sqlite3, "connect", remembering)
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        Database(path)
    assert len(made) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):  # Windows would keep the file locked
        made[0].execute("SELECT 1")


class Slow:
    """Waits three times as long as it has been told to, as SQLite did on a busy Windows."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        try:
            return self.con.execute(sql, *args)
        except sqlite3.OperationalError:
            time.sleep(2 * self.con.execute("PRAGMA busy_timeout").fetchone()[0] / 1000)
            raise

    def __getattr__(self, name: str) -> object:
        return getattr(self.con, name)


@pytest.mark.parametrize("what", ["writing", "reading"])
def test_a_request_to_stop_is_heard_while_somebody_else_holds_the_file(tmp_path: Path, what):
    """SQLite would wait to the end first, and by then the supervisor ends a trader that has positions."""
    path = tmp_path / "desk.db"
    with Database(path) as db, closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        begun = time.monotonic()
        threading.Timer(0.2, _thread.interrupt_main).start()
        with pytest.raises(KeyboardInterrupt):
            db.events() if what == "reading" else db.log("trader", "signal", {}, now=T0)
        assert time.monotonic() - begun < 5
        other.execute("ROLLBACK")
        db.log("trader", "signal", {}, now=T0)
        assert len(db.events()) == 1


@pytest.mark.parametrize("what", ["opening it", "copying it"])
def test_whoever_comes_while_somebody_else_holds_the_file_waits(tmp_path: Path, what):
    path = tmp_path / "desk.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    with Database(path) as db, closing(other):
        db.log("trader", "signal", {}, now=T0)
        other.execute("BEGIN EXCLUSIVE")
        threading.Timer(0.5, lambda: other.execute("ROLLBACK")).start()
        begun = time.monotonic()
        with Database(path if what == "opening it" else db.backup(tmp_path / "copy.db")) as found:
            assert time.monotonic() - begun > 0.4
            assert len(found.events()) == 1


def test_a_healthy_journal_is_healthy_also_beside_somebody_who_writes(tmp_path: Path):
    """`desk doctor` looks at it while the desk works, and `desk mode demo` refuses after a wrong answer."""
    path = tmp_path / "desk.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    with Database(path) as db, closing(other):
        db.log("trader", "signal", {}, now=T0)
        other.execute("BEGIN EXCLUSIVE")
        threading.Timer(0.5, lambda: other.execute("ROLLBACK")).start()
        assert db.verify_journal() == 1


@pytest.mark.parametrize("slow", [False, True], ids=["as it is here", "slow"])
@pytest.mark.parametrize("what", ["writing", "reading", "one row", "finishing"])
def test_whoever_is_in_a_hurry_goes_by_the_clock(tmp_path: Path, monkeypatch, what, slow):
    """SQLite adds up the pauses it has asked for, and on Windows each of them takes far longer."""
    path = tmp_path / "desk.db"
    with Database(path) as db, closing(sqlite3.connect(path, isolation_level=None)) as other:
        if slow:
            monkeypatch.setattr(db._local, "con", Slow(db._connection()))
        if what == "finishing":  # somebody who reads lets a change begin, and holds up its end
            other.execute("BEGIN")
            other.execute("SELECT * FROM events").fetchall()
        else:
            other.execute("BEGIN IMMEDIATE" if what == "writing" else "BEGIN EXCLUSIVE")
        ask = {"reading": db.events, "one row": lambda: db.control("kill")}.get(
            what, lambda: db.set_control("kill", "on", actor="panel", now=T0)
        )
        db.patience = 1
        begun = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            ask()
        assert 0.9 < time.monotonic() - begun < 1.8
        other.execute("ROLLBACK")
        ask()


def test_whoever_is_in_a_hurry_does_not_ask_again_after_a_mistake(db: Database):
    db.patience = 3
    begun = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        db.query("SELECT * FROM somewhere")
    assert time.monotonic() - begun < 1.5


def test_whoever_is_in_a_hurry_goes_on_as_soon_as_the_others_are_done(tmp_path: Path):
    path = tmp_path / "desk.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    with Database(path) as db, closing(other), ThreadPoolExecutor(1) as pool:
        other.execute("BEGIN EXCLUSIVE")
        db.patience = 10
        begun = time.monotonic()
        pool.submit(lambda: (time.sleep(0.5), other.execute("ROLLBACK")))
        db.set_control("kill", "on", actor="panel", now=T0)
        assert 0.4 < time.monotonic() - begun < 3
        assert db.control("kill").value == "on"


def test_a_copy_of_a_locked_database_is_given_up(tmp_path: Path):
    path = tmp_path / "desk.db"
    with Database(path, patience=0.2) as db, closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            db.backup(tmp_path / "copy.db")
        other.execute("ROLLBACK")
        db.log("trader", "signal", {}, now=T0)
        with Database(db.backup(tmp_path / "second.db")) as copy:
            assert len(copy.events()) == 1
