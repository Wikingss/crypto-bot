"""The economic calendar: the program's own list of releases, checked against two outside sources.

The list in `desk.releases` decides. The outside sources can only add quiet windows and raise an alarm;
nothing they say removes a window.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from desk.clock import NEW_YORK
from desk.releases import QUIET_AFTER, Release, missing, official, windows
from desk.store.db import Database, iso, log, parse

OFFICIAL = "official"
#: Value of `blackouts.symbols` for a window that closes every market: no name, no exception.
EVERY_MARKET = ""

CALENDAR_AHEAD = timedelta(days=400)
WINDOWS_AHEAD = timedelta(days=60)
#: The owner is told this long before the list becomes too short, because a person has to extend it.
NOTICE = timedelta(days=30)

MOST_BYTES = 2 * 1024 * 1024
#: Limit of a single wait for the server, and the age at which a download that still goes on is given up.
WAIT, MOST_SECONDS = 5.0, 15.0
#: Longest pause that a server can ask for.
LONGEST_PAUSE = timedelta(days=7)
#: A week has about a hundred entries; a list of thousands is something else.
MOST_ENTRIES = 1000

_WARSAW = ZoneInfo("Europe/Warsaw")
_NAMES = {
    "NFP": "Raport z rynku pracy USA (NFP)",
    "CPI": "Inflacja w USA (CPI)",
    "FOMC": "Decyzja Fed o stopach (FOMC)",
}


@dataclass(frozen=True, slots=True)
class Event:
    time: datetime
    country: str
    """Currency of the country, as traders write it: USD, EUR."""
    title: str
    impact: str
    source: str
    fetched: datetime
    """When the desk took the entry over; an old value means that it may be out of date."""


@dataclass(frozen=True, slots=True)
class _Source:
    name: str
    """`ref` of its journal entries and `source` of its rows."""
    label: str
    url: str
    every: timedelta
    """Shortest pause after a good download."""
    retry: timedelta
    """Shortest pause after a failed one."""


FOREXFACTORY = _Source(
    "forexfactory",
    "ForexFactory",
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    every=timedelta(hours=1),
    retry=timedelta(hours=1),
)
FED = _Source(
    "fed",
    "Fed",
    "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    every=timedelta(days=7),
    retry=timedelta(days=1),
)


class _Unusable(Exception):
    """Why an answer is of no use, in words for the journal; never the words of the server."""

    def __init__(self, reason: str, pause: timedelta = timedelta(0)) -> None:
        super().__init__(reason)
        self.pause = pause


def upcoming(db: Database, now: datetime, ahead: timedelta) -> list[Event]:
    """Known events from now on, earliest first. The same release appears once per source."""
    rows = db.query(
        "SELECT * FROM calendar WHERE ts >= ? AND ts <= ? ORDER BY ts, source DESC, country DESC, title",
        (iso(now), iso(now + ahead)),
    )
    return [
        Event(parse(r["ts"]), r["country"], r["title"], r["impact"], r["source"], parse(r["fetched"]))
        for r in rows
    ]


def refresh(
    db: Database, http: httpx.Client, now: datetime, *, timer: Callable[[], float] = time.monotonic
) -> list[str]:
    """Bring calendar and quiet windows up to date. Returns what is wrong at this moment, for a person."""
    releases = official()
    _keep_official(db, releases, now)
    failures = []
    for source, take in ((FOREXFACTORY, _take_week), (FED, _take_meetings)):
        if _due(db, source, now):
            try:
                take(db, _download(http, source.url, now, timer), now)
            except _Unusable as exc:
                _note_failure(db, source, exc, now)
        failures += _failure(db, source)
    _give_notice(db, releases, now)
    urgent = [*_lacking(releases, now), *_compare_week(db, releases, now)]
    distant = _compare_meetings(db, releases, now)
    for texts, every in ((urgent, timedelta(days=1)), (distant, timedelta(days=7))):
        for text in texts:
            _say(db, "critical", text, every, now)
    return [*urgent, *distant, *failures]


# -- alarms --------------------------------------------------------------------------------------------


def _say(db: Database, severity: str, text: str, every: timedelta, now: datetime) -> None:
    """Journal a sentence, but the same one only once in a while."""
    row = db.one(
        "SELECT ts FROM events WHERE kind = 'calendar' AND ref = 'alarm'"
        " AND json_extract(payload, '$.message') = ? ORDER BY id DESC LIMIT 1",
        (text,),
    )
    if row is None or not parse(row["ts"]) <= now < parse(row["ts"]) + every:
        db.log("collector", "calendar", {"message": text}, now=now, ref="alarm", severity=severity)


def _lacking(releases: Iterable[Release], now: datetime) -> list[str]:
    if gaps := missing(releases, now):
        return [f"W kalendarzu programu brakuje: {', '.join(gaps)}. Bez tych dat system nie otwiera pozycji"]
    return []


def _give_notice(db: Database, releases: Iterable[Release], now: datetime) -> None:
    if (gaps := missing(releases, now + NOTICE)) and not missing(releases, now):
        text = f"Za {NOTICE.days} dni w kalendarzu programu zabraknie: {', '.join(gaps)}. Trzeba go uzupelnic"
        _say(db, "warning", text, timedelta(days=7), now)


def _compare_week(db: Database, releases: Iterable[Release], now: datetime) -> list[str]:
    if (good := _last_good(db, FOREXFACTORY)) is None:
        return []
    start, stop = parse(good[1]["start"]), parse(good[1]["stop"])
    rows = db.query(
        "SELECT ts, country, title FROM calendar WHERE source = ? AND ts >= ? AND ts < ?",
        (FOREXFACTORY.name, iso(start), iso(stop)),
    )
    theirs = {Release(parse(r["ts"]), kind) for r in rows if (kind := _kind(r["country"], r["title"]))}
    ours = {r for r in releases if start <= r.time < stop}
    return _differences(db, FOREXFACTORY, ours, theirs, now, "%d.%m.%Y %H:%M")


def _compare_meetings(db: Database, releases: Iterable[Release], now: datetime) -> list[str]:
    if (good := _last_good(db, FED)) is None:
        return []
    decisions = {r.time.astimezone(NEW_YORK).date(): r for r in releases if r.kind == "FOMC"}
    # the page names no hour, and years that the program does not know yet are no difference
    theirs = {
        decisions.get(day) or Release(_decision(day), "FOMC")
        for day in map(date.fromisoformat, good[1]["meetings"])
        if day.year <= max(decisions, default=day).year
    }
    ours = {r for r in decisions.values() if r.time > good[0]}
    return _differences(db, FED, ours, theirs, now, "%d.%m.%Y")


def _differences(
    db: Database, source: _Source, ours: set[Release], theirs: set[Release], now: datetime, form: str
) -> list[str]:
    """One sentence per release whose times differ. Times that only the source names are closed as well."""
    strange = [r for r in theirs - ours if r.time <= now + WINDOWS_AHEAD]
    with db.write() as con:
        _add_windows(con, strange, source.name, now, note=f" wedlug {source.label}")
    found = []
    for kind, after in QUIET_AFTER.items():
        own, given = (
            sorted(r.time for r in side if r.kind == kind) for side in (ours - theirs, theirs - ours)
        )
        if any(moment + after > now for moment in own + given):
            found.append(
                f"Rozne terminy {kind} (czas polski): kalendarz programu: {_polish(own, form)};"
                f" {source.label}: {_polish(given, form)}. W tych terminach system nie otwiera pozycji"
            )
    return found


def _polish(moments: Iterable[datetime], form: str) -> str:
    return ", ".join(f"{m.astimezone(_WARSAW):{form}}" for m in moments) or "brak"


# -- storage -------------------------------------------------------------------------------------------


def _keep_official(db: Database, releases: Iterable[Release], now: datetime) -> None:
    ahead = [r for r in releases if r.time <= now + CALENDAR_AHEAD]
    events = [Event(r.time, "USD", _NAMES[r.kind], "High", OFFICIAL, now) for r in ahead if r.time >= now]
    with db.write() as con:
        con.execute(
            "DELETE FROM calendar WHERE source = ? AND ts >= ?"
            " AND id NOT IN (SELECT value FROM json_each(?))",
            (OFFICIAL, iso(now), json.dumps([_id(e) for e in events])),
        )
        _add_events(con, events)
        _add_windows(con, [r for r in ahead if r.time <= now + WINDOWS_AHEAD], OFFICIAL, now)


def _id(event: Event) -> str:
    key = "|".join((event.source, iso(event.time), event.country, event.title))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _add_events(con: sqlite3.Connection, events: Iterable[Event]) -> None:
    """A known entry keeps the time at which it was taken over first."""
    con.executemany(
        "INSERT OR IGNORE INTO calendar(id, ts, country, title, impact, source, fetched)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(_id(e), iso(e.time), e.country, e.title, e.impact, e.source, iso(e.fetched)) for e in events],
    )


def _add_windows(
    con: sqlite3.Connection, releases: Iterable[Release], source: str, now: datetime, note: str = ""
) -> None:
    con.executemany(
        "INSERT OR IGNORE INTO blackouts(start, stop, symbols, reason, source, created)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (iso(w.start), iso(w.stop), EVERY_MARKET, w.reason + note, source, iso(now))
            for w in windows(releases)
            if w.stop > now
        ],
    )


# -- downloads -----------------------------------------------------------------------------------------


def _due(db: Database, source: _Source, now: datetime) -> bool:
    """Every attempt is in the journal, so the pause between two of them survives a restart."""
    last = db.events(kind="calendar", ref=source.name, limit=1)
    if not last or last[0].ts > now:  # nobody waits for a time that a corrected clock has taken back
        return True
    until = last[0].payload.get("retry_at")
    return now >= (parse(until) if until else last[0].ts + source.every)


def _failure(db: Database, source: _Source) -> list[str]:
    last = db.events(kind="calendar", ref=source.name, limit=1)
    return [str(e.payload["message"]) for e in last if e.severity == "warning"]


def _last_good(db: Database, source: _Source) -> tuple[datetime, dict[str, Any]] | None:
    """Time and content of the newest download that could be read."""
    row = db.one(
        "SELECT ts, payload FROM events WHERE kind = 'calendar' AND ref = ? AND severity = 'info'"
        " ORDER BY id DESC LIMIT 1",
        (source.name,),
    )
    return None if row is None else (parse(row["ts"]), json.loads(row["payload"]))


def _note_failure(db: Database, source: _Source, exc: _Unusable, now: datetime) -> None:
    text = f"{source.label}: kalendarza nie pobrano ({exc}), zostaja poprzednie dane"
    payload = {"message": text, "retry_at": iso(now + max(source.retry, exc.pause))}
    db.log("collector", "calendar", payload, now=now, ref=source.name, severity="warning")


def _download(http: httpx.Client, url: str, now: datetime, timer: Callable[[], float]) -> bytes:
    headers = {"User-Agent": "desk-calendar/0.1", "Accept-Encoding": "identity"}
    begun, body = timer(), bytearray()
    try:
        with http.stream("GET", url, headers=headers, follow_redirects=False, timeout=WAIT) as answer:
            if answer.status_code != httpx.codes.OK:
                pause = _asked_pause(answer.headers.get("retry-after", ""), now)
                raise _Unusable(f"kod {answer.status_code}", pause)
            for piece in answer.iter_raw():  # raw: a small answer that unpacks to gigabytes stays small
                body += piece
                if len(body) > MOST_BYTES:
                    raise _Unusable("odpowiedz ma wiecej niz 2 MB")
                if timer() - begun > MOST_SECONDS:
                    raise _Unusable("pobieranie trwalo za dlugo")
    except httpx.HTTPError as exc:
        raise _Unusable(f"brak polaczenia, {type(exc).__name__}") from exc
    return bytes(body)


def _asked_pause(header: str, now: datetime) -> timedelta:
    """`Retry-After` as seconds or a date; nonsense asks for nothing."""
    text = header.strip()
    if text.isdecimal():
        return timedelta(seconds=min(int(text[:12]), LONGEST_PAUSE.total_seconds()))
    try:
        return min(parsedate_to_datetime(text) - now, LONGEST_PAUSE)
    except (ValueError, TypeError, OverflowError):
        return timedelta(0)


# -- ForexFactory --------------------------------------------------------------------------------------


def _take_week(db: Database, body: bytes, now: datetime) -> None:
    try:
        listed = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise _Unusable("odpowiedz nie jest kalendarzem") from exc
    if not isinstance(listed, list) or not 0 < len(listed) <= MOST_ENTRIES:
        raise _Unusable("odpowiedz nie jest kalendarzem")
    events = sorted(filter(None, (_listed(item, now) for item in listed)), key=lambda e: e.time)
    if not events:
        raise _Unusable("brak czytelnych publikacji z tego tygodnia")
    sunday = _sunday(events[len(events) // 2].time)  # one odd entry does not move the week
    following = sunday + timedelta(days=7)
    # the file changes some time at the weekend, not at midnight
    if not sunday - timedelta(days=3) <= now < following + timedelta(days=1):
        raise _Unusable("to kalendarz innego tygodnia")
    kept = [
        e
        for e in events
        if sunday <= e.time < following and (e.impact == "High" or _kind(e.country, e.title))
    ]
    text = f"ForexFactory: tydzien od {sunday:%d.%m.%Y}, waznych publikacji: {len(kept)} z {len(listed)}"
    payload = {"message": text, "start": iso(sunday), "stop": iso(following)}
    with db.write() as con:
        con.execute(
            "DELETE FROM calendar WHERE source = ? AND ts >= ? AND ts < ?",
            (FOREXFACTORY.name, iso(sunday), iso(following)),
        )
        _add_events(con, kept)
        log(con, "collector", "calendar", payload, now=now, ref=FOREXFACTORY.name)


#: Drawn as nothing, although Unicode counts them as letters, marks or symbols.
_BLANK = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0"
    + "".join(map(chr, (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0))))
)


def _listed(item: object, now: datetime) -> Event | None:
    """One entry of the file, or None when it cannot be read or lies far from now."""
    if not isinstance(item, dict):
        return None
    values = (item.get(key) for key in ("date", "country", "title", "impact"))
    when, country, title, impact = (v if isinstance(v, str) else "" for v in values)
    try:
        moment = datetime.fromisoformat(when)
        near = moment.tzinfo is not None and abs(moment - now) < timedelta(days=15)
    except ValueError:
        return None
    country, title = _visible(country, 8), _visible(title, 200)
    if not (near and country and title):
        return None
    return Event(moment.astimezone(UTC), country, title, _visible(impact, 8), FOREXFACTORY.name, now)


def _visible(text: str, most: int) -> str:
    """Text of a stranger as one line of at most `most` characters, without those that nobody can see."""
    spaced = "".join(" " if c.isspace() else c for c in text)
    seen = "".join(c for c in spaced if unicodedata.category(c)[0] != "C" and c not in _BLANK)
    return " ".join(seen.split())[:most]


#: ForexFactory's names of the releases. ADP's employment change and the Fed's minutes are other events.
_TITLES = {
    "NFP": re.compile(r"(us )?non-?farm (employment change|payrolls)", re.IGNORECASE),
    "CPI": re.compile(r"(us )?(core )?cpi [my]/[my]", re.IGNORECASE),
    "FOMC": re.compile(r"federal funds rate|fomc statement", re.IGNORECASE),
}


def _kind(country: str, title: str) -> str | None:
    if country != "USD":
        return None
    return next((kind for kind, pattern in _TITLES.items() if pattern.fullmatch(title)), None)


def _sunday(moment: datetime) -> datetime:
    """Beginning of the week as ForexFactory counts it, in New York."""
    day = moment.astimezone(NEW_YORK).date()
    first = day - timedelta(days=(day.weekday() + 1) % 7)
    return datetime(first.year, first.month, first.day, tzinfo=NEW_YORK)


# -- the Fed's page ------------------------------------------------------------------------------------

_CELL = re.compile(
    r">\s{0,20}(?P<year>20\d\d) FOMC Meetings"
    r"|fomc-meeting__month[^>]{0,200}>\s{0,20}(?:<strong>)?\s{0,20}(?P<month>[A-Za-z/]{3,20})"
    r"|fomc-meeting__date[^>]{0,200}>\s{0,20}(?P<days>[^<]{1,60})<"
)
_DAYS = re.compile(r"(?:\d{1,2}\s*[-\u2013]\s*)?(?P<last>\d{1,2})[\s*]*(?:(?P<note>\(.*\))\s*)?")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _take_meetings(db: Database, body: bytes, now: datetime) -> None:
    meetings = sorted(d for d in _meetings(body.decode("utf-8", "replace")) if _decision(d) > now)
    if not meetings:
        raise _Unusable("strona nie zawiera przyszlych posiedzen")
    text = f"Fed: przyszlych posiedzen na stronie: {len(meetings)}, najblizsze {meetings[0]:%d.%m.%Y}"
    payload = {"message": text, "meetings": [d.isoformat() for d in meetings]}
    db.log("collector", "calendar", payload, now=now, ref=FED.name)


def _decision(day: date) -> datetime:
    """The Fed announces its decision at 14:00 New York time on the last day of the meeting."""
    return datetime(day.year, day.month, day.day, 14, tzinfo=NEW_YORK).astimezone(UTC)


def _meetings(page: str) -> set[date]:
    """Last day of every listed meeting: the day of the decision."""
    year, month, found = 0, "", set()
    for cell in _CELL.finditer(page):
        if cell["year"]:
            year = int(cell["year"])
        elif cell["month"]:
            month = cell["month"].split("/")[-1][:3].lower()  # Apr/May 30-1 ends in May
        elif (days := _DAYS.fullmatch(cell["days"])) and month in _MONTHS:
            note = (days["note"] or "").lower()
            if "notation vote" not in note and "cancel" not in note:
                with suppress(ValueError):  # the 31st of a shorter month, or a cell before any year
                    found.add(date(year, _MONTHS.index(month) + 1, int(days["last"])))
    return found
