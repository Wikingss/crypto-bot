"""The supervisor: processes come back, hanging ones are replaced, silence outside means trouble."""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psutil
import pytest

from desk import board, supervisor, switches
from desk.alerts import PHONE
from desk.config import BrokerSettings, Secrets
from desk.context import Context
from desk.domain import Mode
from desk.store.db import Database, insert, iso
from desk.supervisor import AlreadyRunning, Supervisor, exclusive, left_behind
from tests.factories import equity, intent
from tests.supervisor_doubles import ALERTS, REACHABLE, Desk, FakeChild, FakeClock, RunningClock, until

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)  # Tuesday, 10:00 in New York
EVENING = datetime(2027, 1, 5, 22, 0, tzinfo=UTC)  # the trading day ends


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.db") as database:
        database.query("PRAGMA synchronous = OFF")  # hours of the desk in seconds; no power cut to survive
        yield database


@pytest.fixture
def desk(db: Database, tmp_path: Path) -> Iterator[Desk]:
    found = Desk(db, tmp_path, NOW)
    yield found
    found.http.close()


# -- starting and restarting -----------------------------------------------------------------------


def test_all_processes_start_at_once(desk):
    desk.step()
    assert [c.name for c in desk.born] == ["trader", "collector", "agents", "api"]
    desk.run(60)
    assert len(desk.born) == 4


def pauses(desk, name: str, times: int) -> list[float]:
    """How long this process stays away each time it dies."""
    found = []
    for _ in range(times):
        dead = desk[name]
        dead.code = 1
        desk.step(1)
        died = desk.clock.now()
        while desk[name] is dead:
            desk.step(1)
        found.append((desk[name].born - died).total_seconds())
    return found


def test_a_process_that_keeps_dying_is_restarted_with_growing_pauses(desk):
    desk.step()
    assert pauses(desk, "trader", 9) == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    assert desk.lives("api") == 1


@pytest.mark.parametrize("state", ["CLOSING", "UNKNOWN"])
def test_a_trader_that_keeps_dying_comes_back_to_an_open_position_within_a_minute(desk, state):
    """Only the stop loss at the broker looks after it meanwhile, and nobody ends it in time."""
    held = intent(desk.db, mode="DEMO", state=state)
    desk.step()
    assert pauses(desk, "api", 7)[-1] == 300
    assert pauses(desk, "trader", 7) == [5, 10, 20, 40, 60, 60, 60]
    with desk.db.write() as con:
        con.execute("UPDATE intents SET state = 'CLOSED' WHERE id = ?", (held,))
    assert pauses(desk, "trader", 1) == [300]


def test_a_position_that_the_trader_has_closed_before_it_went_needs_nobody(desk):
    held = intent(desk.db, mode="DEMO")
    desk.db.log("trader", "error", {"trades": [held]}, now=desk.clock.now(), ref=board.CLOSED)
    desk.step()
    assert pauses(desk, "trader", 7)[-1] == 300


