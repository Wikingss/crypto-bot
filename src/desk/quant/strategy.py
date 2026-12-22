"""What a strategy is: a pure function from closed bars to wishes, named by its code and parameters."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import numpy.typing as npt

from desk.quant.bars import Bars, Floats, Ints

Bools = npt.NDArray[np.bool_]


@dataclass(frozen=True)
class Plan:
    """One decision per bar, taken at the bar's close. The lab replays all, live trading takes the last."""

    side: Ints
    """1 to buy, -1 to sell, 0 to do nothing."""
    stop: Floats
    """Distance from the entry price to the protective stop, in price units."""
    target: Floats
    """Distance to the profit target; NaN when there is none."""
    hold_until: Ints
    """Latest moment to hold the position, in microseconds since 1970."""
    exit_long: Bools
    exit_short: Bools

    def __post_init__(self) -> None:
        columns = (self.side, self.stop, self.target, self.hold_until, self.exit_long, self.exit_short)
        if len({c.size for c in columns}) != 1:
            raise ValueError("kolumny planu maja rozna dlugosc")
        wanted = self.side != 0
        if not np.isin(self.side, (-1, 0, 1)).all():
            raise ValueError("kierunek musi byc rowny -1, 0 albo 1")
        if not (np.isfinite(self.stop[wanted]) & (self.stop[wanted] > 0)).all():
            raise ValueError("sygnal bez poprawnego stop lossa")

    @classmethod
    def idle(cls, n: int) -> Plan:
        no = np.zeros(n, dtype=bool)
        return cls(
            np.zeros(n, dtype=np.int64),
            np.full(n, np.nan),
            np.full(n, np.nan),
            np.zeros(n, dtype=np.int64),
            no,
            no.copy(),
        )


@lru_cache(maxsize=1)
def code_fingerprint() -> str:
    """Hash of all code that shapes a decision. An approval is tied to it: edited code is new code."""
    digest = hashlib.sha256()
    quant = Path(__file__).parent
    desk = quant.parent
    # the calendar module decides when a plan is cut short, the clock when a day begins and ends
    paths = [*quant.rglob("*.py"), desk / "clock.py", desk / "releases.py"]
    for path in sorted(paths, key=lambda p: p.relative_to(desk).as_posix()):
        digest.update(path.relative_to(desk).as_posix().encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))  # git on Windows rewrites line ends
    return digest.hexdigest()[:16]


@dataclass(frozen=True)
class Strategy(ABC):
    """Parameters are the dataclass fields. `decide` must not look at anything but the given bars."""

    family: ClassVar[str]
    version: ClassVar[int]
    minutes: ClassVar[int]
    """Length of a signal bar."""

    @property
    @abstractmethod
    def history_days(self) -> int:
        """Calendar days of bars after which the last decision no longer depends on older data."""

    @abstractmethod
    def decide(self, bars: Bars) -> Plan: ...

    def params(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def id(self) -> str:
        text = json.dumps(self.params(), sort_keys=True)
        return f"{self.family}-{hashlib.sha256(text.encode()).hexdigest()[:6]}"

    @property
    def fingerprint(self) -> str:
        text = json.dumps(
            [self.id, self.version, self.minutes, self.params(), code_fingerprint()], sort_keys=True
        )
        return hashlib.sha256(text.encode()).hexdigest()[:16]
