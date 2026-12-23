"""Stand-ins for the world around the supervisor: a clock, processes, the owner's two addresses."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from desk import board
from desk.config import Secrets, Settings
from desk.context import Context
from desk.data.barstore import BarStore
from desk.store.db import Database
from desk.supervisor import Supervisor

ALERTS = "https://ntfy.example/bardzo-tajny-kanal"
PINGS = "https://ping.example/tajny-identyfikator"
REACHABLE = Secrets(alert_url=ALERTS, ping_url=PINGS)


def until(condition: Callable[[], object], seconds: float = 20) -> None:
    """Wait for something that real processes do."""
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "to trwa za dlugo"
        time.sleep(0.02)


class FakeClock:
    """Time passes only when somebody sleeps or a test moves it."""

    def __init__(self, start: datetime) -> None:
        self.time = start
        self.on_sleep: Callable[[], None] | None = None

    def now(self) -> datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += timedelta(seconds=seconds)
        if self.on_sleep is not None:
            self.on_sleep()

    def forward(self, seconds: float) -> datetime:
        self.time += timedelta(seconds=seconds)
        return self.time


class RunningClock:
    """For tests with real processes: starts at a chosen moment and runs with the computer."""

    def __init__(self, start: datetime) -> None:
        self._start, self._zero = start, time.monotonic()

    def now(self) -> datetime:
        return self._start + timedelta(seconds=time.monotonic() - self._zero)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class Internet:
    """Both addresses of the owner. `answer` is a status code, or an error of the network."""

    def __init__(self) -> None:
        self.answer: int | Exception = 200
        self.refusals = 0
        """So many of the next requests are refused, whatever the answer is."""
        self.body = b"OK"
        self.requests: list[httpx.Request] = []
        self.messages: list[str] = []
        self.pings = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.refusals:
            self.refusals -= 1
            return httpx.Response(503)
        if self.answer == 200:
            if str(request.url) == PINGS:
                self.pings += 1
            else:
                self.messages.append(request.content.decode("utf-8"))
        return httpx.Response(self.answer, content=self.body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


class FakeChild:
    """A process as the supervisor sees it."""

    def __init__(self, name: str, pid: int, born: datetime) -> None:
        self.name, self.pid, self.born = name, pid, born
        self.code: int | None = None
        self.silent = False
        self.polite = True
        self.immortal = False
        self.asked = False
        self.killed = False

    def poll(self) -> int | None:
        return self.code

    def ask(self) -> None:
        self.asked = True
        if self.polite:
            self.code = 0

    def kill(self) -> None:
        self.killed = True
        if not self.immortal:
            self.code = -9


class Desk:
    """A supervisor with four processes that work as long as the test does not say otherwise."""

    def __init__(
        self, db: Database, folder: Path, now: datetime, secrets: Secrets = REACHABLE, **settings: object
    ) -> None:
        self.db, self.clock, self.internet = db, FakeClock(now), Internet()
        nowhere = {"terminal": str(folder / "MT5" / "terminal64.exe")}  # never the one of this computer
        self.ctx = Context(
            settings=Settings.model_validate({"broker": nowhere, **settings, "home": folder}),
            secrets=secrets,
            db=db,
            store=BarStore(folder / "bars"),
            clock=self.clock,
            state_dir=folder,
        )
        self.born: list[FakeChild] = []
        self.fails_to_start: dict[str, OSError] = {}
        self.beats = True
        # the folder makes these command lines unique, so no real process can be taken for one of them
        self.commands = {
            name: ["python", "-m", "desk-test", str(folder), name]
            for name in ("trader", "collector", "agents", "api")
        }
        self.http = self.internet.client()
        self.supervisor = Supervisor(self.ctx, self.commands, self.http, spawn=self.spawn)

    def spawn(self, command: Sequence[str], log: Path, cwd: Path) -> FakeChild:
        name = command[-1]
        if name in self.fails_to_start:
            raise self.fails_to_start[name]
        self.born.append(FakeChild(name, 1000 + len(self.born), self.clock.now()))
        return self.born[-1]

    def __getitem__(self, name: str) -> FakeChild:
        """The youngest process of that name."""
        return next(c for c in reversed(self.born) if c.name == name)

    def lives(self, name: str) -> int:
        """How many times the process was started."""
        return sum(c.name == name for c in self.born)

    def step(self, seconds: float = 5) -> None:
        """Let time pass; every process that is not silent gives a sign of life; the supervisor looks."""
        now = self.clock.forward(seconds)
        for child in self.born:
            if self.beats and child.code is None and not child.silent:
                board.beat(self.db, child.name, now, pid=child.pid)
        self.supervisor.step()

    def run(self, seconds: float) -> None:
        end = self.clock.now() + timedelta(seconds=seconds)
        while self.clock.now() < end:
            self.step()

    def journal(self, severity: str = "warning") -> list[str]:
        """Messages of at least this severity, oldest first."""
        return [str(e.payload.get("message")) for e in reversed(self.db.events(min_severity=severity))]
