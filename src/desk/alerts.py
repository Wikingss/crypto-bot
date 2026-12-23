"""Messages to the owner's phone.

The journal is the outbox: whoever notices trouble writes a `critical` event, and only the supervisor
sends. A message can therefore be late but not lost; when the desk dies between the answer of the
service and the note of it, the message comes twice.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from desk.reports import describe, discreet, local
from desk.store.db import Database, Event, dumps, iso, parse

#: Most messages in any `WINDOW`. A phone that rings all night gets switched off.
LIMIT = 10
WINDOW = timedelta(minutes=10)
#: While something is open, a trader that keeps dying comes back within a minute. With the same last words
#: the phone rings only this often, and all of them stand in the journal.
SAME = timedelta(minutes=30)
#: Beginning of `ref` of a journal entry that goes to the phone although it is no alarm.
PHONE = "phone:"
TIMEOUT = httpx.Timeout(5)
#: An address that still does not work is mentioned again, so that it stands in the summary of every day.
REMINDER = timedelta(days=1)

_KEY = "alerts"
#: Enough for the longest summary of a day. The service itself takes 4096.
_LENGTH = 1600


def passed(since: datetime, now: datetime, span: timedelta) -> bool:
    """Has this much time gone by? Nobody waits for a time that a corrected clock has taken back."""
    return not since <= now < since + span


@dataclass
class Backoff:
    """Growing pauses between attempts: 5, 10, 20 ... at most 300 seconds."""

    failures: int = 0
    last: datetime | None = None
    pause: timedelta = timedelta()

    def failed(self, now: datetime) -> None:
        self.failures += 1
        self.last, self.pause = now, timedelta(seconds=min(5 * 2 ** (self.failures - 1), 300))

    def reset(self) -> None:
        self.failures, self.last, self.pause = 0, None, timedelta()

    def ready(self, now: datetime) -> bool:
        return self.last is None or passed(self.last, now, self.pause)


class Address:
    """A service outside the desk. An outage is journalled once a day, without the address: it is a secret."""

    def __init__(self, db: Database, http: httpx.Client, url: str, name: str, *, denial: str = "") -> None:
        """`denial` in the body of an answer means a refusal although the status says success."""
        self._db, self._http, self._name, self._denial = db, http, name, denial
        self.url = url.strip()
        self._backoff = Backoff()
        self._told: datetime | None = None
        """When the present outage was last journalled."""

    def ready(self, now: datetime) -> bool:
        return bool(self.url) and self._backoff.ready(now)

    def call(self, method: str, **request: Any) -> str:
        """What went wrong, or an empty text."""
        try:
            answer = self._http.request(method, self.url, timeout=TIMEOUT, **request)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            return type(exc).__name__
        if not answer.is_success:
            return f"kod {answer.status_code}"
        return "adres nieznany" if self._denial and self._denial in answer.text else ""

    def attempt(self, now: datetime, method: str, **request: Any) -> bool:
        """Call, and keep account of outages."""
        problem = self.call(method, **request)
        if problem:
            self._backoff.failed(now)
        else:
            self._backoff.reset()
        # a journal that is out of reach gets the note next time; what was delivered stays delivered
        with contextlib.suppress(sqlite3.Error):
            if problem and (self._told is None or passed(self._told, now, REMINDER)):
                self._note(f"nie dochodzi ({problem}), ponawiam", now, "warning")
                self._told = now
            elif not problem and self._told is not None:
                self._note("znowu dochodzi", now, "info")
                self._told = None
        return not problem

    def _note(self, text: str, now: datetime, severity: str) -> None:
        message = {"message": f"{self._name}: {text}"}
        self._db.log("supervisor", "system", message, now=now, severity=severity)


class Alerts:
    def __init__(self, db: Database, http: httpx.Client, url: str, *, hide: Sequence[str] = ()) -> None:
        self._db = db
        self._phone = Address(db, http, url, "powiadomienie na telefon")
        self._hide = (*hide, self._phone.url)
        self._position: int | None = None
        """Last event that needs no sending any more; `None` until it was read."""
        self._sent: list[datetime] = []
        self._unsaved = False
        self._deaths: list[Event] = []
        """Ends of the trader that the phone has told since it last said something else of the positions."""

    def say(self, text: str, *, urgent: bool = False) -> bool:
        """Send at once, past the journal and the limit: for a moment in which the journal is out of reach."""
        return bool(self._phone.url) and not self._phone.call("POST", **self._message(text, urgent=urgent))

    def flush(self, now: datetime, *, last: bool = False) -> bool:
        """Deliver what waits in the journal; cheap enough to be called every few seconds.

        The `last` time one message leaves in any case, because nobody would send it before the next start.
        Returns whether nothing waits any more.
        """
        position = self._load()
        if self._unsaved:
            self._save(now)
        if self._phone.url and not self._free(now) and not last:
            return False
        newest = int(self._db.query("SELECT COALESCE(MAX(id), 0) FROM events")[0][0])
        found = self._waiting(position, newest)
        if found and not self._phone.url:
            self._moved(newest, now)
            return True
        while waiting := [event for event in found if not self._rung(event)]:
            # the last message that may leave speaks for all the others, and that of a farewell as well:
            # a journal that takes no notes would stop it after the first one
            batch = waiting if last or self._free(now) <= 1 else waiting[:1]
            text, urgent = _wording(batch, now, whole=last)
            if not self._phone.attempt(now, "POST", **self._message(text, urgent=urgent)):
                return False
            self._sent.append(now)
            if _is_death(told := batch[-1]):  # of the others in a batch the owner has read only the number
                self._deaths = [d for d in self._deaths if _alike(d, told)] + [told]
            self._moved(told.id, now)
            found = [event for event in found if event.id > told.id]
        if found:  # nor does the next supervisor ring for them
            self._moved(newest, now)
        self._position = newest
        return True

    def _rung(self, event: Event) -> bool:
        """Has the phone rung a short time ago for a trader that has ended with the same words?"""
        return _is_death(event) and any(
            describe(told) == describe(event) and _alike(told, event) for told in self._deaths
        )

    def forget(self) -> None:
        """The trader works again: positions that it cannot close the next time are news.

        An end after which nothing was open is not. It may come back with every bar of the strategies.
        """
        self._deaths = [d for d in self._deaths if d.payload.get("open") == []]

    def _free(self, now: datetime) -> int:
        """How many messages may leave now."""
        self._sent = [t for t in self._sent if not passed(t, now, WINDOW)]
        return LIMIT - len(self._sent) if self._phone.ready(now) else 0

    def _waiting(self, after: int, newest: int) -> list[Event]:
        rows = self._db.query(
            "SELECT * FROM events WHERE id > ? AND id <= ? AND (severity = 'critical' OR ref LIKE ?)"
            " ORDER BY id",
            (after, newest, PHONE + "%"),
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

    def _message(self, text: str, *, urgent: bool) -> dict[str, Any]:
        text = discreet(text, self._hide)
        if len(text) > _LENGTH:
            text = text[: _LENGTH - 3] + "..."
        headers = {"Content-Type": "text/plain; charset=utf-8", "Title": "Trading desk"}
        if urgent:
            headers |= {"Title": "Trading desk: ALARM", "Priority": "urgent"}
        return {"content": text.encode(), "headers": headers}

    # -- position ----------------------------------------------------------------------------

    def _load(self) -> int:
        if self._position is None:
            row = self._db.one("SELECT value FROM controls WHERE key = ?", (_KEY,))
            try:
                stored = json.loads(row["value"]) if row else {}
                self._sent = [parse(t) for t in stored.get("sent", [])]
                self._position = int(stored.get("event", 0))
            except (ValueError, TypeError, AttributeError):
                self._position = 0  # an alarm that comes twice is better than one that never comes
        return self._position

    def _moved(self, position: int, now: datetime) -> None:
        # in memory first: a database that refuses the note must not make the phone ring again
        self._position, self._unsaved = position, True
        self._save(now)

    def _save(self, now: datetime) -> None:
        value = dumps({"event": self._position, "sent": [iso(t) for t in self._sent]})
        with self._db.write() as con:
            con.execute(
                "INSERT INTO controls(key, value, ts, actor) VALUES (?, ?, ?, 'supervisor')"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value, ts = excluded.ts",
                (_KEY, value, iso(now)),
            )
        self._unsaved = False


def _is_death(event: Event) -> bool:
    """Are these the last words of a trader that has ended by an error of the program?"""
    return "traceback" in event.payload


def _alike(told: Event, death: Event) -> bool:
    """Has the trader ended a short time ago as well, and with the same markets open?"""
    return told.payload.get("open") == death.payload.get("open") and not passed(told.ts, death.ts, SAME)


def _wording(batch: Sequence[Event], now: datetime, *, whole: bool) -> tuple[str, bool]:
    """One message for all of them, and whether it is urgent.

    With `whole` it says everything, the newest first, because a long message is cut. Otherwise only the
    newest is shown, and the others are counted.
    """
    texts = [
        f"{local(e.ts, now)} {describe(e)}" if e.severity == "critical" else describe(e)
        for e in reversed(batch)
    ]
    text = "\n".join(texts) if whole else texts[0]
    if len(batch) > 1 and not whole:
        text = f"i {len(batch)} kolejnych, ostatni: {text}"
    return text, any(e.severity == "critical" for e in batch)
