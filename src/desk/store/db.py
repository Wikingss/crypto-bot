"""SQLite access: one file, short transactions, several processes.

The classic rollback journal is used instead of the write-ahead log. Every Python that the
MetaTrader5 package supports on Windows ships an SQLite with a known WAL bug that can corrupt the
file when two connections write at the same moment (fixed in 3.51.3), and the desk has several
writers. With a handful of small writes per second the slower journal costs nothing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any, Self

SCHEMA_VERSION = 1
SEVERITIES = ("debug", "info", "warning", "critical")
#: Seconds between two questions of somebody who is in a hurry.
_PAUSE = 0.02
_GENESIS = "0" * 64


class JournalBroken(RuntimeError):
    """The stored history does not match its own hashes."""


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    ts: datetime
    actor: str
    kind: str
    severity: str
    ref: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Control:
    key: str
    value: str
    ts: datetime
    actor: str


def iso(moment: datetime) -> str:
    """Fixed-width UTC text, so that text order is time order."""
    if moment.tzinfo is None:
        raise ValueError("czas bez strefy: oczekiwano UTC")
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


def dumps(value: Any) -> str:
    """Canonical JSON: the same content always gives the same text, hence the same hash."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash(prev: str, fields: Sequence[str]) -> str:
    return hashlib.sha256(json.dumps([prev, *fields], ensure_ascii=False).encode()).hexdigest()


