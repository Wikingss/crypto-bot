"""The process `agents`: runs each role when its time has come, and shows that it is alive.

What has been done is read from the journal, where every run names the time at which it was due. So
nothing is repeated after a restart or when the clock is set back. A run that was cut off counts as well:
its call may have been answered, and it has to be paid. Only a run that failed for a reason that passes
is tried again: a little later, a few times, and within the hours of its role.
"""

from __future__ import annotations

import json
import os
import sqlite3
import traceback
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path

import anthropic
import httpx
import httpx2

from desk import board
from desk.ai import auditor, researcher, scientist
from desk.ai.budget import Budget
from desk.ai.client import PASSING, AiUnavailable, ClaudeModel, Model, RoleContext, connect, strange
from desk.ai.sources import clean, plain
from desk.clock import NEW_YORK, flat_deadline, is_session
from desk.context import Context
from desk.reports import WARSAW, discreet, private
from desk.store.db import iso, parse

PROCESS = "agents"
PAUSE = 10.0
_DESK = Path(__file__).parents[1]

_MORNING, _SATURDAY = time(7, 0), time(9, 0)
#: How long the ideas of a Saturday can still be made up for, in case the computer was off.
_LATE = timedelta(hours=36)
#: How long a role waits after a failure that passes, and how often it tries again for the same due time.
_WAIT, _TRIES = timedelta(minutes=15), 3


def _briefing(now: datetime) -> datetime | None:
    day = now.astimezone(NEW_YORK).date()
    start = datetime.combine(day, _MORNING, NEW_YORK)
    return start if is_session(day) and start <= now < flat_deadline(day) else None


def _audit(now: datetime) -> datetime:
    return auditor.due(auditor.last_session(now))


def _ideas(now: datetime) -> datetime | None:
    local = now.astimezone(NEW_YORK)
    saturday = local.date() - timedelta(days=(local.weekday() - 5) % 7)
    start = datetime.combine(saturday, _SATURDAY, NEW_YORK)
    return start if start <= now < start + _LATE else None


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    run: Callable[[RoleContext, Model, datetime], int | str]
    """Returns the number of its report, or for the journal why nobody was asked."""
    due: Callable[[datetime], datetime | None]
    """Since when the role has had something to do, or None outside of its hours."""


ROLES = (
    Role(researcher.ROLE, researcher.run, _briefing),
    Role(auditor.ROLE, auditor.run, _audit),
    Role(scientist.ROLE, scientist.run, _ideas),
)