def test_a_trader_comes_back_soon_while_nobody_can_say_whether_something_is_open(desk, monkeypatch):
    def broken(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(supervisor, "unsettled", broken)
    desk.step()
    assert pauses(desk, "trader", 7)[-1] == 60


def test_after_ten_quiet_minutes_the_next_pause_is_short_again(desk):
    desk.step()
    for _ in range(4):
        desk["trader"].code = 1
        desk.run(60)
    desk.run(600)
    lives, messages = desk.lives("trader"), len(desk.internet.messages)
    desk["trader"].code = 1
    desk.step()
    desk.step()
    assert desk.lives("trader") == lives + 1
    desk.run(700)
    assert len(desk.internet.messages) == messages  # one death is nothing to call anybody about


def dies(desk: Desk, end: str, **known: object) -> None:
    """The trader ends with these words, and a minute goes by."""
    payload = {"message": f"trader zatrzymany przez blad RuntimeError: proba; {end}", "traceback": "x"}
    desk.db.log("trader", "error", payload | known, now=desk.clock.now(), severity="critical")
    desk["trader"].code = 1
    desk.run(60)


@pytest.mark.parametrize(
    ("end", "known"),
    [
        ("NIE UDALO SIE zamknac pozycji: XAUUSD", {"open": ["XAUUSD"]}),
        ("nie wiadomo, czy cos jest otwarte", {}),
    ],
    ids=["left open", "nobody knows"],
)
def test_the_same_last_words_are_news_again_after_the_trader_has_worked(desk, end, known):
    """Its position was closed, and later another one could not be. Nobody waits half an hour for that."""
    desk.step()
    dies(desk, end, **known)
    dies(desk, end, **known)
    assert len(desk.internet.messages) == 1
    desk.run(660)
    dies(desk, end, **known)
    assert [end in text for text in desk.internet.messages] == [True, True]


def test_an_error_that_leaves_nothing_open_rings_twice_an_hour_although_the_trader_works_in_between(desk):
    """It can come back with every bar of the strategies."""
    desk.step()
    for _ in range(4):
        dies(desk, "nic nie jest otwarte", open=[])
        desk.run(14 * 60)
    assert len(desk.internet.messages) == 2


def test_the_other_processes_work_on_and_do_not_make_the_phone_forget(desk):
    """It would ring every minute for a trader that keeps dying beside a position which cannot be closed."""
    desk.run(15 * 60)
    for _ in range(29):
        dies(desk, "NIE UDALO SIE zamknac pozycji: XAUUSD", open=["XAUUSD"])
    assert len([text for text in desk.internet.messages if "XAUUSD" in text]) == 1


def test_a_program_that_cannot_be_started_does_not_stop_the_others(desk):
    desk.fails_to_start["trader"] = FileNotFoundError(2, "nie ma takiego pliku")
    desk.run(30)
    assert {c.name for c in desk.born} == {"collector", "agents", "api"}
    assert "nie ma takiego pliku" in desk.journal()[0]
    del desk.fails_to_start["trader"]
    desk.run(30)
    assert desk.lives("trader") == 1


def test_the_owner_is_woken_when_a_process_dies_again_and_again_and_told_when_it_is_over(desk):
    desk.step()
    for _ in range(3):
        desk["collector"].code = 7
        desk.run(45)
    assert len(desk.journal("critical")) == 1
    assert "zbieranie notowan" in desk.journal("critical")[0]
    assert "kod 7" in desk.journal("critical")[0]
    assert len(desk.internet.messages) == 1
    desk["collector"].code = 7
    desk.run(200)
    assert len(desk.internet.messages) == 1  # one alarm for one trouble
    assert len(desk.journal()) == 3  # and no new line for every further attempt
    desk.run(700)
    assert len(desk.internet.messages) == 2
    assert "znowu pracuje" in desk.internet.messages[1]
    assert desk.internet.requests[-1].headers.get("Priority") is None


def test_a_single_death_is_a_warning_with_the_last_words_of_the_process(desk, tmp_path):
    desk.step()
    log = tmp_path / "logs" / "trader.log"
    with log.open("a", encoding="utf-8") as file:
        file.write("Traceback\nBrokerError: terminal nie odpowiada na rachunku 51234567\n\n")
    desk["trader"].code = 1
    desk.step()
    (message,) = desk.journal()
    assert "BrokerError: terminal nie odpowiada" in message
    assert "51234567" not in message
    assert desk.internet.messages == []


def test_a_log_does_not_grow_without_limit(desk, tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "LOG_SIZE", 1000)
    log = tmp_path / "logs" / "trader.log"
    log.parent.mkdir()
    for text in ("najstarsze", "stare"):
        log.write_text(text * 1000, encoding="utf-8")
        if desk.born:
            desk["trader"].code = 1
        desk.run(15)
    assert log.with_suffix(".old").read_text(encoding="utf-8").startswith("stare")
    assert log.stat().st_size < 1000
    assert sorted(p.name for p in log.parent.iterdir() if "trader" in p.name) == ["trader.log", "trader.old"]


def test_words_of_an_earlier_life_are_not_quoted(desk, tmp_path):
    desk.step()
    with (tmp_path / "logs" / "trader.log").open("a", encoding="utf-8") as file:
        file.write("stary blad\n")
    desk["trader"].code = 1
    desk.run(20)
    desk["trader"].code = 1
    desk.step()
    assert "ostatni komunikat: stary blad" in desk.journal()[0]
    assert "komunikat" not in desk.journal()[1]


# -- hanging processes -----------------------------------------------------------------------------


def test_a_silent_process_is_stopped_and_replaced_and_the_others_are_left_alone(desk):
    desk.run(30)
    old = desk["trader"]
    old.silent = True
    desk.run(60)
    assert old.code is None
    desk.run(30)
    assert old.asked
    assert not old.killed
    assert desk["trader"] is not old
    assert [desk.lives(n) for n in ("trader", "collector", "agents", "api")] == [2, 1, 1, 1]
    assert "nie daje znaku zycia" in desk.journal()[0]


def test_a_process_that_ignores_the_request_is_killed(desk):
    desk.run(30)
    old = desk["api"]
    old.silent, old.polite = True, False
    desk.run(180)
    assert old.killed
    assert desk["api"] is not old


def test_a_hanging_trader_that_cannot_be_stopped_gets_no_second_one_beside_it(desk):
    desk.run(30)
    pings = desk.internet.pings
    desk["trader"].silent = desk["trader"].immortal = True
    desk["trader"].polite = False
    desk.run(600)
    assert desk["trader"].killed
    assert desk.lives("trader") == 1
    (alarm,) = desk.journal("critical")
    assert "handel" in alarm
    assert "nie daje sie zatrzymac" in alarm
    assert desk.internet.pings <= pings + 1


def test_the_owner_hears_when_a_trader_that_could_not_be_stopped_has_a_working_successor(desk):
    desk.run(30)
    stuck = desk["trader"]
    stuck.silent, stuck.polite, stuck.immortal = True, False, True
    desk.run(300)
    stuck.code = -9  # the system lets go of it at last
    desk.run(300)
    assert desk.lives("trader") == 2
    assert [m for m in desk.internet.messages if "znowu pracuje" in m] == []  # too early to be sure
    desk.run(400)
    alarm, all_clear = [m for m in desk.internet.messages if "handel" in m]
    assert "nie daje sie zatrzymac" in alarm
    assert "znowu pracuje" in all_clear


def test_a_predecessor_that_cannot_be_stopped_keeps_the_new_one_from_starting(desk, monkeypatch):
    old = FakeChild("trader", 7, NOW)
    old.polite, old.immortal = False, True
    monkeypatch.setattr(supervisor, "left_behind", lambda *words: [old] if words[0][-1] == "trader" else [])
    desk.run(120)
    assert old.killed
    assert desk.lives("trader") == 0  # two traders would double every order
    assert desk.lives("api") == 1
    assert "poprzedni proces nie daje sie zatrzymac" in desk.journal()[0]
    old.code = -9
    desk.run(400)
    assert desk.lives("trader") == 1


def test_a_busy_trader_is_left_alone_for_five_minutes(desk):
    desk.run(30)
    old = desk["trader"]
    old.silent = True
    board.beat(desk.db, "trader", desk.clock.now(), status="busy")
    desk.run(295)
    assert not old.asked
    desk.run(30)
    assert old.asked


def test_a_starting_process_gets_five_minutes_for_its_first_sign_of_life(desk):
    desk.step()
    slow = desk["trader"]
    slow.silent = True
    # the last sign of its predecessor, before the desk was restarted
    board.beat(desk.db, "trader", desk.clock.now() - timedelta(hours=1))
    desk.run(290)
    assert not slow.asked
    desk.run(40)
    assert slow.asked


def test_a_computer_that_slept_does_not_lose_its_processes(desk):
    for _ in range(2):  # what was in doubt after the first night is not held against anybody in the second
        desk.run(30)
        desk.beats = False
        desk.step(8 * 3600)  # the first look after waking up: every sign of life is old
        desk.beats = True
    desk.run(120)
    assert len(desk.born) == 4
    assert desk.journal() == []


@pytest.mark.parametrize("hours", [-3, 3])
def test_a_corrected_clock_does_not_cost_a_process(desk, hours):
    desk.run(30)
    desk.beats = False
    desk.step(hours * 3600)
    desk.beats = True
    desk.run(600)
    assert len(desk.born) == 4
    assert desk.journal() == []


@pytest.mark.parametrize("correction", [-3600, 600, 3600])
def test_a_busy_trader_keeps_its_five_minutes_when_the_clock_is_corrected(desk, correction):
    desk.run(30)
    old = desk["trader"]
    old.silent = True
    board.beat(desk.db, "trader", desk.clock.now(), status="busy")  # it waits for the answer to an order
    desk.step(correction)
    desk.run(270)
    assert not old.asked
    desk.run(60)
    assert old.asked


@pytest.mark.parametrize("correction", [-3600, 3600])
def test_a_trader_that_hangs_is_found_although_the_clock_is_corrected(desk, correction):
    desk.run(30)
    old = desk["trader"]
    old.silent = True
    desk.run(30)
    desk.step(correction)
    desk.run(60)
    assert old.asked


def test_a_sign_of_the_predecessor_from_the_future_is_no_sign_of_the_new_process(db, tmp_path):
    board.beat(db, "trader", NOW + timedelta(hours=1))  # then the clock was set back and the desk restarted
    desk = Desk(db, tmp_path, NOW)
    desk.step()
    slow = desk["trader"]
    slow.silent = True
    desk.run(290)
    assert not slow.asked
    desk.run(40)
    assert slow.asked
    desk.http.close()


def test_a_process_that_was_just_started_survives_a_clock_set_back(desk):
    desk.step()
    for child in desk.born:
        child.silent = True
    desk.step(-3 * 3600)
    desk.run(60)
    for child in desk.born:
        child.silent = False
    desk.run(600)  # its signs of life are older than its start, and still they are its own
    assert len(desk.born) == 4


# -- the database does not answer ------------------------------------------------------------------


@pytest.fixture
def locked(desk, tmp_path):
    """Another program holds the database, so that nobody can read or write."""
    desk.db.patience = 0.001
    other = sqlite3.connect(tmp_path / "desk.db", isolation_level=None)
    yield other
    other.close()


@pytest.mark.parametrize("lock", ["EXCLUSIVE", "IMMEDIATE"])  # the second one still lets everybody read
def test_without_a_database_nobody_is_killed_and_the_owner_hears_of_it_once(desk, locked, caplog, lock):
    desk.run(30)
    desk.beats = False
    pings = desk.internet.pings
    locked.execute(f"BEGIN {lock}")
    desk.run(900)
    assert len(desk.born) == 4
    assert desk.internet.pings == pings
    assert len(desk.internet.messages) == 1
    assert "baza" in desk.internet.messages[0]
    assert desk.internet.requests[-1].headers["Priority"] == "urgent"
    locked.execute("ROLLBACK")
    desk.beats = True
    desk.run(120)
    assert desk.internet.pings > pings
    assert len(desk.born) == 4
    assert desk.internet.messages[1:] == desk.journal() == ["baza danych znowu odpowiada"]
    assert "Traceback" not in caplog.text


def test_an_outage_that_no_phone_can_tell_of_is_in_the_log_and_later_in_the_journal(
    db, locked, tmp_path, caplog
):
    desk = Desk(db, tmp_path, NOW, Secrets())
    desk.run(30)
    desk.beats = False
    locked.execute("BEGIN EXCLUSIVE")
    desk.run(600)
    locked.execute("ROLLBACK")
    desk.beats = True
    desk.run(60)
    assert caplog.text.count("baza danych nie odpowiada") == 1
    assert desk.journal() == ["baza danych znowu odpowiada"]


def test_an_outage_is_told_as_soon_as_the_phone_can_be_reached(desk, locked):
    desk.run(30)
    desk.beats = False
    locked.execute("BEGIN EXCLUSIVE")
    desk.internet.answer = httpx.ConnectError("brak sieci")
    desk.run(120)
    desk.internet.answer = 200
    desk.run(10)
    assert len(desk.internet.messages) == 1


def test_a_query_that_always_fails_does_not_protect_a_hanging_trader(desk, monkeypatch):
    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("no such column")

    monkeypatch.setattr("desk.supervisor.performance.days", broken)
    desk.run(30)
    old = desk["trader"]
    old.silent = True
    desk.run(90)
    assert old.asked


def test_a_few_failed_looks_are_no_outage(desk, locked):
    desk.run(30)
    locked.execute("BEGIN IMMEDIATE")
    desk.beats = False
    desk.run(20)
    locked.execute("ROLLBACK")
    desk.beats = True
    desk.run(60)
    assert desk.internet.messages == []


def test_a_dead_process_is_replaced_even_while_the_database_is_out(desk, locked):
    desk.run(30)
    desk.beats = False
    locked.execute("BEGIN EXCLUSIVE")
    desk["trader"].code = 1
    desk.run(30)
    assert desk.lives("trader") == 2


def test_an_alarm_that_the_journal_could_not_take_comes_after_the_outage(desk, locked):
    desk.run(30)
    desk.beats = False
    locked.execute("BEGIN EXCLUSIVE")
    for _ in range(4):
        desk["trader"].code = 1
        desk.run(60)
    locked.execute("ROLLBACK")
    desk.beats = True
    assert desk.journal("critical") == []
    desk["trader"].code = 1
    desk.run(10)
    (alarm,) = desk.journal("critical")
    assert "handel" in alarm


# -- the outside watchdog --------------------------------------------------------------------------


def test_the_outside_service_hears_from_a_healthy_desk_every_minute(desk):
    desk.run(600)
    assert 9 <= desk.internet.pings <= 11
    assert desk.internet.messages == []


def quiet_desk(desk: Desk) -> None:
    """Healthy for a minute; what follows in a test must be the only reason for silence."""
    desk.run(70)
    assert desk.internet.pings >= 1
    desk.internet.pings = 0


def test_no_ping_while_the_kill_switch_is_on(desk, tmp_path):
    quiet_desk(desk)
    (tmp_path / "KILL").touch()  # the file alone is enough, and so is the entry in the database
    desk.run(300)
    assert desk.internet.pings == 0
    switches.kill(desk.db, tmp_path, actor="cli", now=desk.clock.now(), reason="x")
    (tmp_path / "KILL").unlink()
    desk.run(300)
    assert desk.internet.pings == 0
    switches.release(desk.db, tmp_path, actor="cli", now=desk.clock.now(), reason="x")
    desk.run(10)
    assert desk.internet.pings == 1


def test_no_ping_while_the_risk_manager_has_stopped_trading(desk):
    quiet_desk(desk)
    row = {
        "mode": "DRY_RUN",
        "account": "",
        "beyond": 0,
        "day": "2027-01-05",
        "high_water": 1.0,
        "paid_in": 1.0,
    }
    with desk.db.write() as con:
        insert(con, "risk_state", {**row, "halted": "obsuniecie", "updated": iso(NOW)})
    desk.run(300)
    assert desk.internet.pings == 0
    switches.set_mode(desk.db, Mode.DEMO, actor="cli", now=NOW, reason="x")  # the halt is of the other mode
    desk.run(10)
    assert desk.internet.pings == 1


@pytest.mark.parametrize("name", ["trader", "collector", "agents", "api"])
def test_no_ping_while_any_process_is_missing(desk, name):
    quiet_desk(desk)
    desk.fails_to_start[name] = FileNotFoundError(2, "brak")
    desk[name].code = 1
    desk.run(300)
    assert desk.internet.pings == 0


def test_no_ping_before_every_process_has_spoken(desk):
    board.beat(desk.db, "agents", NOW)  # a sign of the previous life proves nothing about this one
    desk.step()
    desk["agents"].silent = True
    desk.run(200)
    assert desk.internet.pings == 0


def test_no_ping_while_a_process_is_silent(desk):
    quiet_desk(desk)
    desk["trader"].silent = True
    desk["trader"].polite = False
    desk.run(60)
    pings = desk.internet.pings
    desk.run(20)
    assert desk.internet.pings == pings


@pytest.mark.parametrize("answer", [500, httpx.ConnectError("brak sieci")])
def test_a_failed_ping_is_retried_and_noted_once_without_its_address(desk, answer):
    quiet_desk(desk)
    desk.internet.answer = answer
    desk.run(600)
    notes = desk.journal()
    assert len(notes) == 1
    assert "tajny" not in notes[0]
    desk.internet.answer = 200
    desk.run(310)
    assert desk.internet.pings >= 1


def test_one_lost_ping_is_made_up_for_within_seconds(desk):
    desk.run(30)
    desk.internet.answer = 500
    while desk.journal() == []:
        desk.step()
    pings, desk.internet.answer = desk.internet.pings, 200
    desk.run(10)  # the next regular one is due in a minute, and by then the outside service may ring
    assert desk.internet.pings == pings + 1


def test_a_mistyped_ping_address_is_noticed_although_the_service_says_ok(desk):
    desk.internet.body = b"OK (not found)"  # what healthchecks.io answers to an unknown identifier
    desk.run(120)
    assert any("adres nieznany" in text for text in desk.journal())


def test_without_addresses_nothing_is_called(db, tmp_path):
    desk = Desk(db, tmp_path, NOW, Secrets())
    db.log("trader", "error", {"message": "alarm"}, now=NOW, severity="critical")
    desk.run(300)
    assert desk.internet.requests == []
    assert desk.journal() == ["alarm"]


# -- own life --------------------------------------------------------------------------------------


def test_the_supervisor_shows_its_own_sign_of_life(desk):
    desk.run(60)
    beat = board.beats(desk.db)["supervisor"]
    assert beat.alive(desk.clock.now())
    assert (beat.status, beat.detail) == ("ok", "")
    assert beat.pid > 0
    desk["agents"].code = 1
    desk.step()
    beat = board.beats(desk.db)["supervisor"]
    assert beat.status == "degraded"
    assert "agenci AI" in beat.detail


def test_a_surprise_in_one_part_stops_the_ping_and_nothing_else(desk, monkeypatch):
    desk.run(30)
    pings = desk.internet.pings

    def broken(*_: object) -> None:
        raise ZeroDivisionError("niespodzianka")

    monkeypatch.setattr("desk.supervisor.performance.days", broken)
    equity(desk.db, NOW, 1000)
    desk.clock.time = EVENING + timedelta(minutes=10)
    desk["trader"].code = 1
    desk.run(120)
    assert desk.lives("trader") == 2
    alarms = desk.journal("critical")
    assert len(alarms) == 1
    assert "ZeroDivisionError" in alarms[0]
    assert len(desk.internet.messages) == 1
    assert desk.internet.pings == pings


def test_a_supervisor_that_cannot_say_that_it_lives_does_not_claim_that_all_is_well(desk, monkeypatch):
    desk.run(30)
    pings = desk.internet.pings
    write = board.beat

    def broken(db: Database, name: str, *args: Any, **more: Any) -> None:
        if name == "supervisor":
            raise ZeroDivisionError("niespodzianka")
        write(db, name, *args, **more)

    monkeypatch.setattr(board, "beat", broken)
    desk.run(180)
    assert desk.internet.pings == pings
    assert len(desk.born) == 4
    assert len(desk.journal("critical")) == 1


def test_a_surprise_while_an_outage_is_told_does_not_end_the_desk(desk, locked, monkeypatch):
    def broken(*_: object, **__: object) -> None:
        raise ValueError("niespodzianka")

    monkeypatch.setattr("desk.supervisor.Alerts.say", broken)
    desk.run(30)
    locked.execute("BEGIN EXCLUSIVE")
    desk.beats = False
    desk.run(60)
    locked.execute("ROLLBACK")
    desk.beats = True
    desk.run(60)
    assert len(desk.born) == 4
    assert desk.journal() == ["baza danych znowu odpowiada"]


def test_a_surprise_that_comes_back_is_told_again(desk, monkeypatch):
    def broken(*_: object) -> None:
        raise ZeroDivisionError("niespodzianka")

    desk.run(30)
    for _ in range(2):
        with monkeypatch.context() as patch:
            patch.setattr(supervisor, "halted", broken)
            desk.run(120)
        desk.run(120)
    assert len(desk.journal("critical")) == 2


def test_a_surprise_is_logged_without_secrets(desk, monkeypatch, caplog):
    def broken(*_: object) -> None:
        raise ValueError(f"unknown url type: {ALERTS}")

    monkeypatch.setattr("desk.supervisor.Alerts.flush", broken)
    desk.step()
    assert "Traceback" in caplog.text
    assert "unknown url type" in caplog.text
    assert "tajny" not in caplog.text + str(desk.journal())


# -- once a day ------------------------------------------------------------------------------------


def copies(folder: Path) -> list[str]:
    return sorted(p.name for p in (folder / "backup").iterdir())


def test_after_the_session_the_owner_gets_one_summary(desk):
    equity(desk.db, NOW, 1000)
    intent(desk.db, NOW, net=3.2)
    desk.run(60)
    assert desk.internet.messages == []
    desk.clock.time = EVENING
    desk.run(60)
    assert desk.internet.messages == []  # late settlements still belong to the day
    desk.run(900)
    (message,) = desk.internet.messages
    assert message.startswith("SYMULACJA, wtorek 05.01.2027")
    assert "+3.20" in message
    (request,) = [r for r in desk.internet.requests if str(r.url) == ALERTS]
    assert "Priority" not in request.headers  # nobody has to get up for it


def gate(desk: Desk, *blocked_by: str) -> None:
    view = board.GateView(mode="DRY_RUN", open=not blocked_by, blocked_by=list(blocked_by))
    board.post(desk.db, view, desk.clock.now())


def test_a_short_break_at_the_midnight_of_the_broker_does_not_get_into_the_summary(desk):
    """Many of them service their servers when the trading day ends, and it would be told every evening."""
    equity(desk.db, NOW, 1000)
    desk.clock.time = EVENING + timedelta(minutes=5)
    for _ in range(10):
        gate(desk, "terminal nie ma polaczenia z serwerem brokera")
        desk.run(60)
    assert desk.internet.messages == []
    gate(desk)
    desk.run(30)
    (message,) = desk.internet.messages
    assert "WSTRZYMANE" not in message


def test_a_longer_trouble_is_told_in_the_summary(desk):
    equity(desk.db, NOW, 1000)
    desk.clock.time = EVENING + timedelta(minutes=5)
    for _ in range(20):
        gate(desk, "terminal nie ma polaczenia z serwerem brokera")
        desk.run(60)
    (message,) = desk.internet.messages
    assert "WSTRZYMANE: terminal nie ma polaczenia z serwerem brokera" in message


def test_a_day_that_the_trader_ended_early_is_summed_up_as_well(desk):
    equity(desk.db, NOW, 1000)
    lost = {"message": "strata dnia 2 procent, dzis nic juz nie otworze"}
    desk.db.log("trader", "risk", lost, now=NOW, ref=f"{PHONE}day:2027-01-05", severity="warning")
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    first, summary = desk.internet.messages
    assert first == lost["message"]
    assert summary.startswith("SYMULACJA, wtorek 05.01.2027")
    assert lost["message"] in summary  # among the problems of the day


def test_a_restart_brings_no_second_summary_and_a_long_pause_only_the_last_one(db, tmp_path):
    equity(db, NOW - timedelta(days=7), 1000)
    told = []
    for _ in range(3):  # the computer was off for days and is then restarted twice
        restarted = Desk(db, tmp_path, datetime(2027, 1, 10, 12, 0, tzinfo=UTC))  # Sunday
        restarted.run(30)
        told += restarted.internet.messages
    assert [m.splitlines()[0] for m in told] == ["SYMULACJA, piatek 08.01.2027"]
    assert len(db.events(ref="copy:2027-01-08")) == 1


@pytest.mark.parametrize(
    ("now", "session"),
    [
        (datetime(2026, 12, 24, 22, 4, tzinfo=UTC), "2026-12-24"),  # a short day, but a session
        (datetime(2026, 12, 28, 12, 0, tzinfo=UTC), "2026-12-24"),  # Christmas Day was a Friday
        (datetime(2027, 1, 4, 12, 0, tzinfo=UTC), "2026-12-31"),  # New Year's Day too
        (datetime(2027, 3, 29, 20, 59, tzinfo=UTC), "2027-03-25"),  # nothing on Good Friday
        (datetime(2027, 3, 29, 21, 0, tzinfo=UTC), "2027-03-29"),  # in summer a day ends an hour earlier
    ],
)
def test_the_last_session_skips_weekends_and_holidays(now, session):
    assert supervisor.last_session(now).isoformat() == session


def test_a_desk_without_results_sends_no_summary(desk):
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    assert desk.internet.messages == []


def test_every_session_leaves_a_checked_copy_of_the_database(desk, tmp_path):
    desk.db.log("trader", "order", {"message": "kupno"}, now=NOW)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    assert copies(tmp_path) == ["desk-2027-01-05.db"]
    with Database(tmp_path / "backup" / "desk-2027-01-05.db") as copy:
        copy.verify_journal()
        assert copy.events()[-1].payload["message"] == "kupno"
    assert desk.journal() == []
    assert "wpisow w dzienniku: 1" in desk.journal("info")[-1]


def test_a_copy_that_is_put_in_place_of_the_database_opens_nothing_by_itself(desk, tmp_path):
    """It knows nothing of what its owner has switched off since, nor of a day that has been lost."""
    switches.set_mode(desk.db, Mode.DEMO, actor="cli", now=NOW, reason="x", account="a")
    switches.set_experiments(desk.db, True, actor="cli", now=NOW)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    with Database(tmp_path / "backup" / "desk-2027-01-05.db") as copy:
        assert switches.mode(copy) is Mode.DRY_RUN
        why = switches.killed(copy, tmp_path)
        assert "kopii" in why
        assert "06.01.2027 00:00" in why
        copy.verify_journal()
    assert switches.mode(desk.db) is Mode.DEMO  # the desk that is working has nothing to do with it
    assert switches.killed(desk.db, tmp_path) == ""


def test_the_last_fourteen_copies_are_kept_and_other_files_are_not_touched(desk, tmp_path):
    folder = tmp_path / "backup"
    folder.mkdir()
    for day in range(1, 31):
        (folder / f"desk-2026-12-{day:02d}.db").touch()
    (folder / "desk-2026-01-01-120000.db").touch()  # made by hand
    (folder / "notatki.txt").touch()
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    kept = copies(tmp_path)
    assert kept[:1] == ["desk-2026-01-01-120000.db"]
    assert kept[-1] == "notatki.txt"
    assert kept[1:-1] == [f"desk-2026-12-{day:02d}.db" for day in range(18, 31)] + ["desk-2027-01-05.db"]


def tampered(db: Database) -> None:
    db.log("trader", "order", {"message": "sprzedaz"}, now=NOW)
    with db.write() as con:
        con.execute("DROP TRIGGER events_no_update")
        con.execute("UPDATE events SET payload = '{}' WHERE id = 1")


def test_a_journal_that_was_edited_wakes_the_owner_and_spares_the_good_copies(desk, tmp_path):
    folder = tmp_path / "backup"
    folder.mkdir()
    good = [f"desk-2026-12-{day:02d}.db" for day in range(17, 31)]
    for name in good:
        (folder / name).touch()
    tampered(desk.db)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    (alarm,) = desk.journal("critical")
    assert "dziennik zmieniony poza programem" in alarm
    assert len(desk.internet.messages) == 1
    assert copies(tmp_path) == [*good, "desk-2027-01-05-uszkodzona.db"]


def test_damage_that_the_journal_does_not_show_wakes_the_owner_too(desk, tmp_path):
    with contextlib.closing(sqlite3.connect(tmp_path / "desk.db", autocommit=True)) as other:
        other.execute("PRAGMA journal_mode = TRUNCATE")  # Windows deletes no journal that the desk has open
        other.execute("PRAGMA writable_schema = ON")
        other.execute("DELETE FROM sqlite_schema WHERE name = 'events_ref'")  # its pages belong to nobody
    # the evidence cannot be kept, as on Windows while the file is still open
    (tmp_path / "backup" / "desk-2027-01-05-uszkodzona.db").mkdir(parents=True)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    (alarm,) = desk.journal("critical")
    assert "baza danych jest uszkodzona" in alarm


def test_the_rubbish_of_an_interrupted_copy_is_no_damage_and_goes_away(desk, tmp_path):
    (tmp_path / "backup").mkdir()
    for name in ("desk-2027-01-05.part", "desk-2026-12-30.part", "desk-2026-12-30.part-journal"):
        (tmp_path / "backup" / name).write_bytes(bytes(8192))  # after a power cut
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    assert desk.journal() == []
    assert copies(tmp_path) == ["desk-2027-01-05.db"]


def test_a_copy_that_fails_once_is_made_a_moment_later(desk, tmp_path, monkeypatch):
    replace, troubles = Path.replace, [PermissionError(13, "plik jest uzywany")]

    def scanned(self: Path, target: Path) -> Path:
        """As on Windows while a virus scanner reads the new file."""
        if self.suffix == ".part" and troubles:
            raise troubles.pop()
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", scanned)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    assert desk.journal() == []
    assert copies(tmp_path) == ["desk-2027-01-05.db"]


def test_a_copy_that_always_fails_is_given_up_until_the_next_session(desk, monkeypatch):
    tries: list[datetime] = []
    states: set[str] = set()

    def full(*_: object) -> int:
        tries.append(desk.clock.now())
        states.add(board.beats(desk.db)["supervisor"].status)
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(supervisor, "checked_copy", full)
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(1200)
    (warning,) = desk.journal()
    assert "disk is full" in warning
    evening = len(tries)
    assert evening == 3  # not more, for every attempt may fill the disk again
    assert tries[1] - tries[0] < tries[2] - tries[1]
    assert states == {"busy"}  # copying takes a while, and nobody shall call the supervisor silent
    desk.clock.time += timedelta(days=1)
    desk.run(60)
    assert len(desk.journal()) == 2
    assert len(tries) == 2 * evening


def test_half_a_copy_is_neither_kept_nor_called_damage(db, tmp_path, monkeypatch):
    def full(self: Database, target: Path) -> None:
        target.write_bytes(b"polowa")
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(Database, "backup", full)
    folder = tmp_path / "backup"
    folder.mkdir()
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        supervisor.checked_copy(db, folder / "desk-reczna.db", NOW)
    assert copies(tmp_path) == []


def test_a_copy_that_sqlite_cannot_write_is_no_damage(desk, tmp_path):
    (tmp_path / "backup" / "desk-2027-01-05.part-journal").mkdir(parents=True)  # in the way of its own file
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    (warning,) = desk.journal()
    assert "nie udalo sie zrobic kopii bazy" in warning
    assert desk.journal("critical") == []
    assert copies(tmp_path) == ["desk-2027-01-05.part-journal"]


def test_a_copy_that_cannot_be_made_is_reported_and_the_desk_works_on(desk, tmp_path):
    (tmp_path / "backup").write_text("plik w miejscu katalogu", encoding="utf-8")
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(120)
    assert any("kopi" in text for text in desk.journal())
    assert desk.internet.pings >= 1
    assert len(desk.born) == 4


def test_a_disk_that_is_almost_full_wakes_the_owner(desk, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=int(1.5 * 1024**3)))
    desk.clock.time = EVENING + timedelta(hours=1)
    desk.run(60)
    assert desk.journal("critical") == ["dysk jest prawie pelny, wolne 1.5 GB"]