class Database:
    """Safe to share between threads: every thread gets its own connection."""

    def __init__(self, path: Path | str, *, patience: float = 15) -> None:
        """`patience`: seconds to wait while another process holds the file."""
        self.path, self.patience = Path(path), patience
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        try:
            self._migrate()
        except BaseException:
            self.close()
            raise

    # -- connections -------------------------------------------------------------------------

    def _connection(self) -> sqlite3.Connection:
        con: sqlite3.Connection | None = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(
                self.path, timeout=self.patience, isolation_level=None, check_same_thread=False
            )
            con.row_factory = sqlite3.Row
            try:
                con.execute("PRAGMA journal_mode = TRUNCATE")
                # FULL: an order intent must survive a power cut, otherwise a restart could resend it
                con.execute("PRAGMA synchronous = FULL")
                con.execute("PRAGMA foreign_keys = ON")
            except sqlite3.Error:
                con.close()  # Windows would keep a damaged file locked, and nobody could replace it
                raise
            self._local.con = con
            with self._lock:
                self._all.append(con)
        return con

    def close(self) -> None:
        with self._lock:
            for con in self._all:
                con.close()
            self._all.clear()
        self._local = threading.local()

    def hurry(self, seconds: float) -> None:
        """From now on this thread waits only so long for whoever holds the file.

        SQLite only adds up the pauses that it has asked for. On Windows each of them takes far longer, and
        two seconds became five. So it waits no more by itself, and the clock says when it has been enough.
        """
        self.patience = seconds
        self._connection().execute("PRAGMA busy_timeout = 0")

    def _patiently[T](self, ask: Callable[[], T]) -> T:
        """Asks again until the time is up. Without a hurry it is, because SQLite has waited by itself."""
        end = time.monotonic() + self.patience
        while True:
            try:
                return ask()
            except sqlite3.OperationalError as exc:
                busy = getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
                if not busy or time.monotonic() >= end:
                    raise
                time.sleep(_PAUSE)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One atomic change. The write lock is taken up front, so there is no upgrade deadlock."""
        con = self._connection()
        try:
            # inside, because a stop signal is delivered right after it
            self._patiently(lambda: con.execute("BEGIN IMMEDIATE"))
            yield con
            self._patiently(lambda: con.execute("COMMIT"))
        except BaseException:
            # a commit fails too, when somebody reads for too long, and an open transaction would shut
            # out every other process; after some errors SQLite has already taken the change back
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise

    def query(self, sql: str, args: Sequence[Any] | Mapping[str, Any] = ()) -> list[sqlite3.Row]:
        return self._patiently(lambda: self._connection().execute(sql, args).fetchall())

    def one(self, sql: str, args: Sequence[Any] | Mapping[str, Any] = ()) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._patiently(lambda: self._connection().execute(sql, args).fetchone())
        return row

    def insert(self, table: str, row: Mapping[str, Any]) -> int:
        with self.write() as con:
            return insert(con, table, row)

    def _migrate(self) -> None:
        with self.write() as con:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"baza ma nowsza wersje ({version}) niz program ({SCHEMA_VERSION})")
            if version == 0:
                for statement in _statements(files("desk.store").joinpath("schema.sql").read_text("utf-8")):
                    con.execute(statement)
                con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def backup(self, target: Path) -> Path:
        """Consistent copy of the live database, safe while other processes write."""

        def give_up(status: int, *_: int) -> None:  # without this it would try for ever
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise sqlite3.OperationalError("database is locked")

        target.parent.mkdir(parents=True, exist_ok=True)
        copy = sqlite3.connect(target)
        try:
            self._connection().backup(copy, progress=give_up)
        finally:
            copy.close()
        return target

    # -- journal -----------------------------------------------------------------------------

    def log(
        self,
        actor: str,
        kind: str,
        payload: Mapping[str, Any],
        *,
        now: datetime,
        ref: str = "",
        severity: str = "info",
    ) -> int:
        with self.write() as con:
            return log(con, actor, kind, payload, now=now, ref=ref, severity=severity)

    def events(
        self,
        *,
        kind: str | None = None,
        ref: str | None = None,
        min_severity: str = "debug",
        before_id: int | None = None,
        limit: int = 200,
    ) -> list[Event]:
        """Newest first."""
        allowed = SEVERITIES[SEVERITIES.index(min_severity) :]
        # few entries share a reference, so its index is the better one: the plus rules out the other
        by_kind = "kind = ?" if ref is None else "+kind = ?"
        wanted = {by_kind: kind, "ref = ?": ref, "id < ?": before_id}
        given = {condition: value for condition, value in wanted.items() if value is not None}
        conditions = " AND ".join([*given, f"severity IN ({', '.join('?' * len(allowed))})"])
        rows = self.query(
            f"SELECT * FROM events WHERE {conditions} ORDER BY id DESC LIMIT ?",  # noqa: S608
            (*given.values(), *allowed, limit),
        )
        return [
            Event(
                r["id"],
                parse(r["ts"]),
                r["actor"],
                r["kind"],
                r["severity"],
                r["ref"],
                json.loads(r["payload"]),
            )
            for r in rows
        ]

    def verify_journal(self) -> int:
        """Recompute the whole chain; returns the number of events or raises at the first bad one."""
        prev, count = _GENESIS, 0
        for r in self._connection().execute("SELECT * FROM events ORDER BY id"):
            fields = [r["ts"], r["actor"], r["kind"], r["severity"], r["ref"], r["payload"]]
            if r["prev_hash"] != prev or r["hash"] != _hash(prev, fields):
                raise JournalBroken(f"dziennik zmieniony poza programem, wpis {r['id']}")
            prev, count = r["hash"], count + 1
        return count

    # -- operator switches -------------------------------------------------------------------

    def set_control(self, key: str, value: str, *, actor: str, now: datetime, reason: str = "") -> None:
        with self.write() as con:
            set_control(con, key, value, actor=actor, now=now, reason=reason)

    def control(self, key: str) -> Control | None:
        row = self.one("SELECT * FROM controls WHERE key = ?", (key,))
        return None if row is None else Control(row["key"], row["value"], parse(row["ts"]), row["actor"])


def insert(con: sqlite3.Connection, table: str, row: Mapping[str, Any]) -> int:
    """Insert inside an open transaction. Table and column names come from code, never from input."""
    names = [table, *row]
    if not all(n.isidentifier() for n in names):
        raise ValueError(f"niedozwolona nazwa: {names}")
    columns, marks = ", ".join(row), ", ".join("?" * len(row))
    cursor = con.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))  # noqa: S608
    return cursor.lastrowid or 0


def set_control(
    con: sqlite3.Connection, key: str, value: str, *, actor: str, now: datetime, reason: str
) -> None:
    """Turn an operator switch inside an open transaction, and write down who did it."""
    con.execute(
        "INSERT INTO controls(key, value, ts, actor) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET"
        " value = excluded.value, ts = excluded.ts, actor = excluded.actor",
        (key, value, iso(now), actor),
    )
    payload = {"key": key, "value": value, "reason": reason}
    log(con, actor, "control", payload, now=now, ref=key, severity="warning")


def log(
    con: sqlite3.Connection,
    actor: str,
    kind: str,
    payload: Mapping[str, Any],
    *,
    now: datetime,
    ref: str = "",
    severity: str = "info",
) -> int:
    """Append to the journal inside an open transaction, so a change and its record commit together."""
    last = con.execute("SELECT hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
    prev = last["hash"] if last else _GENESIS
    fields = [iso(now), actor, kind, severity, ref, dumps(dict(payload))]
    row = dict(zip(("ts", "actor", "kind", "severity", "ref", "payload"), fields, strict=True))
    return insert(con, "events", {**row, "prev_hash": prev, "hash": _hash(prev, fields)})


def _statements(script: str) -> Iterator[str]:
    """Split a script into complete statements (triggers contain semicolons of their own)."""
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
