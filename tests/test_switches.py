"""Operator switches. Anything unreadable means the safe position."""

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


def test_kill_switch_works_through_the_database(db, tmp_path):
    assert switches.killed(db, tmp_path) == ""
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="spread oszalal")
    assert "spread oszalal" in switches.killed(db, tmp_path)
    assert (tmp_path / "KILL").exists()


def test_a_file_alone_is_enough_to_stop_the_desk(db, tmp_path):
    (tmp_path / "KILL").touch()
    assert switches.killed(db, tmp_path) != ""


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


def test_an_unreadable_kill_state_counts_as_killed(db, tmp_path):
    db.set_control("kill", "moze", actor="ktos", now=NOW)
    assert switches.killed(db, tmp_path) != ""


def test_experiments_are_switched_by_hand(db):
    switches.set_experiments(db, True, actor="cli", now=NOW)
    assert switches.experiments(db) is True