# -- stopping --------------------------------------------------------------------------------------


def test_stopping_asks_all_at_once_and_kills_who_does_not_listen(desk):
    desk.run(30)
    desk["agents"].polite = False
    started = desk.clock.now()
    desk.supervisor.stop()
    assert all(c.asked for c in desk.born)
    assert [c.name for c in desk.born if c.killed] == ["agents"]
    assert desk.clock.now() - started < timedelta(seconds=30)


def test_stopping_with_an_open_position_on_the_demo_account_reaches_the_phone(desk):
    desk.run(30)
    intent(desk.db, mode="DEMO", state="CLOSING")  # left from before the simulation was chosen
    desk.supervisor.stop()
    (message,) = desk.internet.messages
    assert "otwarte pozycje: XAUUSD" in message
    assert "stop loss" in message


def test_the_words_about_an_open_position_reach_the_phone_also_after_a_flood(desk):
    """The owner has heard the alarms and stops the desk some minutes later."""
    desk.run(30)
    for number in range(20):
        alarm(desk, f"{number}")
        desk.step()
    intent(desk.db, mode="DEMO", state="CLOSING")
    desk.supervisor.stop()
    assert "otwarte pozycje: XAUUSD" in desk.internet.messages[-1]
    assert desk.internet.requests[-1].headers["priority"] == "urgent"


