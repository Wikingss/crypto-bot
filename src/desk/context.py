"""Everything a process needs, opened in one place."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from desk.clock import Clock, SystemClock
from desk.config import Secrets, Settings, load
from desk.data.barstore import BarStore
from desk.store.db import Database

DEFAULT_CONFIG = Path("config/desk.toml")


@dataclass(frozen=True)
class Context:
    settings: Settings
    secrets: Secrets
    db: Database
    store: BarStore
    clock: Clock
    state_dir: Path
    """Database, kill file and logs. A replay of history gets a directory of its own."""


@contextmanager
def open_context(
    config: Path = DEFAULT_CONFIG, *, state: Path | None = None, clock: Clock | None = None
) -> Iterator[Context]:
    settings = load(config)
    state_dir = state or settings.state_dir
    with Database(state_dir / "desk.db") as db:
        yield Context(
            settings=settings,
            secrets=Secrets.load(settings.home / ".env"),
            db=db,
            store=BarStore(settings.data_dir / "bars"),
            clock=clock or SystemClock(),
            state_dir=state_dir,
        )
