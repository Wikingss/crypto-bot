"""Operator switches. Anything unreadable means the safe position."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from desk import switches
from desk.domain import Mode
from desk.store.db import Database

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def test_a_new_desk_does_not_send_orders(db):
    assert switches.mode(db) is Mode.DRY_RUN
    assert switches.experiments(db) is False


def test_mode_follows_the_control_and_nonsense_means_dry_run(db):
    switches.set_mode(db, Mode.DEMO, actor="cli", now=NOW, reason="testy zaliczone")
    assert switches.mode(db) is Mode.DEMO
    db.set_control("mode", "REAL", actor="ktos", now=NOW)
    assert switches.mode(db) is Mode.DRY_RUN


def test_orders_are_allowed_on_the_confirmed_account_only(db):
    ours = switches.mark(5_012_345, "Broker-Demo")
    assert not switches.confirmed(db, ours)
    switches.set_mode(db, Mode.DEMO, actor="cli", now=NOW, reason="testy zaliczone", account=ours)
    assert switches.confirmed(db, ours)
    for login, server in (
        (5_012_346, "Broker-Demo"),
        (5_012_445, "Broker-Demo"),
        (5_012_345, "Broker-Demo2"),
    ):
        assert not switches.confirmed(db, switches.mark(login, server))
    switches.set_mode(db, Mode.DEMO, actor="cli", now=NOW, reason="nie wiadomo gdzie")
    assert not switches.confirmed(db, ours)
    assert not switches.confirmed(db, "")


def test_the_mark_of_an_account_does_not_show_its_number():
    assert "5012345" not in switches.mark(5_012_345, "Broker-Demo")
    assert "Broker" not in switches.mark(5_012_345, "Broker-Demo")


def test_kill_switch_works_through_the_database(db, tmp_path):
    assert switches.killed(db, tmp_path) == ""
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="spread oszalal")
    assert "spread oszalal" in switches.killed(db, tmp_path)
    assert (tmp_path / "KILL").exists()


def test_a_file_alone_is_enough_to_stop_the_desk(db, tmp_path):
    (tmp_path / "KILL").touch()
    assert switches.killed(db, tmp_path) != ""


@pytest.mark.parametrize("name", ["KILL.txt", "kill", "Kill.TXT", "KILL.txt.txt", "kill .txt"])
def test_the_file_works_as_the_explorer_makes_it(db, tmp_path, name):
    """Windows hides the ending of a text document, so its owner sees nothing but KILL."""
    (tmp_path / name).touch()
    assert name in switches.killed(db, tmp_path)
    switches.release(db, tmp_path, actor="cli", now=NOW, reason="sprawdzone")
    assert switches.killed(db, tmp_path) == ""
    assert not (tmp_path / name).exists()


def test_a_file_with_another_name_stops_nothing(db, tmp_path):
    for name in ("KILLED", "skill.txt", "kill-switch.md", "desk.kill"):
        (tmp_path / name).touch()
    assert switches.killed(db, tmp_path) == ""
    assert switches.killed(db, tmp_path / "not there yet") == ""


def test_a_missing_file_does_not_release_the_switch(db, tmp_path):
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="x")
    (tmp_path / "KILL").unlink()
    assert switches.killed(db, tmp_path) != ""


def test_release_needs_a_reason_and_clears_both(db, tmp_path):
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="x")
    with pytest.raises(ValueError, match="powod"):
        switches.release(db, tmp_path, actor="cli", now=NOW, reason="  ")
    switches.release(db, tmp_path, actor="cli", now=NOW, reason="sprawdzone")
    assert switches.killed(db, tmp_path) == ""
    kinds = [(e.actor, e.payload["key"], e.payload["value"]) for e in db.events(kind="control")]
    assert kinds == [("cli", "kill", "off"), ("panel", "kill", "on")]


def test_a_release_that_cannot_be_written_down_leaves_the_switch_as_it_was(db, tmp_path, monkeypatch):
    """Somebody has been reading for so long that the last step of the change is not done."""
    names = {"KILL", "KILL.txt"}
    for name in names:
        (tmp_path / name).touch()
    whole = Database.write

    @contextmanager
    def busy(self):
        with whole(self) as con:
            yield con
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Database, "write", busy)
    with pytest.raises(sqlite3.OperationalError):
        switches.release(db, tmp_path, actor="cli", now=NOW, reason="juz dobrze")
    assert {p.name for p in switches.kill_files(tmp_path)} == names
    assert switches.killed(db, tmp_path) != ""


def test_an_empty_folder_stops_the_desk_and_is_released_like_a_file(db, tmp_path):
    (tmp_path / "KILL").mkdir()
    assert "KILL" in switches.killed(db, tmp_path)
    switches.release(db, tmp_path, actor="cli", now=NOW, reason="sprawdzone")
    assert switches.killed(db, tmp_path) == ""
    assert not (tmp_path / "KILL").exists()


def test_a_file_that_stays_keeps_the_switch_and_is_named(db, tmp_path):
    """Nothing may say that the switch is released while the desk still stands."""
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="x")
    folder = tmp_path / "Kill.stop"
    folder.mkdir()
    (folder / "czyjs plik.txt").touch()
    with pytest.raises(ValueError, match="nadal wcisniety, usun recznie") as refused:
        switches.release(db, tmp_path, actor="cli", now=NOW, reason="sprawdzone")
    assert str(folder) in str(refused.value)
    assert (folder / "czyjs plik.txt").exists()  # what somebody has put there is not ours
    assert switches.killed(db, tmp_path) != ""
    assert [e.payload["value"] for e in db.events(kind="control")] == ["on"]


def test_an_unreadable_kill_state_counts_as_killed(db, tmp_path):
    db.set_control("kill", "moze", actor="ktos", now=NOW)
    assert switches.killed(db, tmp_path) != ""


def test_experiments_are_switched_by_hand(db):
    switches.set_experiments(db, True, actor="cli", now=NOW)
    assert switches.experiments(db) is True
