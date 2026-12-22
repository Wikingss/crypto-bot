"""The signals of a replay beside those of the working desk, for the same days and the same prices.

Both have read the same finished minute bars, so the same strategies should have wanted the same. A signal
that one of them could not have for another reason says nothing about that and is told apart.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from desk.reports import WARSAW
from desk.store.db import iso, parse

_MINUTE = timedelta(minutes=1)
#: The desk notes its account in every minute in which it works. Whoever has begun less than this before
#: the end of a bar may still have been reading his histories.
_AWAKE = 15 * _MINUTE
#: So many differences are told one by one.
_LISTED = 10


class _Signal(NamedTuple):
    time: str
    market: str
    strategy: str
    side: int


@dataclass(frozen=True, slots=True, order=True)
class Unmatched:
    """A signal that only one of the two has."""

    time: datetime
    market: str
    strategy: str
    side: int
    replayed: bool
    """Only in the replay, otherwise only in the journal of the desk."""
    excuse: str
    """Why the other one could not have it. Empty: the two disagree."""


@dataclass(frozen=True, slots=True)
class Comparison:
    both: int
    alone: tuple[Unmatched, ...]


def compare(replay: Path, desk: Path, start: datetime, end: datetime) -> Comparison | None:
    """Lay the books of a replay beside those of the desk, two database files.

    `None` when the desk has not worked in this time.
    """
    if not desk.exists():
        return None
    with closing(_Books(replay)) as played, closing(_Books(desk)) as real:
        if not real.minutes(start, end):
            return None
        shown, heard = played.signals(start, end), real.signals(start, end)
        alone = [_unmatched(s, True, _asleep(real, s) or real.excuse(s, "w systemie")) for s in shown - heard]
        alone += [_unmatched(s, False, played.excuse(s, "w odtworzeniu")) for s in heard - shown]
    return Comparison(len(shown & heard), tuple(sorted(alone)))


def describe(found: Comparison | None) -> str:
    """The result for the owner."""
    if found is None:
        return (
            "Sygnalow nie ma z czym porownac: w odtworzonym czasie system nie pracowal"
            " albo nie mial polaczenia z brokerem."
        )
    lines, differences = [], [s for s in found.alone if not s.excuse]
    if differences:
        ours = sum(s.replayed for s in differences)
        lines.append(
            f"Sygnaly ROZNE niz w dzienniku pracujacego systemu: wspolne {found.both},"
            f" tylko w odtworzeniu {ours}, tylko w dzienniku {len(differences) - ours}."
        )
        lines += [f"- {_line(s)}" for s in differences[:_LISTED]]
        if len(differences) > _LISTED:
            lines.append(f"- i jeszcze {len(differences) - _LISTED}")
        lines.append(
            "Obie strony powinny widziec te same zamkniete swiece minutowe. Roznica znaczy, ze ktoras miala"
            " inne (przerwa w notowaniach, poprawka brokera) albo ze program zmienil sie od tych dni."
        )
    elif found.both:
        lines.append(f"Sygnaly zgodne z dziennikiem pracujacego systemu: wspolnych {found.both}.")
    else:
        lines.append("Sygnalow nie bylo jak porownac: nie ma zadnego, ktory obie strony mogly miec.")
    if excused := Counter((s.replayed, s.excuse) for s in found.alone if s.excuse):
        lines.append("Tych nie licze jako roznic, bo druga strona nie mogla ich miec:")
        for (replayed, excuse), count in excused.most_common():
            lines.append(f"- {count} z {'odtworzenia' if replayed else 'dziennika'}: {excuse}")
    return "\n".join(lines)


def _line(signal: Unmatched) -> str:
    side = "kupno" if signal.side > 0 else "sprzedaz"
    where = "tylko w odtworzeniu" if signal.replayed else "tylko w dzienniku"
    time = f"{signal.time.astimezone(WARSAW):%d.%m.%Y %H:%M}"
    return f"{time} {signal.market}, {signal.strategy}, {side}: {where}"


def _unmatched(signal: _Signal, replayed: bool, excuse: str) -> Unmatched:
    return Unmatched(parse(signal.time), *signal[1:], replayed, excuse)


def _asleep(desk: _Books, signal: _Signal) -> str:
    end = parse(signal.time)
    if desk.minutes(end - _AWAKE, end + _MINUTE) > _AWAKE // _MINUTE:
        return ""
    return "system wtedy nie pracowal, nie mial polaczenia z brokerem albo dopiero wczytywal historie"


class _Books:
    """The database of a desk, only for reading. Every answer is short, because the desk may be writing."""

    def __init__(self, path: Path) -> None:
        self._con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)

    def close(self) -> None:
        self._con.close()

    def minutes(self, start: datetime, end: datetime) -> int:
        """In how many minutes has the desk worked?"""
        sql = "SELECT COUNT(DISTINCT ts) FROM equity WHERE mode IN ('DRY_RUN', 'DEMO') AND ts >= ? AND ts < ?"
        return int(self._ask(sql, iso(start), iso(end))[0][0])

    def signals(self, start: datetime, end: datetime) -> set[_Signal]:
        """All about which the gate has decided, whatever it said."""
        sql = (
            "SELECT json_extract(payload, '$.signal_time') AS time, json_extract(payload, '$.market'),"
            " json_extract(payload, '$.strategy'), json_extract(payload, '$.side')"
            " FROM events WHERE kind = 'gate' AND time >= ? AND time < ?"
        )
        return {_Signal(*row) for row in self._ask(sql, iso(start), iso(end))}

    def excuse(self, signal: _Signal, where: str) -> str:
        """Why the strategy could not say this here, or nothing."""
        time, market, name, _ = signal
        sql = (
            "SELECT json_extract(payload, '$.status') FROM events WHERE kind = 'strategy'"
            " AND json_extract(payload, '$.strategy') = ? AND ts <= ? ORDER BY id DESC LIMIT 1"
        )
        known = self._ask(sql, name, time)
        if not known or known[0][0] == "RETIRED":
            return f"{where} nie bylo wtedy strategii {name}"
        if known[0][0] == "SUSPENDED":
            return f"{where} strategia {name} byla wtedy wstrzymana"
        # the gate is not asked about a second trade of the same strategy in the same market
        sql = (
            "SELECT 1 FROM intents WHERE strategy_id = ? AND market = ? AND created <= ? AND"
            " (state NOT IN ('CLOSED', 'REJECTED', 'ABANDONED') OR COALESCE(close_time, updated) >= ?)"
        )
        if self._ask(sql, name, market, time, time):
            return (
                f"{where} trwala juz transakcja tej strategii na tym rynku"
                " (inny kapital i inne warunki kontraktow daja inne transakcje)"
            )
        return ""

    def _ask(self, sql: str, *args: Any) -> list[Any]:
        return self._con.execute(sql, args).fetchall()
