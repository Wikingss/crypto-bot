"""Operator switches: mode, kill switch, experiments. In doubt the answer is the safe one."""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

from desk.domain import Mode
from desk.store.db import Database, set_control

KILL_FILE = "KILL"
#: Name of the control with the mark of the account on which orders are allowed.
_ACCOUNT = "demo-account"


def mode(db: Database) -> Mode:
    control = db.control("mode")
    return Mode.DEMO if control is not None and control.value == Mode.DEMO else Mode.DRY_RUN


def set_mode(db: Database, value: Mode, *, actor: str, now: datetime, reason: str, account: str = "") -> None:
    """Only the command line allows orders, after the checks of `desk mode demo` and on one account."""
    if value is Mode.DEMO:
        db.set_control(_ACCOUNT, account, actor=actor, now=now, reason=reason)
    db.set_control("mode", value.value, actor=actor, now=now, reason=reason)


def confirmed(db: Database, account: str) -> bool:
    """Is it this account on which a person has allowed orders?"""
    control = db.control(_ACCOUNT)
    return bool(account) and control is not None and control.value == account


def mark(login: int, server: str) -> str:
    """An account the way it is recognised again. Two of them may look the same where they are shown."""
    return hashlib.sha256(f"{login} {server}".encode()).hexdigest()[:16]


def kill_files(state_dir: Path) -> list[Path]:
    """Every file with the name KILL, whatever its ending and its case.

    The Explorer hides the endings it knows, so what its owner has made and sees as KILL can be KILL.txt.
    """
    if not state_dir.is_dir():
        return []
    return [p for p in state_dir.iterdir() if p.name.partition(".")[0].strip().upper() == KILL_FILE]


def killed(db: Database, state_dir: Path) -> str:
    """Why nothing may be opened, or an empty text. The database or the file alone is enough."""
    control = db.control("kill")
    if control is not None and control.value != "off":
        last = db.events(kind="control", ref="kill", limit=1)
        reason = str(last[0].payload.get("reason", "")) if last else ""
        return f"wylacznik awaryjny ({control.actor}): {reason or 'bez podanego powodu'}"
    if files := kill_files(state_dir):
        return f"wylacznik awaryjny: istnieje plik {files[0].name}"
    return ""


def kill(db: Database, state_dir: Path, *, actor: str, now: datetime, reason: str) -> None:
    """The file is written first: it works even when the database is locked or damaged."""
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / KILL_FILE).write_text(reason, encoding="utf-8")
    db.set_control("kill", "on", actor=actor, now=now, reason=reason)


def release(db: Database, state_dir: Path, *, actor: str, now: datetime, reason: str) -> None:
    """All or nothing: while a file still holds the switch, nobody may read that it is released."""
    if not reason.strip():
        raise ValueError("podaj powod wznowienia")
    gone, released = list[Path](), False
    try:
        with db.write() as con:
            set_control(con, "kill", "off", actor=actor, now=now, reason=reason)
            for file in kill_files(state_dir):
                try:
                    if file.is_dir():
                        file.rmdir()
                    else:
                        file.unlink(missing_ok=True)
                except OSError as exc:
                    raise ValueError(f"wylacznik jest nadal wcisniety, usun recznie: {file}") from exc
                gone.append(file)
        released = True
    finally:
        for file in gone if not released else ():  # the last step of the change can fail as well
            file.touch()


def experiments(db: Database) -> bool:
    """May strategies without proof trade on the demo account? In DRY_RUN they always may."""
    control = db.control("experiments")
    return control is not None and control.value == "on"


def set_experiments(db: Database, value: bool, *, actor: str, now: datetime) -> None:
    db.set_control("experiments", "on" if value else "off", actor=actor, now=now)