def alarm(desk: Desk, text: str) -> None:
    desk.db.log("trader", "error", {"message": text}, now=desk.clock.now(), severity="critical")


def stubborn(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing can end the trader."""
    child = desk["trader"]
    child.polite, child.immortal = False, True
    monkeypatch.setattr(supervisor, "left_behind", lambda *_: [child])


def out_of_reach(monkeypatch: pytest.MonkeyPatch, times: int = 1000) -> None:
    """The database takes nothing, so many times."""
    write, left = Database.write, [times]

    def broken(self: Database) -> Any:
        if not left[0]:
            return write(self)
        left[0] -= 1
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Database, "write", broken)


@pytest.mark.parametrize("journal", ["the journal", "no journal"])
def test_the_farewell_is_said_again_when_the_service_refuses_it(desk, monkeypatch, journal):
    """Nobody else would say it before the next start."""
    desk.run(30)
    intent(desk.db, mode="DEMO")
    if journal == "no journal":
        out_of_reach(monkeypatch)
    desk.internet.refusals = 2
    begun = desk.clock.now()
    desk.supervisor.stop()
    [message] = desk.internet.messages
    assert "otwarte pozycje: XAUUSD" in message
    # it gets a moment each time, but whoever stops the desk may end it by force
    assert timedelta(seconds=4) <= desk.clock.now() - begun < timedelta(seconds=10)


@pytest.mark.parametrize("address", ["a dead address", "no address"])
def test_the_farewell_does_not_try_for_ever(db, tmp_path, address):
    desk = Desk(db, tmp_path, NOW, REACHABLE if address == "a dead address" else Secrets())
    desk.run(30)
    desk.internet.answer = 503
    before, begun = len(desk.internet.requests), desk.clock.now()
    desk.supervisor.stop()
    assert len(desk.internet.requests) - before == (3 if address == "a dead address" else 0)
    assert desk.clock.now() - begun < timedelta(seconds=10 if address == "a dead address" else 1)


@pytest.mark.parametrize("flood", [False, True], ids=["quiet", "after a flood"])
def test_the_farewell_hides_no_alarm_behind_another(desk, monkeypatch, flood):
    """The trader has said what it could not close, and it still runs."""
    desk.run(30)
    for number in range(20 if flood else 0):
        alarm(desk, f"{number}")
        desk.step()
    before = len(desk.internet.messages)
    alarm(desk, "NIE UDALO SIE zamknac pozycji: EURUSD")
    stubborn(desk, monkeypatch)
    desk.supervisor.stop()
    [said] = desk.internet.messages[before:]
    for text in ("NIE UDALO SIE zamknac pozycji: EURUSD", "nadal dzialaja: 1", "desk zatrzymany"):
        assert text in said


def test_a_journal_that_takes_nothing_more_still_gives_the_farewell_every_alarm(desk, monkeypatch):
    desk.run(30)
    for market in ("EURUSD", "XAUUSD"):
        alarm(desk, f"NIE UDALO SIE zamknac pozycji: {market}")
    out_of_reach(monkeypatch)
    desk.supervisor.stop()
    for text in ("pozycji: EURUSD", "pozycji: XAUUSD", "desk zatrzymany"):
        assert any(text in message for message in desk.internet.messages)


@pytest.mark.parametrize("times", [1, 1000], ids=["for a moment", "to the end"])
def test_without_the_journal_the_phone_hears_everything_at_once(desk, monkeypatch, times):
    desk.run(30)
    intent(desk.db, mode="DEMO")
    stubborn(desk, monkeypatch)
    out_of_reach(monkeypatch, times)
    desk.supervisor.stop()
    last = desk.internet.messages[-1]
    assert 0 <= last.index("nadal dzialaja: 1") < last.index("otwarte pozycje: XAUUSD")
    assert desk.internet.requests[-1].headers["priority"] == "urgent"


def test_the_farewell_names_every_market_once(desk):
    desk.run(30)
    for symbol in ("XAUUSD", "XAUUSD", "EURUSD"):
        intent(desk.db, mode="DEMO", symbol=symbol)
    desk.supervisor.stop()
    [message] = desk.internet.messages
    assert "otwarte pozycje: XAUUSD, EURUSD;" in message


@pytest.mark.parametrize("readable", [True, False, None], ids=["readable", "not readable", "later readable"])
@pytest.mark.parametrize("writable", [True, False], ids=["writable", "not writable"])
def test_the_farewell_is_not_silent_beside_a_database_that_is_out_of_reach(
    desk, monkeypatch, readable, writable
):
    def broken(*_: object, **__: object) -> None:
        if readable is None:
            monkeypatch.setattr(Database, "query", query)
        raise sqlite3.OperationalError("database is locked")

    desk.run(30)
    intent(desk.db, mode="DEMO")
    query = Database.query
    if not readable:
        monkeypatch.setattr(Database, "query", broken)
    if not writable:
        monkeypatch.setattr(Database, "write", broken)
    desk.supervisor.stop()
    [message] = desk.internet.messages
    if readable:
        assert "otwarte pozycje: XAUUSD" in message
    else:
        assert message.endswith("nie wiadomo, czy cos jest otwarte na rachunku demo")
    assert desk.internet.requests[-1].headers["priority"] == "urgent"


def test_the_farewell_ends_every_survivor_after_one_look_at_the_processes(desk, monkeypatch):
    """One look takes about a second on Windows, and whoever stops the desk may end it by force."""

    class Running:
        def __init__(self, command: list[str]) -> None:
            self.pid, self.info, self.alive = 7, {"cmdline": command}, True

        def is_running(self) -> bool:
            return self.alive

        def status(self) -> str:
            return psutil.STATUS_RUNNING

        def terminate(self) -> None:
            self.alive = False

    desk.run(30)
    survivors = [Running(command) for command in desk.commands.values()]
    stranger = Running([*desk.commands["trader"], "obcy"])
    looks = []
    monkeypatch.setattr(psutil, "process_iter", lambda *_: looks.append("look") or [stranger, *survivors])
    desk.supervisor.stop()
    assert looks == ["look"]
    assert not any(p.alive for p in survivors)
    assert stranger.alive


class Waiting:
    """Time passes for whoever waits for the database, and only then."""

    seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds


@pytest.mark.parametrize("lock", ["IMMEDIATE", "EXCLUSIVE"])
def test_the_farewell_does_not_wait_again_and_again_for_the_same_database(desk, monkeypatch, lock):
    """Whoever stops the desk may end it by force, and then nobody hears anything."""
    desk.run(30)
    intent(desk.db, mode="DEMO")
    alarm(desk, "NIE UDALO SIE zamknac pozycji: XAUUSD")
    monkeypatch.setattr("desk.store.db.time", waited := Waiting())
    with contextlib.closing(sqlite3.connect(desk.db.path, isolation_level=None)) as other:
        other.execute(f"BEGIN {lock}")  # with the first one it can still be read
        desk.supervisor.stop()
    assert waited.seconds < 8
    assert ("nie odpowiada" if lock == "EXCLUSIVE" else "otwarte pozycje") in desk.internet.messages[-1]
    assert len(desk.internet.messages) == (1 if lock == "EXCLUSIVE" else 2)


def test_nor_does_it_when_the_database_is_lost_after_the_last_words(desk, monkeypatch):
    desk.run(30)
    desk.internet.refusals = 2
    monkeypatch.setattr("desk.store.db.time", waited := Waiting())
    with contextlib.closing(sqlite3.connect(desk.db.path, isolation_level=None)) as other:
        written = desk.db.log

        def lost(*args: object, **more: object) -> int:
            number = written(*args, **more)
            other.execute("BEGIN EXCLUSIVE")
            return number

        monkeypatch.setattr(desk.db, "log", lost)
        desk.supervisor.stop()
    assert waited.seconds < 8
    assert len(desk.internet.messages) == 1


@pytest.mark.parametrize("first", ["CLOSED", "OPEN"])
def test_only_the_last_note_about_closed_positions_counts(desk, first):
    """The first one was settled since then, or it was a mistake and somebody has corrected it."""
    trades = [intent(desk.db, mode="DEMO", state="CLOSING"), intent(desk.db, mode="DEMO", symbol="EURUSD")]
    for trade in trades:
        note = {"message": "trader zatrzymany", "trades": [trade]}
        desk.db.log("trader", "system", note, now=desk.clock.now(), ref=board.CLOSED)
    with desk.db.write() as con:
        con.execute("UPDATE intents SET state = ? WHERE id = ?", (first, trades[0]))
    desk.supervisor.stop()
    [message] = desk.internet.messages
    if first == "CLOSED":
        assert "pozycje sa zamkniete" in message
    else:
        assert "otwarte pozycje: XAUUSD;" in message


def test_an_open_position_is_mentioned_even_if_the_clock_was_set_back(desk):
    intent(desk.db, mode="DEMO", opened=NOW + timedelta(hours=1))
    desk.supervisor.stop()
    (message,) = desk.internet.messages
    assert "otwarte pozycje: XAUUSD" in message


def test_an_open_position_is_mentioned_even_if_the_system_does_not_list_its_processes(desk, monkeypatch):
    def broken(*_: object) -> None:
        raise OSError("odmowa dostepu")

    desk.run(30)
    intent(desk.db, mode="DEMO")
    monkeypatch.setattr(supervisor, "left_behind", broken)
    desk.supervisor.stop()
    assert all(c.asked for c in desk.born)
    assert any("otwarte pozycje: XAUUSD" in text for text in desk.internet.messages)
    assert any("odmowa dostepu" in text for text in desk.internet.messages)


def test_a_position_that_the_trader_closes_while_leaving_wakes_nobody(desk, monkeypatch):
    switches.set_mode(desk.db, Mode.DEMO, actor="cli", now=NOW, reason="x")
    desk.run(30)
    trader, trade = desk["trader"], intent(desk.db, mode="DEMO")

    def leave() -> None:
        with desk.db.write() as con:
            con.execute("UPDATE intents SET state = 'CLOSED' WHERE id = ?", (trade,))
        trader.code = 0

    monkeypatch.setattr(trader, "ask", leave)
    desk.supervisor.stop()
    assert desk.internet.messages == ["desk zatrzymany"]
    assert "priority" not in desk.internet.requests[-1].headers


@pytest.mark.parametrize("open_trades", [1, 2])
def test_a_position_that_is_closed_but_not_yet_booked_is_not_called_open(desk, monkeypatch, open_trades):
    """The trader could close it and not read its result, because it did not know the time of the server."""
    switches.set_mode(desk.db, Mode.DEMO, actor="cli", now=NOW, reason="x")
    desk.run(30)
    markets = ["XAUUSD", "EURUSD"][:open_trades]
    trader, trades = desk["trader"], [intent(desk.db, mode="DEMO", symbol=symbol) for symbol in markets]

    def leave() -> None:
        payload = {"message": "trader zatrzymany, nic nie jest otwarte", "trades": trades[:1]}
        desk.db.log("trader", "system", payload, now=desk.clock.now(), ref=board.CLOSED)
        trader.code = 0

    monkeypatch.setattr(trader, "ask", leave)
    desk.supervisor.stop()
    [message] = desk.internet.messages
    if open_trades == 1:
        assert "przy nastepnym starcie" in message
        assert "priority" not in desk.internet.requests[-1].headers
    else:
        assert "otwarte pozycje: EURUSD;" in message


@pytest.mark.parametrize("state", ["SENT", "UNKNOWN"])
@pytest.mark.parametrize("closed", [True, False], ids=["gold is closed", "gold is open"])
def test_an_order_without_an_answer_is_not_called_a_position(desk, monkeypatch, state, closed):
    """The owner would look for it in the terminal in vain, or not once more when it comes."""
    switches.set_mode(desk.db, Mode.DEMO, actor="cli", now=NOW, reason="x")
    desk.run(30)
    trader, gold = desk["trader"], intent(desk.db, mode="DEMO")
    intent(desk.db, mode="DEMO", state=state, symbol="EURUSD")

    def leave() -> None:
        if closed:
            payload = {"message": "nic nie jest otwarte, ale zlecenie bez odpowiedzi", "trades": [gold]}
            desk.db.log("trader", "system", payload, now=desk.clock.now(), ref=board.CLOSED)
        trader.code = 0

    monkeypatch.setattr(trader, "ask", leave)
    desk.supervisor.stop()
    [message] = desk.internet.messages
    assert message.endswith("zlecenie bez odpowiedzi moglo otworzyc pozycje albo jeszcze to zrobi: EURUSD")
    assert ("otwarte pozycje: XAUUSD;" in message) is not closed
    assert ("otwarte pozycje" in message) is not closed
    assert desk.internet.requests[-1].headers["priority"] == "urgent"


def test_a_process_that_nothing_can_stop_is_counted_once(real, desk, worker, tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "PATIENCE", 0.4)
    command, started = worker("stubborn"), []

    def spawn(*given: Any) -> Any:
        started.append(supervisor.spawn(*given))
        return started[-1]

    found = Supervisor(real, {"trader": command}, desk.http, spawn=spawn)
    found.step()
    until(lambda: pids(tmp_path))
    (child,) = started
    there = {child.pid, *(p.pid for p in left_behind(command))}  # on Windows also the launcher of Python
    with monkeypatch.context() as patch:  # as if the system refused
        patch.setattr(supervisor._Started, "kill", lambda _: None)
        patch.setattr(supervisor._Found, "ask", lambda _: None)
        patch.setattr(supervisor._Found, "kill", lambda _: None)
        found.stop()
    (alarm,) = desk.journal("critical")
    assert alarm.endswith(f"dzialaja: {len(there)}")
    child.kill()
    until(lambda: child.poll() is not None)


def test_stopping_a_simulation_wakes_nobody(desk):
    desk.run(30)
    intent(desk.db)
    desk.supervisor.stop()
    assert desk.internet.messages == ["desk zatrzymany"]
    assert "priority" not in desk.internet.requests[-1].headers


# -- real processes --------------------------------------------------------------------------------

WORKER = """
import os, signal, sys, time
from pathlib import Path

folder, manner = Path(sys.argv[1]), sys.argv[2]

def bye(*_):
    (folder / f"bye-{os.getpid()}").touch()
    sys.exit(0)

request = getattr(signal, "SIGBREAK", signal.SIGTERM)
signal.signal(request, bye if manner == "polite" else signal.SIG_IGN)
print("gotowy", flush=True)
(folder / f"pid-{os.getpid()}").touch()
for _ in range(2000):  # not for ever, in case that a test fails and forgets it
    time.sleep(0.05)
"""


@pytest.fixture
def real(desk: Desk) -> Iterator[Context]:
    """A context in which waiting takes real time; whatever a test starts is ended with it."""
    yield replace(desk.ctx, clock=RunningClock(NOW))
    for process in psutil.Process().children(recursive=True):
        with contextlib.suppress(psutil.NoSuchProcess):  # one of them may take others with it
            process.kill()
            process.wait(10)


@pytest.fixture
def worker(tmp_path: Path) -> Callable[[str], list[str]]:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    return lambda manner: [sys.executable, str(script), str(tmp_path), manner]


def pids(folder: Path, word: str = "pid") -> set[int]:
    return {int(p.name.split("-")[1]) for p in folder.glob(f"{word}-*")}


def test_a_real_process_is_asked_first_and_says_goodbye(real, desk, worker, tmp_path):
    found = Supervisor(real, {"trader": worker("polite")}, desk.http)
    found.step()
    until(lambda: pids(tmp_path))
    if sys.platform != "win32":
        # Ctrl+C in a window goes to a whole group, and only the supervisor may get it
        assert {os.getpgid(p) for p in pids(tmp_path)} == pids(tmp_path)
    found.stop()
    assert pids(tmp_path, "bye") == pids(tmp_path)
    assert left_behind(worker("polite")) == []
    log = (tmp_path / "logs" / "trader.log").read_text(encoding="utf-8")
    assert "gotowy" in log


WINDOWLESS = """
import sys, time
from pathlib import Path
from desk import supervisor
from desk.clock import SystemClock

folder, command = Path(sys.argv[1]), sys.argv[2:]
child = supervisor.spawn(command, folder / "trader.log", folder)
while not list(folder.glob("pid-*")):
    time.sleep(0.05)
sys.exit(len(supervisor.end([child], SystemClock())))
"""


def test_a_supervisor_without_a_window_asks_first_too(real, worker, tmp_path):
    python = Path(sys.executable)
    if sys.platform == "win32":
        # the scheduled task starts this one, and it can ask only on a foreign console
        python = python.with_name("pythonw.exe")
    script = tmp_path / "windowless.py"
    script.write_text(WINDOWLESS, encoding="utf-8")
    done = subprocess.run([python, script, tmp_path, *worker("polite")], timeout=60)
    assert done.returncode == 0
    assert pids(tmp_path, "bye") == pids(tmp_path) != set()


def test_a_real_process_that_ignores_the_request_does_not_survive(real, desk, worker, tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "PATIENCE", 1.0)
    found = Supervisor(real, {"trader": worker("stubborn")}, desk.http)
    found.step()
    until(lambda: pids(tmp_path))
    found.stop()
    assert pids(tmp_path, "bye") == set()
    # on Windows the launcher of Python takes the real one with it, a moment later
    until(lambda: not any(psutil.pid_exists(p) for p in pids(tmp_path)))


@pytest.mark.parametrize("manner", ["polite", "stubborn"])
def test_the_survivor_of_a_crashed_supervisor_goes_before_the_new_one_starts(
    real, desk, worker, tmp_path, monkeypatch, manner
):
    monkeypatch.setattr(supervisor, "PATIENCE", 1.0)
    command = worker(manner)
    old = supervisor.spawn(command, tmp_path / "old.log", tmp_path)  # nobody looks after this one any more
    until(lambda: pids(tmp_path))
    found = Supervisor(real, {"trader": command}, desk.http)
    found.step()
    assert old.poll() is not None
    if sys.platform != "win32":  # there it cannot be asked, because it has no console in common with us
        assert (old.pid in pids(tmp_path, "bye")) == (manner == "polite")
    until(lambda: len(pids(tmp_path)) == 2)
    assert left_behind(command)
    assert "przetrwal" in desk.journal()[0]
    found.stop()


def test_a_process_of_another_desk_is_not_touched(real, desk, worker, tmp_path):
    other = supervisor.spawn([*worker("polite"), "obcy"], tmp_path / "other.log", tmp_path)
    until(lambda: pids(tmp_path))
    found = Supervisor(real, {"trader": worker("polite")}, desk.http)
    found.step()
    found.stop()
    assert other.poll() is None
    other.kill()
    until(lambda: other.poll() is not None)


def test_a_bare_program_name_says_nothing_about_whose_a_process_is(monkeypatch):
    class Shown:
        def __init__(self, words: list[str] | None) -> None:
            self.pid, self.info = 7, {"cmdline": words}

    # parts of the system itself look like this, and they would be stopped
    monkeypatch.setattr(psutil, "process_iter", lambda _: [Shown(None), Shown([]), Shown(["python"])])
    assert left_behind(["python"]) == []


@pytest.mark.parametrize(("trouble", "code"), [(psutil.NoSuchProcess(7), 0), (psutil.AccessDenied(7), None)])
def test_only_a_survivor_that_is_certainly_gone_counts_as_gone(monkeypatch, trouble, code):
    class Survivor:
        pid, info = 7, {"cmdline": ["python", "-m", "desk"]}

        def is_running(self) -> bool:
            return True

        def status(self) -> str:
            raise trouble

    monkeypatch.setattr(psutil, "process_iter", lambda _: [Survivor()])
    (found,) = left_behind(["python", "-m", "desk"])
    assert found.poll() == code


def test_the_last_words_of_a_real_process_are_quoted(real, desk, tmp_path):
    command = [sys.executable, "-c", "raise SystemExit('brak pliku z ustawieniami')", str(tmp_path)]
    found = Supervisor(real, {"trader": command}, desk.http)
    found.step()
    until(lambda: found.step() or desk.journal())
    assert "kod 1" in desk.journal()[0]
    assert "brak pliku z ustawieniami" in desk.journal()[0]
    found.stop()


def test_the_log_has_every_word_at_once_and_in_any_alphabet(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")  # like a window that cannot show Polish letters
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    log = tmp_path / "trader.log"
    command = [sys.executable, "-c", "import time; print('zażółć'); time.sleep(60)"]
    child = supervisor.spawn(command, log, tmp_path)
    try:
        until(lambda: "zażółć" in log.read_text(encoding="utf-8"))
    finally:
        child.kill()
        until(lambda: child.poll() is not None)


def test_a_process_starts_even_when_its_log_cannot_be_written(real, desk, worker, tmp_path):
    (tmp_path / "logs").write_text("plik w miejscu katalogu", encoding="utf-8")
    found = Supervisor(real, {"trader": worker("polite")}, desk.http)
    found.step()
    until(lambda: pids(tmp_path))
    found.stop()


# -- only one supervisor ---------------------------------------------------------------------------


class Interrupted(RunningClock):
    """The owner presses Ctrl+C while the supervisor waits for its next look."""

    def sleep(self, seconds: float) -> None:
        if seconds == supervisor.STEP:
            raise KeyboardInterrupt
        super().sleep(seconds)


@pytest.fixture
def alone(real: Context) -> Context:
    """For `run`, which makes a client of its own: nobody to call, and one look is enough."""
    return replace(real, clock=Interrupted(NOW), secrets=Secrets())


def test_a_second_supervisor_is_refused(alone, tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "commands", lambda *_: {})
    with (
        exclusive(tmp_path / "supervisor.lock", alone.clock),
        pytest.raises(AlreadyRunning, match="nadzorca"),
    ):
        supervisor.run(alone)
    with exclusive(tmp_path / "supervisor.lock", alone.clock):
        pass


def test_a_lock_of_a_dying_process_is_waited_for(tmp_path):
    clock = FakeClock(NOW)
    first = exclusive(tmp_path / "trader.lock", clock)
    first.__enter__()
    clock.on_sleep = lambda: (
        first.__exit__(None, None, None) if clock.now() > NOW + timedelta(seconds=3) else None
    )
    with exclusive(tmp_path / "trader.lock", clock, patience=10):
        assert timedelta(seconds=3) < clock.now() - NOW < timedelta(seconds=5)
        with pytest.raises(AlreadyRunning), exclusive(tmp_path / "trader.lock", clock):
            pass


def test_whoever_waits_in_vain_for_the_lock_does_not_go_on_without_it(tmp_path):
    clock = FakeClock(NOW)
    with exclusive(tmp_path / "trader.lock", clock):
        with pytest.raises(AlreadyRunning), exclusive(tmp_path / "trader.lock", clock, patience=10):
            pass
        assert clock.now() - NOW > timedelta(seconds=9)


HOLDER = """
import sys, time
from pathlib import Path
from desk.clock import SystemClock
from desk.supervisor import exclusive

with exclusive(Path(sys.argv[1]), SystemClock()):
    print("mam", flush=True)
    time.sleep(60)
"""


def test_the_lock_is_free_after_its_holder_was_killed(tmp_path):
    path = tmp_path / "supervisor.lock"
    command = [sys.executable, "-c", HOLDER, str(path)]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as holder:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == b"mam"
        with pytest.raises(AlreadyRunning), exclusive(path, RunningClock(NOW)):
            pass
        holder.kill()
    with exclusive(path, RunningClock(NOW), patience=10):
        pass


def test_an_interrupted_supervisor_takes_its_processes_with_it(alone, worker, tmp_path, monkeypatch):
    monkeypatch.setattr(
        supervisor, "commands", lambda *_: {"trader": worker("polite"), "api": worker("stubborn")}
    )
    monkeypatch.setattr(supervisor, "PATIENCE", 1.0)
    with pytest.raises(KeyboardInterrupt):
        supervisor.run(alone)
    assert left_behind(worker("polite"), worker("stubborn")) == []
    events = alone.db.events(kind="system")
    assert [e.payload["message"] for e in (events[-1], events[0])] == ["desk uruchomiony", "desk zatrzymany"]
    # quietly to the phone: it tells of every restart, and right after the installation that messages arrive
    assert (events[-1].severity, events[-1].ref) == ("info", f"{PHONE}start")
    logs = tmp_path / "logs"
    assert {p.name for p in logs.iterdir()} == {"trader.log", "api.log", "supervisor.log"}  # both had begun
    log = (logs / "supervisor.log").read_text(encoding="utf-8").splitlines()
    assert log[0].endswith("INFO desk uruchomiony")
    assert log[-1].endswith("INFO desk zatrzymany")
    with exclusive(tmp_path / "supervisor.lock", alone.clock):
        pass


def test_the_desk_starts_even_when_the_supervisor_cannot_write_its_log(alone, worker, tmp_path, monkeypatch):
    (tmp_path / "logs").write_text("plik w miejscu katalogu", encoding="utf-8")
    monkeypatch.setattr(supervisor, "commands", lambda *_: {"trader": worker("polite")})
    with pytest.raises(KeyboardInterrupt):
        supervisor.run(alone)
    assert alone.db.events(kind="system")[0].payload["message"] == "desk zatrzymany"


# -- the kill switch -------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["panel", "file"])
def test_the_owner_hears_of_the_kill_switch_at_once(desk, how):
    desk.run(30)
    if how == "panel":
        switches.kill(desk.db, desk.ctx.state_dir, actor="panel", now=desk.clock.now(), reason="proba")
    else:
        (desk.ctx.state_dir / switches.KILL_FILE).touch()
    desk.step()
    [message] = desk.internet.messages
    assert message.startswith("wylacznik awaryjny")
    assert "proba" in message or how == "file"
    desk.run(600)
    assert desk.internet.messages == [message]
    switches.release(desk.db, desk.ctx.state_dir, actor="cli", now=desk.clock.now(), reason="po probie")
    desk.run(30)
    assert desk.internet.messages[1:] == ["wylacznik awaryjny zwolniony"]


def test_after_a_restart_the_owner_is_reminded_that_nothing_is_traded(db, tmp_path):
    switches.kill(db, tmp_path, actor="cli", now=NOW, reason="urlop")
    desk = Desk(db, tmp_path, NOW)
    desk.run(30)
    [message] = desk.internet.messages
    assert "urlop" in message
    desk.http.close()


def test_the_owner_hears_that_the_desk_was_stopped(desk):
    desk.run(30)
    desk.supervisor.stop()
    assert desk.internet.messages == ["desk zatrzymany"]


# -- the terminal ----------------------------------------------------------------------------------


@pytest.fixture
def terminal(tmp_path: Path) -> Iterator[Callable[[str], subprocess.Popen[bytes]]]:
    """Starts a copy of a small system program that waits for its input, as if it were MetaTrader."""
    windows = sys.platform == "win32"
    source = Path(os.environ["COMSPEC"] if windows else str(shutil.which("cat")))
    started: list[subprocess.Popen[bytes]] = []

    def start(folder: str) -> subprocess.Popen[bytes]:
        program = tmp_path / folder / "terminal64.exe"
        program.parent.mkdir(exist_ok=True)
        if not program.exists():
            shutil.copy(source, program)
        command: Sequence[str] = [str(program), "/k"] if windows else [str(program)]
        started.append(subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.communicate()


def hangs(desk: Desk) -> None:
    """The trader stops answering and is replaced; afterwards the new one works."""
    lives, desk["trader"].silent = desk.lives("trader"), True
    while desk.lives("trader") == lives:
        desk.step()
    desk.run(30)


def test_the_terminal_is_closed_when_the_trader_hangs_again_within_an_hour(db, tmp_path, terminal):
    ours, other = terminal("MT5"), terminal("Inny terminal")
    program = str(tmp_path / "MT5" / "terminal64.exe")
    desk = Desk(db, tmp_path, NOW, broker={"terminal": program})
    desk.clock.on_sleep = lambda: time.sleep(0.01)  # a real program needs real time to go
    desk.run(30)
    hangs(desk)
    assert ours.poll() is None
    assert desk.journal("critical") == []
    hangs(desk)
    assert ours.wait(5) is not None
    assert other.poll() is None
    (alarm,) = desk.journal("critical")
    assert "zamknieto program MetaTrader" in alarm
    desk.http.close()


def test_a_terminal_that_does_not_run_is_called_missing(desk):
    desk.run(30)
    hangs(desk)
    hangs(desk)
    (alarm,) = desk.journal("critical")
    assert "nie znaleziono programu MetaTrader" in alarm


def test_a_terminal_that_cannot_be_closed_is_not_called_missing(db, tmp_path, terminal, monkeypatch):
    ours = terminal("MT5")
    monkeypatch.setattr(supervisor._Terminal, "ask", lambda _: None)  # as if the system refused
    monkeypatch.setattr(supervisor._Found, "kill", lambda _: None)
    desk = Desk(db, tmp_path, NOW, broker={"terminal": str(tmp_path / "MT5" / "terminal64.exe")})
    desk.run(30)
    hangs(desk)
    hangs(desk)
    assert ours.poll() is None
    (alarm,) = desk.journal("critical")
    assert "program MetaTrader nie daje sie zamknac" in alarm
    desk.http.close()


def test_whoever_was_woken_by_a_hanging_trader_hears_that_it_works_again(desk):
    desk.run(30)
    hangs(desk)
    desk.run(700)
    assert desk.internet.messages == []
    hangs(desk)
    (alarm,) = desk.internet.messages
    assert "drugi raz" in alarm
    desk["trader"].code = 1  # it dies once more, which wakes nobody
    desk.run(750)
    assert desk.internet.messages == [alarm, "handel: znowu pracuje"]
    desk.run(3700)
    hangs(desk)  # this one is forgiven, and nobody hears of it
    desk.run(700)
    assert len(desk.internet.messages) == 2


def test_what_happens_after_the_alarm_is_still_in_the_log_file(desk, tmp_path, caplog):
    desk.run(30)
    for _ in range(3):
        with (tmp_path / "logs" / "trader.log").open("a", encoding="utf-8") as file:
            file.write("rachunek 51234567 milczy\n")
        hangs(desk)
    assert len(desk.journal("critical")) == 1
    lines = [r.getMessage() for r in caplog.records if "nie daje znaku zycia" in r.getMessage()]
    assert len(lines) == 3
    assert "nie znaleziono programu MetaTrader" in lines[-1]
    assert "milczy; ponowny start za" in lines[-1]
    assert "51234567" not in caplog.text


def test_a_trader_that_hangs_again_and_again_wakes_the_owner_once(desk):
    desk.run(30)
    for _ in range(6):
        hangs(desk)
    assert len(desk.internet.messages) == 1
    assert len(desk.journal()) == 2  # the first time and the alarm
    desk.run(700)
    assert desk.internet.messages[1:] == ["handel: znowu pracuje"]


def test_two_hangs_far_apart_or_of_another_process_leave_the_terminal_alone(db, tmp_path, terminal):
    ours = terminal("MT5")
    desk = Desk(db, tmp_path, NOW, broker=BrokerSettings(terminal=str(tmp_path / "MT5" / "terminal64.exe")))
    desk.run(30)
    hangs(desk)
    desk.run(3700)
    hangs(desk)
    for _ in range(3):
        desk["collector"].silent = True
        desk.run(400)
    assert desk.lives("collector") > 2
    assert ours.poll() is None
    desk.http.close()


def asks(desk: Desk, ago: float = 0.0) -> None:
    """The trader has tried for minutes to reach a terminal that runs and answers nobody."""
    moment = desk.clock.now() - timedelta(seconds=ago)
    desk.db.log(
        "trader", "error", {"message": "nie odpowiada"}, now=moment, ref=board.MUTE, severity="warning"
    )


def test_a_terminal_that_answers_nobody_is_closed_when_the_trader_asks(db, tmp_path, terminal):
    ours, other = terminal("MT5"), terminal("Inny terminal")
    desk = Desk(db, tmp_path, NOW, broker={"terminal": str(tmp_path / "MT5" / "terminal64.exe")})
    desk.clock.on_sleep = lambda: time.sleep(0.01)  # a real program needs real time to go
    desk.run(30)
    asks(desk)
    desk.step()
    assert ours.wait(5) is not None
    assert other.poll() is None
    assert "zamknieto program MetaTrader" in desk.journal("warning")[-1]
    assert desk.journal("critical") == []
    assert desk.lives("trader") == 1  # it is the one that starts the terminal again
    desk.http.close()


def test_one_request_closes_the_terminal_once(db, tmp_path, terminal):
    program = {"terminal": str(tmp_path / "MT5" / "terminal64.exe")}
    terminal("MT5")
    desk = Desk(db, tmp_path, NOW, broker=program)
    desk.clock.on_sleep = lambda: time.sleep(0.01)
    asks(desk)
    desk.step()
    again = terminal("MT5")
    desk.run(600)
    desk.supervisor.stop()
    desk.http.close()
    after = Desk(db, tmp_path, desk.clock.now(), broker=program)  # nor does the next supervisor
    after.run(30)
    assert again.poll() is None
    asks(after)
    after.clock.on_sleep = lambda: time.sleep(0.01)
    after.step()
    assert again.wait(5) is not None
    after.http.close()


def test_a_request_from_long_ago_means_nothing(db, tmp_path, terminal):
    ours = terminal("MT5")
    desk = Desk(db, tmp_path, NOW, broker={"terminal": str(tmp_path / "MT5" / "terminal64.exe")})
    asks(desk, ago=360)
    desk.run(30)
    assert ours.poll() is None
    desk.http.close()


def test_a_terminal_that_does_not_run_is_not_waited_for(desk):
    asks(desk)
    before = desk.clock.now()
    desk.step(0)
    assert desk.clock.now() - before < timedelta(seconds=1)
    assert "nie znaleziono programu MetaTrader" in desk.journal("warning")[-1]


# -- command lines ---------------------------------------------------------------------------------


def test_the_processes_are_started_with_full_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    found = supervisor.commands(Path("config/desk.toml"), Path("var"))
    assert {name: line[-1] for name, line in found.items()} == {
        "trader": "run",
        "collector": "collect",
        "agents": "agents",
        "api": "serve",
    }
    assert set(found) | {"supervisor"} == set(board.SILENCE)
    for line in found.values():
        assert line[1:-1] == [
            "-m",
            "desk",
            "--config",
            str(tmp_path / "config" / "desk.toml"),
            "--state",
            str(tmp_path / "var"),
        ]


def test_a_supervisor_without_a_window_starts_the_ordinary_python(monkeypatch):
    monkeypatch.setattr(sys, "executable", str(Path("/venv") / "pythonw.exe"))
    line = supervisor.commands(Path("config/desk.toml"), Path("var"))["trader"]
    assert Path(line[0]).name == "python.exe"
