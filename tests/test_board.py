"""The notice board: who is alive, and what the trader last saw. Readers must be able to spot stale rows."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic_core import PydanticSerializationError

from desk import board
from desk.store.db import Database

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def test_a_heartbeat_replaces_the_previous_one(db):
    board.beat(db, "trader", NOW)
    board.beat(db, "trader", NOW + timedelta(seconds=5), status="busy", detail="wysylanie zlecenia")
    (beat,) = board.beats(db).values()
    assert (beat.process, beat.status, beat.detail) == ("trader", "busy", "wysylanie zlecenia")
    assert beat.time == NOW + timedelta(seconds=5)


def test_a_process_is_alive_only_for_a_while_and_longer_while_it_waits_for_the_broker(db):
    board.beat(db, "trader", NOW)
    beat = board.beats(db)["trader"]
    assert beat.alive(NOW + timedelta(seconds=30))
    assert not beat.alive(NOW + timedelta(seconds=90))
    board.beat(db, "trader", NOW, status="busy")
    busy = board.beats(db)["trader"]
    assert busy.alive(NOW + timedelta(seconds=240))  # the broker's own time-out is about 3 minutes
    assert not busy.alive(NOW + timedelta(seconds=400))


def test_unknown_process_or_status_is_a_programming_error(db):
    with pytest.raises(ValueError, match="proces"):
        board.beat(db, "cron", NOW)
    with pytest.raises(ValueError, match="status"):
        board.beat(db, "trader", NOW, status="fine")


def test_posted_views_come_back_typed_with_their_time(db):
    view = board.AccountView(
        source="mt5", server="Broker-Demo", login="***45", currency="USD", balance=1000, equity=998.5,
        margin_free=900, beyond=0, is_demo=True, hedging=True,
    )  # fmt: skip
    assert board.read(db, board.AccountView) is None
    board.post(db, view, NOW)
    posted = board.read(db, board.AccountView)
    assert posted is not None
    assert posted.value == view
    assert posted.time == NOW


def test_views_of_one_moment_are_written_together(db):
    gate = board.GateView(mode="DEMO", open=True, blocked_by=[])
    broken = board.TerminalView.model_construct(connected=object())  # cannot be written
    with pytest.raises(PydanticSerializationError):
        board.post_all(db, [gate, broken], NOW)
    assert board.read(db, board.GateView) is None
    board.post_all(db, [gate, board.PositionsView(rows=[])], NOW)
    assert board.read(db, board.GateView).time == board.read(db, board.PositionsView).time == NOW


def test_lists_are_posted_as_one_view(db):
    quote = board.SymbolView(
        market="XAUUSD", symbol="GOLD.pro", bid=3600.1, ask=3600.4, quote_time=NOW, spread=0.3,
        usual_spread=0.28, state="", next_release=None,
    )  # fmt: skip
    board.post(db, board.SymbolsView(rows=[quote]), NOW)
    posted = board.read(db, board.SymbolsView)
    assert posted is not None
    assert posted.value.rows[0].market == "XAUUSD"