class Runner:
    def __init__(self, ctx: Context, feeds: httpx.Client, service: httpx2.Client) -> None:
        """`service` is the connection to the models. Without a usable key it is never touched."""
        self._ctx, self._db, self._hide = ctx, ctx.db, private(ctx)
        self._budget = Budget(ctx.db, ctx.settings.ai, ctx.clock)
        self._reach = RoleContext(ctx.settings, ctx.db, feeds, partial(discreet, hide=self._hide))
        self._forbidden = _forbidden(ctx)
        self._model: Model | None = None
        if not self._forbidden:
            client = connect(ctx.secrets.anthropic_api_key, self._busy, service)
            self._model = ClaudeModel(client, self._budget, self._hide)
        self._doing = ""
        for role in ROLES:
            if calls := self._unwritten(role):
                text = "przerwany w trakcie, sprobuje znowu w nastepnym terminie"
                self._write_down(role, role.due(parse(calls[-1]["ts"])), "interrupted", text)

    def step(self) -> None:
        """Do at most one thing that is due, and leave a sign of life."""
        now = self._ctx.clock.now()
        if self._model is not None and not self._budget.used_up():
            for role in ROLES:
                due = role.due(now)
                if due is not None and self._outcome(role, now) is None:
                    self._perform(role, due, self._model, now)
                    break
        now = self._ctx.clock.now()
        trouble = self._forbidden or self._budget.used_up()
        trouble = trouble or "; ".join(filter(None, (self._outcome(role, now) for role in ROLES)))
        self._beat("degraded" if trouble else "ok", trouble)

    def _outcome(self, role: Role, now: datetime) -> str | None:
        """How the run that is due went: empty for good, a text for bad, None when it is still to come."""
        due = role.due(now)
        if due is None:
            return None
        run = self._db.one(
            "SELECT ts, payload FROM events WHERE kind = 'ai' AND ref = ?"
            " AND json_extract(payload, '$.due') = ? ORDER BY id DESC LIMIT 1",
            (role.name, iso(due)),
        )
        if run is None:
            return None
        entry = json.loads(run["payload"])
        if entry["reason"] == "budget" and run["ts"][:10] < iso(now)[:10]:
            return None  # nothing was asked, and a new day has a limit of its own
        if entry["again"] and not run["ts"] <= iso(now) < entry["again"]:
            return None  # the wait is over, or nobody knows any more how long it was: the clock was set back
        return "" if entry["ok"] else str(entry["message"])

    def _perform(self, role: Role, due: datetime, model: Model, now: datetime) -> None:
        self._doing = role.name
        self._busy()
        report, reason, text, quoted = None, "", "", ""
        try:
            done = role.run(self._reach, model, now)
            if isinstance(done, int):
                report, text = done, f"raport {done}"
            else:
                text = done
        except AiUnavailable as exc:
            reason, text = exc.reason, str(exc)
        except Exception as exc:  # noqa: BLE001 - a mistake in one role must not stop the others
            reason, text = "error", f"nieoczekiwany blad {type(exc).__name__} w {_place(exc)}"
            quoted = str(exc)
        self._write_down(role, due, reason, text, report, quoted)

    def _write_down(
        self,
        role: Role,
        due: datetime | None,
        reason: str,
        text: str,
        report: int | None = None,
        quoted: str = "",
    ) -> None:
        """`quoted` may have words of a model or of the internet, so it stays out of the message, which
        goes to the phone."""
        now, calls = self._ctx.clock.now(), self._unwritten(role)
        cost = sum(call["usd"] for call in calls)
        text, quoted = (plain(clean(discreet(words, self._hide), 500)) for words in (text, quoted))
        text += f", koszt {cost:.3f} USD" if cost else ""
        again, waited = None, self._waited(role, due)
        if reason in PASSING and waited < _TRIES and role.due(now + _WAIT) == due:
            again = now + _WAIT
            text += f", sprobuje ponownie o {again.astimezone(WARSAW):%H:%M}"
        # Of a trouble that lasts, the owner hears when it begins and when the tries end, also for lack of
        # money. A limit that was reached is no trouble by itself, and it would be told again every day.
        quiet = not reason or (again if waited else reason == "budget")
        self._db.log(
            PROCESS,
            "ai",
            {
                "message": f"{role.name}: {text}",
                "ok": not reason,
                "reason": reason,
                "due": due and iso(due),
                "again": again and iso(again),
                "exception": quoted or None,
                "report": report,
                "call": calls[-1]["id"] if calls else None,
                "model": calls[-1]["model"] if calls else None,
                "cost_usd": round(cost, 4),
            },
            now=now,
            ref=role.name,
            severity="info" if quiet else "warning",
        )

    def _waited(self, role: Role, due: datetime | None) -> int:
        """How many times the run that was due has been put off to a later try."""
        count = self._db.query(
            "SELECT COUNT(*) FROM events WHERE kind = 'ai' AND ref = ?"
            " AND json_extract(payload, '$.due') = ? AND json_extract(payload, '$.again') IS NOT NULL",
            (role.name, due and iso(due)),
        )
        return int(count[0][0])

    def _unwritten(self, role: Role) -> list[sqlite3.Row]:
        """The calls that no entry tells of yet. At the start they come from a process that was cut off."""
        return self._db.query(
            "SELECT id, ts, model, COALESCE(cost_usd, reserved_usd) AS usd FROM ai_calls"
            " WHERE role = :role AND id > (SELECT COALESCE(MAX(json_extract(payload, '$.call')), 0)"
            " FROM events WHERE kind = 'ai' AND ref = :role) ORDER BY id",
            {"role": role.name},
        )

    def _busy(self) -> None:
        self._beat("busy", f"{self._doing} pracuje")

    def _beat(self, status: str, detail: str) -> None:
        board.beat(self._db, PROCESS, self._ctx.clock.now(), status=status, detail=detail, pid=os.getpid())


def _forbidden(ctx: Context) -> str:
    """Why no model may be asked as long as this process lives, or an empty text."""
    key = ctx.secrets.anthropic_api_key
    if not ctx.settings.ai.enabled:
        return "agenci AI sa wylaczeni w ustawieniach"
    if not key:
        return "brak klucza ANTHROPIC_API_KEY w pliku .env, po wpisaniu uruchom system ponownie"
    if strange(key):
        return "klucz ANTHROPIC_API_KEY ma niedozwolone znaki, po poprawieniu uruchom system ponownie"
    return ""


def _place(exc: Exception) -> str:
    """The last line of the desk itself, and not of a library, that led to it."""
    frames = traceback.extract_tb(exc.__traceback__)
    last = [f for f in frames if Path(f.filename).is_relative_to(_DESK)][-1]
    return f"{Path(last.filename).name}:{last.lineno}"


def run(ctx: Context) -> None:
    """Work until interrupted."""
    with (
        suppress(KeyboardInterrupt),
        httpx.Client() as feeds,
        # the client that the SDK would make, except that it takes no answer from another address
        anthropic.DefaultHttpxClient(follow_redirects=False) as service,
    ):
        runner = Runner(ctx, feeds, service)
        while True:
            runner.step()
            ctx.clock.sleep(PAUSE)
