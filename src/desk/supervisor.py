"""Keeps the desk running unattended: starts its processes, replaces dead and hanging ones, tells the owner.

This is a process of its own because the MetaTrader5 library holds Python's global lock while it waits
for the terminal: a trader whose terminal hangs cannot notice anything itself, not even in a thread.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import IO, Protocol

import httpx
import psutil

from desk import board, performance, switches
from desk.alerts import PHONE, Address, Alerts, Backoff, passed
from desk.clock import Clock, is_session, trading_day
from desk.context import DEFAULT_CONFIG, Context
from desk.domain import Mode
from desk.reports import AHEAD, LABELS, SUMMARY, WARSAW, alive, daily, discreet, halted, private, unsettled
from desk.store.db import Database, JournalBroken, iso

#: Every process of the desk and the command that runs it.
WORKERS = {"trader": "run", "collector": "collect", "agents": "agents", "api": "serve"}

STEP = 5.0
#: Seconds that a process gets to finish by itself. On Windows a sleeping Python learns of the request
#: only when it wakes up, and the processes sleep for up to ten seconds.
PATIENCE = 15.0
#: Silence is added up from look to look, at most this much at a time. After a sleep of the computer or a
#: correction of its clock every sign of life looks old, and nobody shall be stopped for that.
GLANCE = timedelta(seconds=15)
QUIET = timedelta(minutes=10)
#: Deaths in a row, without quiet minutes in between, that wake the owner.
ALARM = 3
#: So long at most a trader that keeps dying stays away from open positions, which only their stops guard.
ALONE = timedelta(minutes=1)
HANGS = timedelta(hours=1)
#: A request of the trader to close the terminal is forgotten after this long.
REQUEST = timedelta(minutes=5)
PING = timedelta(seconds=60)
OUTAGE = timedelta(seconds=30)
#: The last trades of a day are settled within minutes after its end.
SETTLED = timedelta(minutes=5)
#: Many brokers service their servers at that time. So much longer the summary waits for a shut gate to open.
SERVICE = timedelta(minutes=15)
COPIES = 14
#: Attempts at one daily copy. No more, because each one may fill the disk to the brim. And attempts to say
#: the last words, with a pause of `BREATH` seconds.
TRIES, BREATH = 3, 2.0
#: Seconds that a busy database gets when the desk ends, and from the second time on.
LEAVING, AT_LEAST = 5.0, 1.0
SPACE = 2 * 1024**3
LOG_SIZE = 5_000_000

_PAUSE = 0.2
_PAGE = "=== start"
_log = logging.getLogger(__name__)


class AlreadyRunning(RuntimeError):
    """Another process does this job in the same state directory."""


class Damaged(RuntimeError):
    """The database or its journal cannot be trusted any more."""


class Child(Protocol):
    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None:
        """Exit code, or `None` while the process runs."""

    def ask(self) -> None:
        """Request to finish. The process may ignore it."""

    def kill(self) -> None: ...


type Spawn = Callable[[Sequence[str], Path, Path], Child]


# -- the two systems -------------------------------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    import msvcrt

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _has_console() -> bool:
        return bool(_kernel32.GetConsoleProcessList((ctypes.c_uint32 * 1)(), 1))

    def _creation_flags() -> int:
        """A group of its own, so that Ctrl+Break can be addressed to this process alone.

        With a console the child shares it. Without one it would open a window, unless told not to.
        The priority is set because scheduled tasks run below normal and hand that down.
        """
        window = 0 if _has_console() else subprocess.CREATE_NO_WINDOW
        return subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.NORMAL_PRIORITY_CLASS | window

    def _ask(process: subprocess.Popen[bytes]) -> None:
        """Ctrl+Break reaches only processes on the sender's own console, so visit theirs if we have none."""
        visiting = not _has_console() and bool(_kernel32.AttachConsole(process.pid))
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
        finally:
            if visiting:
                _kernel32.FreeConsole()

    def _close_windows(pid: int) -> None:
        program = Path(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
        subprocess.run(  # noqa: S603 - without /F it does the same as a click on the cross
            [str(program), "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PATIENCE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )

    def _lock(file: IO[bytes]) -> bool:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(file: IO[bytes]) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _creation_flags() -> int:
        return 0

    def _ask(process: subprocess.Popen[bytes]) -> None:
        process.terminate()

    def _close_windows(pid: int) -> None:
        os.kill(pid, signal.SIGTERM)

    def _lock(file: IO[bytes]) -> bool:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(file: IO[bytes]) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def exclusive(path: Path, clock: Clock, patience: float = 0.0) -> Iterator[None]:
    """Hold a lock file. The system frees it when the holder dies, however it dies; the file means nothing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as file:
        for _ in range(round(patience / _PAUSE)):
            if _lock(file):
                break
            clock.sleep(_PAUSE)
        else:
            if not _lock(file):
                name = LABELS.get(path.stem, path.stem)
                raise AlreadyRunning(f"{name}: proces juz dziala w katalogu {path.parent}")
        try:
            yield
        finally:
            _unlock(file)


# -- processes -------------------------------------------------------------------------------------


class _Started:
    """A process of ours."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process, self.pid = process, process.pid

    def poll(self) -> int | None:
        return self._process.poll()

    def ask(self) -> None:
        _ask(self._process)

    def kill(self) -> None:
        self._process.kill()


class _Found:
    """A process that somebody else started. On Windows it cannot be asked, only ended."""

    def __init__(self, process: psutil.Process) -> None:
        self._process, self.pid = process, process.pid

    def poll(self) -> int | None:
        try:
            gone = not self._process.is_running() or self._process.status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            gone = True
        except psutil.AccessDenied:
            gone = False
        return 0 if gone else None

    def ask(self) -> None:
        self._process.terminate()

    def kill(self) -> None:
        self._process.kill()


class _Terminal(_Found):
    """MetaTrader keeps its settings when its window is closed, and may lose them when it is killed."""

    def ask(self) -> None:
        if self.poll() is None:
            _close_windows(self.pid)


def spawn(command: Sequence[str], log: Path, cwd: Path) -> Child:
    """Start a process that writes to a file, so that it needs neither a window nor a living parent."""
    environment = os.environ | {
        "PYTHONIOENCODING": "utf-8:backslashreplace",
        "PYTHONUNBUFFERED": "1",
        "PYTHONFAULTHANDLER": "1",
    }
    with log.open("ab") as output:
        return _Started(
            subprocess.Popen(  # noqa: S603 - the commands are our own
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                env=environment,
                start_new_session=True,
                creationflags=_creation_flags(),
            )
        )


def left_behind(*commands: Sequence[str]) -> list[Child]:
    """Processes that run exactly one of these commands and that nobody looks after: survivors of a crash.

    The program itself is not compared. In a virtual environment on Windows it is a small launcher that
    runs the real Python with the same arguments, and both have to go. Windows takes about a second to list
    the commands of all processes, so whoever has several commands asks for them together.
    """
    wanted = [arguments for command in commands if (arguments := list(command[1:]))]
    if not wanted:
        return []
    running = psutil.process_iter(["cmdline"])
    return [_Found(p) for p in running if (p.info["cmdline"] or [])[1:] in wanted]


def end(children: Sequence[Child], clock: Clock) -> list[Child]:
    """Ask all of them to finish, wait, then use force. Returns those that are still there."""
    for child in children:
        with contextlib.suppress(OSError, psutil.Error):
            child.ask()
    left = _wait(children, clock, PATIENCE)
    for child in left:
        with contextlib.suppress(OSError, psutil.Error):
            child.kill()
    return _wait(left, clock, PATIENCE)


def _wait(children: Sequence[Child], clock: Clock, seconds: float) -> list[Child]:
    # sleeps are counted, not measured: the clock may be corrected meanwhile
    for _ in range(round(seconds / _PAUSE)):
        if all(c.poll() is not None for c in children):
            break
        clock.sleep(_PAUSE)
    return [c for c in children if c.poll() is None]


def close_terminal(program: Path, clock: Clock) -> str:
    """Close every copy of this one program file, other terminals stay open. Says what came of it."""
    found: list[Child] = []
    for process in psutil.process_iter(["exe"]):
        with contextlib.suppress(OSError):
            if process.info["exe"] and os.path.samefile(process.info["exe"], program):
                found.append(_Terminal(process))
    if not found:
        return "nie znaleziono programu MetaTrader"
    stays = end(found, clock)
    return "program MetaTrader nie daje sie zamknac" if stays else "zamknieto program MetaTrader"


def _new_page(log: Path, now: datetime) -> Path:
    """Mark the beginning of a life, so that nobody takes the last words of an earlier one for new.

    Returns the file to write to: nowhere if the log is out of reach, a process matters more than its log.
    """
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):  # on Windows a file that somebody reads cannot be moved
            if log.stat().st_size > LOG_SIZE:
                log.replace(log.with_suffix(".old"))
        with log.open("a", encoding="utf-8") as file:
            file.write(f"{_PAGE} {iso(now)}\n")
    except OSError:
        return Path(os.devnull)
    return log


def _last_words(log: Path) -> str:
    try:
        with log.open("rb") as file:
            file.seek(max(0, file.seek(0, os.SEEK_END) - 4096))
            tail = file.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    return lines[-1][:200] if lines and not lines[-1].startswith(_PAGE) else ""


# -- the database ----------------------------------------------------------------------------------


def checked_copy(db: Database, target: Path, now: datetime) -> int:
    """Copy the live database and check the copy. Returns the number of journal entries.

    The live file itself is not checked: that takes long, and a long read keeps the trader from writing.
    A copy that fails is kept under another name and `Damaged` says what is wrong. One that is put in the
    place of the database opens nothing by itself: it does not know what has been switched off since.
    """
    part, journal = target.with_suffix(".part"), target.with_suffix(".part-journal")
    for old in (part, journal):  # SQLite refuses to write over what a power cut may have left there
        old.unlink(missing_ok=True)
    count, problem = 0, ""
    try:
        db.backup(part)
        with Database(part) as copy:
            count = copy.verify_journal()
            verdict = str(copy.query("PRAGMA integrity_check(1)")[0][0])
            problem = "" if verdict == "ok" else f"baza danych jest uszkodzona: {verdict}"
            if not problem:
                reason = f"baza przywrocona z kopii z {now.astimezone(WARSAW):%d.%m.%Y %H:%M}"
                switches.set_mode(copy, Mode.DRY_RUN, actor="kopia", now=now, reason=reason)
                copy.set_control("kill", "on", actor="kopia", now=now, reason=reason)
    except JournalBroken as exc:
        problem = str(exc)
    except sqlite3.OperationalError:  # no space or no access, which says nothing about the database
        part.unlink(missing_ok=True)
        raise
    except sqlite3.DatabaseError as exc:
        problem = f"baza danych jest uszkodzona: {exc}"
    if problem:
        with contextlib.suppress(OSError):  # the alarm matters more than the evidence
            part.replace(target.with_stem(f"{target.stem}-uszkodzona"))
        raise Damaged(problem)
    journal.unlink(missing_ok=True)  # it is empty now, but SQLite leaves it there
    part.replace(target)
    return count


def _prune(folder: Path) -> None:
    """Keep the youngest daily copies. Damaged ones are counted apart: they must not push out a good one."""
    rubbish = list(folder.glob("desk-????-??-??.part*"))  # a copy that a power cut has interrupted
    for pattern in ("desk-????-??-??.db", "desk-????-??-??-uszkodzona.db"):
        rubbish += sorted(folder.glob(pattern))[:-COPIES]
    for old in rubbish:
        with contextlib.suppress(OSError):
            old.unlink()


def last_session(now: datetime) -> date:
    """The latest trading day that is over."""
    day = trading_day(now) - timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


# -- the supervisor --------------------------------------------------------------------------------


@dataclass
class _Life:
    """One process from its start to its end."""

    child: Child
    started: datetime
    beat: board.Beat | None = None
    """Its latest sign of life."""
    silence: timedelta = timedelta()
    """Time since then, or since the start, as the supervisor itself has counted it."""

    def listen(self, beat: board.Beat | None, now: datetime, elapsed: timedelta) -> None:
        # until it speaks for the first time, the words of its predecessor are still there
        new = beat is not None and (self.beat is not None or self.started <= beat.time <= now + AHEAD)
        if new and beat != self.beat:
            self.beat, self.silence = beat, timedelta()
        else:
            self.silence += elapsed

    @property
    def silent(self) -> bool:
        """Longer than it may be? Starting takes a while, so the first sign of life has more time."""
        if self.beat is None:
            return self.silence > board.BUSY
        return not self.beat.alive(self.beat.time + self.silence)


@dataclass
class _Worker:
    name: str
    command: tuple[str, ...]
    log: Path
    life: _Life | None = None
    backoff: Backoff = field(default_factory=Backoff)
    hangs: list[datetime] = field(default_factory=list)
    alarmed: bool = False
    """The owner was woken because of it and waits for good news."""

    @property
    def label(self) -> str:
        return LABELS.get(self.name, self.name)

    def works(self, now: datetime) -> bool:
        """Is its sign of life fresh by the clock as well? Good news must be certain."""
        return self.life is not None and self.life.beat is not None and alive(self.life.beat, now)


@dataclass
class _Outage:
    """The database cannot be read or cannot be written, for example because the disk is full."""

    since: datetime
    logged: bool = False
    told: bool = False


class Supervisor:
    def __init__(
        self,
        ctx: Context,
        commands: Mapping[str, Sequence[str]],
        http: httpx.Client,
        spawn: Spawn = spawn,
    ) -> None:
        self._ctx, self._spawn, self._hide = ctx, spawn, private(ctx)
        self._workers = [
            _Worker(name, tuple(command), ctx.state_dir / "logs" / f"{name}.log")
            for name, command in commands.items()
        ]
        self._alerts = Alerts(ctx.db, http, ctx.secrets.alert_url, hide=self._hide)
        # healthchecks.io says "OK (not found)" to an address with a typing error
        self._watchdog = Address(
            ctx.db, http, ctx.secrets.ping_url, "sygnal dla straznika z zewnatrz", denial="not found"
        )
        self._looked: datetime | None = None
        self._pinged: datetime | None = None
        self._surprises: set[str] = set()
        self._writable = True
        self._outage: _Outage | None = None
        self._killed = False
        """The owner knows that the kill switch is on."""
        self._summed: date | None = None
        self._copied: date | None = None
        self._copying = Backoff()

    def step(self) -> None:
        """Look after everything once. Trouble in one part does not keep the others from being done."""
        now = self._now()
        elapsed = max(timedelta(), min(now - (self._looked or now), GLANCE))
        self._looked = now
        errors: list[sqlite3.Error] = []
        beats: dict[str, board.Beat] = {}
        attempt = partial(self._attempt, errors)
        readable = attempt("odczyt znakow zycia", lambda: beats.update(board.beats(self._ctx.db)))
        # nobody can show that he lives while the database takes nothing, so nobody is judged by it
        known = beats if readable and self._writable else None
        fine = [attempt(w.label, partial(self._look_after, w, known, elapsed)) for w in self._workers]
        self._writable = attempt("znak zycia nadzorcy", self._beat)
        fine.append(self._writable)
        if not errors:
            fine.append(attempt("wylacznik awaryjny", self._watch_the_switch))
            fine.append(attempt("terminal", self._wake_terminal))
            fine.append(attempt("podsumowanie dnia", self._summarise))
            fine.append(attempt("kopia bazy", self._copy))
            fine.append(attempt("alarmy", lambda: self._alerts.flush(self._now())))
        if all(fine) and not errors:
            attempt("sygnal na zewnatrz", self._ping)
        attempt("ocena bazy", lambda: self._judge_database(errors))

    def stop(self) -> None:
        """End every process of the desk."""
        left: list[Child] = []

        def sweep() -> None:
            # the system also knows a process whose start was interrupted half way
            left.extend(end(left_behind(*(w.command for w in self._workers)), self._ctx.clock))

        end([w.life.child for w in self._workers if w.life is not None], self._ctx.clock)
        self._attempt([], "zatrzymywanie procesow", sweep)
        self._attempt([], "pozegnanie", lambda: self._farewell(len(left)))

    # -- processes ---------------------------------------------------------------------------

    def _look_after(
        self, worker: _Worker, beats: Mapping[str, board.Beat] | None, elapsed: timedelta
    ) -> None:
        now, life = self._now(), worker.life
        if life is None:
            if worker.backoff.ready(now):
                self._start(worker)
            return
        life.started = min(life.started, now)  # the clock was set back: the sign of life will be older too
        code = life.child.poll()
        if code is not None:
            self._ended(worker, f"proces zakonczyl sie sam (kod {code})")
        elif beats is not None:
            life.listen(beats.get(worker.name), now, elapsed)
            if life.silent:
                self._replace(worker, life)
            elif worker.works(now) and passed(life.started, now, QUIET):
                self._recovered(worker)

    def _start(self, worker: _Worker) -> None:
        """Never beside an older copy: two traders on one account would double every order."""
        if survivors := left_behind(worker.command):
            if end(survivors, self._ctx.clock):
                self._ended(worker, "poprzedni proces nie daje sie zatrzymac")
                return
            self._tell("warning", f"{worker.label}: zatrzymano proces, ktory przetrwal poprzedniego nadzorce")
        now = self._now()
        log = _new_page(worker.log, now)
        try:
            child = self._spawn(worker.command, log, self._ctx.settings.home)
        except OSError as exc:
            self._ended(worker, f"nie da sie uruchomic ({exc.strerror or exc})")
        else:
            worker.life = _Life(child, now)

    def _ended(self, worker: _Worker, what: str, *, alarm: bool = False) -> None:
        worker.life = None
        worker.backoff.failed(self._now())
        if worker.name == "trader" and worker.backoff.pause > ALONE and self._may_hold():
            worker.backoff.pause = ALONE
        words = _last_words(worker.log)
        quote = f"; ostatni komunikat: {words}" if words else ""
        again = f"; ponowny start za {worker.backoff.pause.total_seconds():.0f} s"
        self._complain(worker, f"{what}{quote}{again}", alarm=alarm or worker.backoff.failures >= ALARM)

    def _may_hold(self) -> bool:
        """Is something open at the broker? Yes, as long as nobody can say."""
        try:
            return any(self._left_open())
        except sqlite3.Error:
            return True

    def _complain(self, worker: _Worker, what: str, *, alarm: bool) -> None:
        """One alarm for one trouble: the next words after it are that the process works again.

        What happens in between stands only in the log file, for whoever looks for the cause.
        """
        text = f"{worker.label}: {what}"
        if worker.alarmed:
            _log.warning("%s", discreet(text, self._hide))
            return
        told = self._tell("critical" if alarm else "warning", text)
        worker.alarmed = alarm and told

    def _replace(self, worker: _Worker, life: _Life) -> None:
        if end([life.child], self._ctx.clock):
            self._complain(worker, "proces nie daje znaku zycia i nie daje sie zatrzymac", alarm=True)
            return
        now = self._now()
        worker.hangs = [t for t in worker.hangs if not passed(t, now, HANGS)] + [now]
        what, again = "proces nie daje znaku zycia, zatrzymany", False
        if worker.name == "trader" and len(worker.hangs) > 1:
            # a new trader would hang on the same terminal
            closed = close_terminal(Path(self._ctx.settings.broker.terminal), self._ctx.clock)
            what, again = f"{what} drugi raz w ciagu godziny; {closed}", True
        self._ended(worker, what, alarm=again)

    def _wake_terminal(self) -> None:
        """Close a terminal that runs and answers nobody. The trader, who asks for it, starts it anew."""
        db = self._ctx.db
        for asked in db.events(ref=board.MUTE, limit=1):
            done = f"{board.MUTE}:{asked.id}"
            if passed(asked.ts, self._now(), REQUEST) or db.events(ref=done, limit=1):
                return
            # first the note, so that one request can never close it twice
            if self._tell("warning", "terminal nie odpowiada, zostanie uruchomiony od nowa", ref=done):
                program = Path(self._ctx.settings.broker.terminal)
                self._tell("warning", close_terminal(program, self._ctx.clock))

    def _recovered(self, worker: _Worker) -> None:
        worker.backoff.reset()
        if worker.name == "trader":
            self._alerts.forget()
        if worker.alarmed:
            worker.alarmed = False
            self._tell("info", f"{worker.label}: znowu pracuje", ref=f"{PHONE}{worker.name}")

    # -- signs of life -----------------------------------------------------------------------

    def _beat(self, status: str = "", detail: str = "") -> None:
        idle = [w.label for w in self._workers if w.life is None or w.life.silent]
        if not status:
            status, detail = ("degraded", f"nie pracuje: {', '.join(idle)}") if idle else ("ok", "")
        board.beat(self._ctx.db, "supervisor", self._now(), status=status, detail=detail, pid=os.getpid())

    def _ping(self) -> None:
        """Tell the outside service that all is well; its alarm goes off when these calls stop."""
        now, db = self._now(), self._ctx.db
        if not self._watchdog.ready(now) or not (self._pinged is None or passed(self._pinged, now, PING)):
            return
        stopped = switches.killed(db, self._ctx.state_dir) or halted(db, switches.mode(db))
        well = not stopped and all(w.works(now) for w in self._workers)
        if well and self._watchdog.attempt(now, "GET"):
            self._pinged = now

    def _watch_the_switch(self) -> None:
        """The owner hears of the kill switch, whoever has touched it: panel, command or file."""
        why = switches.killed(self._ctx.db, self._ctx.state_dir)
        if bool(why) is not self._killed:
            text = f"{why}; pozycje sa zamykane, nowych nie bedzie" if why else "wylacznik awaryjny zwolniony"
            if self._tell("warning" if why else "info", text, ref=f"{PHONE}kill"):
                self._killed = bool(why)

    # -- once a day --------------------------------------------------------------------------

    def _summarise(self) -> None:
        now, db = self._now(), self._ctx.db
        if (day := last_session(now - SETTLED)) == self._summed:
            return
        gate, end = board.read(db, board.GateView), performance.opening(day + timedelta(days=1))
        if gate and not gate.value.open and now < end + SETTLED + SERVICE:
            return
        mode, ref = switches.mode(db), f"{SUMMARY}{day}"
        if performance.days(db, mode, day, 1) and not db.events(ref=ref, limit=1):
            db.log("supervisor", "system", {"message": daily(db, mode, day, now=now)}, now=now, ref=ref)
        self._summed = day

    def _copy(self) -> None:
        now, db = self._now(), self._ctx.db
        if (day := last_session(now - SETTLED)) == self._copied or not self._copying.ready(now):
            return
        ref, folder = f"copy:{day}", self._ctx.state_dir / "backup"
        if not db.events(ref=ref, limit=1):
            self._beat("busy", "kopia i kontrola bazy")
            severity = "info"
            try:
                count = checked_copy(db, folder / f"desk-{day}.db", now)
                text = f"kopia bazy zapisana, wpisow w dzienniku: {count}"
            except Damaged as exc:
                severity, text = "critical", f"{exc}; dobre kopie sa w katalogu {folder}"
            except (OSError, sqlite3.Error) as exc:
                self._copying.failed(now)
                if self._copying.failures < TRIES:
                    return  # perhaps a virus scanner is just reading the new file
                severity, text = "warning", f"nie udalo sie zrobic kopii bazy: {exc}"
            _prune(folder)
            db.log("supervisor", "system", {"message": text}, now=now, ref=ref, severity=severity)
            if (free := shutil.disk_usage(self._ctx.state_dir).free) < SPACE:
                self._tell("critical", f"dysk jest prawie pelny, wolne {free / 1024**3:.1f} GB")
        self._copied = day
        self._copying.reset()

    # -- trouble -----------------------------------------------------------------------------

    def _attempt(self, errors: list[sqlite3.Error], name: str, action: Callable[[], object]) -> bool:
        """Do one part. Whatever goes wrong is told once, and the supervisor lives on."""
        try:
            action()
        except sqlite3.Error as exc:
            errors.append(exc)
            return False
        except Exception as exc:  # noqa: BLE001 - nobody restarts the supervisor in the middle of the night
            if name not in self._surprises:
                self._surprises.add(name)
                _log.error("%s\n%s", name, discreet(traceback.format_exc(), self._hide))
                self._tell("critical", f"nadzorca, {name}: {type(exc).__name__}: {exc}", kind="error")
            return False
        self._surprises.discard(name)
        return True

    def _judge_database(self, errors: Sequence[sqlite3.Error]) -> None:
        """The journal lies in the database, so its outage is told to the phone directly."""
        now, outage = self._now(), self._outage
        if not errors:
            self._outage = None
            if outage is not None and outage.logged:
                ref = f"{PHONE}database" if outage.told else ""
                self._tell("warning", "baza danych znowu odpowiada", ref=ref)
        elif outage is None:
            self._outage = _Outage(now)
        elif passed(outage.since, now, OUTAGE):
            text = f"baza danych nie odpowiada ({errors[0]}); desk nie moze pracowac"
            if not outage.logged:
                outage.logged = True
                _log.error("%s", discreet(text, self._hide))
            if not outage.told:
                outage.told = self._alerts.say(text, urgent=True)

    def _farewell(self, left: int) -> None:
        """Nobody tries again before the next start, so without the journal the phone hears it directly."""
        db = self._ctx.db
        db.patience = LEAVING  # whoever stops the desk may end it by force
        words = [self._last_words()]
        if left:
            text = f"desk zatrzymany, ale liczba procesow, ktore nadal dzialaja: {left}"
            words.insert(0, ("critical", text))
        told = True
        for severity, text in words:
            if not self._tell(severity, text, ref="" if severity == "critical" else f"{PHONE}stop"):
                told, db.patience = False, AT_LEAST
        text, urgent = "; ".join(text for _, text in words), any(s == "critical" for s, _ in words)
        for attempt in range(TRIES):
            if attempt:
                self._ctx.clock.sleep(BREATH)
            try:
                arrived = self._alerts.flush(self._now(), last=True)
            except sqlite3.Error:
                arrived, told, db.patience = True, False, AT_LEAST
            told = told or self._alerts.say(text, urgent=urgent)
            if told and arrived:
                break

    def _last_words(self) -> tuple[str, str]:
        """How urgent they are, and the words."""
        try:
            held, asked = self._left_open()
            booked = not unsettled(self._ctx.db, Mode.DEMO)
        except sqlite3.Error:
            self._ctx.db.patience = AT_LEAST
            unknown = "nie wiadomo, czy cos jest otwarte na rachunku demo"
            return "critical", f"desk zatrzymany, a baza danych nie odpowiada: {unknown}"
        left_open = []
        if held:
            text = f"na rachunku demo sa otwarte pozycje: {held}; pilnuje ich tylko stop loss u brokera"
            left_open.append(text)
        if asked:
            text = f"zlecenie bez odpowiedzi moglo otworzyc pozycje albo jeszcze to zrobi: {asked}"
            left_open.append(text)
        if left_open:
            return "critical", f"desk zatrzymany, a {'; '.join(left_open)}"
        text = "" if booked else "; pozycje sa zamkniete, wynik trafi do zapisow przy nastepnym starcie"
        return "info", f"desk zatrzymany{text}"

    def _left_open(self) -> tuple[str, str]:
        """Markets with a position at the broker, and those with an order that has had no answer.

        The trader closes everything before it leaves, unless it hung, was dead or had no connection.
        """
        closed = board.closed(self._ctx.db)
        left = [trade for trade in unsettled(self._ctx.db, Mode.DEMO) if trade["id"] not in closed]
        held, asked = dict[str, None](), dict[str, None]()
        for trade in left:
            (asked if trade["state"] in ("SENT", "UNKNOWN") else held)[trade["symbol"]] = None
        return ", ".join(held), ", ".join(asked)

    def _tell(self, severity: str, text: str, *, kind: str = "system", ref: str = "") -> bool:
        """False if the journal is out of reach. The log file has it then, and the outage is told apart."""
        text = discreet(text, self._hide)
        _log.log(logging.INFO if severity == "info" else logging.WARNING, "%s", text)
        try:
            self._ctx.db.log(
                "supervisor", kind, {"message": text}, now=self._now(), ref=ref, severity=severity
            )
        except sqlite3.Error:
            return False
        return True

    def _now(self) -> datetime:
        return self._ctx.clock.now()


def commands(config: Path, state_dir: Path) -> dict[str, list[str]]:
    """Command lines with full paths: they tell the processes of this desk from those of any other."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    start = [
        str(python),
        "-m",
        "desk",
        "--config",
        str(config.resolve()),
        "--state",
        str(state_dir.resolve()),
    ]
    return {name: [*start, word] for name, word in WORKERS.items()}


def run(ctx: Context, config: Path = DEFAULT_CONFIG) -> None:
    """Keep the desk running until interrupted. `config` is the file that its processes are started with."""
    with (
        exclusive(ctx.state_dir / "supervisor.lock", ctx.clock),
        _own_log(ctx.state_dir / "logs" / "supervisor.log"),
        httpx.Client() as http,
    ):
        supervisor = Supervisor(ctx, commands(config, ctx.state_dir), http)
        try:
            supervisor._tell("info", "desk uruchomiony", ref=f"{PHONE}start")
            while True:
                supervisor.step()
                ctx.clock.sleep(STEP)
        finally:
            supervisor.stop()


@contextmanager
def _own_log(path: Path) -> Iterator[None]:
    """Under the task scheduler nobody sees what the supervisor prints. It works without this file too."""
    handler: logging.Handler = logging.NullHandler()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=LOG_SIZE, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    level = _log.level
    _log.addHandler(handler)
    _log.setLevel(logging.INFO)
    try:
        yield
    finally:
        _log.removeHandler(handler)
        _log.setLevel(level)
        handler.close()
