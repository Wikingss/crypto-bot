"""The Performance Auditor takes away what does not earn what the lab has seen, and nothing else."""

from datetime import UTC, datetime, timedelta

import pytest

from desk import audit, registry
from desk.domain import Mode
from desk.lab.report import LabReport, load
from desk.quant.strategy import code_fingerprint
from desk.store.db import Database
from tests.factories import intent
from tests.wishes import Wish, published, trial

NOW = datetime(2027, 1, 5, 22, tzinfo=UTC)
TRIAL = trial(Wish())


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A register with one strategy, whose trades gave 0.05 R in the sealed years and scattered by 1.5."""
    monkeypatch.setattr(registry, "trials", lambda: (TRIAL,))
    published({TRIAL: "EXPERIMENT"}, tmp_path)
    made = Database(tmp_path / "desk.db")
    registry.sync(made, load(tmp_path / "research" / "results.json"), now=NOW - timedelta(days=60))
    yield made
    made.close()


def trades(db: Database, *results: float, **more) -> None:
    for number, r in enumerate(results):
        closed = NOW - timedelta(days=30) + timedelta(hours=number)
        intent(
            db,
            closed,
            **{"r": r, "net": 2.5 * r, "strategy_id": TRIAL.id, "fingerprint": code_fingerprint()} | more,
        )


def status(db: Database) -> str:
    [found] = registry.entries(db)
    return found.status


def check(db: Database, mode: Mode = Mode.DRY_RUN) -> audit.Review:
    audit.enforce(db, mode, NOW)
    [found] = audit.review(db, mode)
    return found


def test_a_strategy_far_below_its_promise_is_stopped_and_the_owner_hears_why(db):
    trades(db, *[-1.0] * 20)
    found = check(db)
    assert (found.trades, found.total_r) == (20, pytest.approx(-20.0))
    assert found.expected_r == pytest.approx(1.0)
    assert found.limit_r == pytest.approx(1.0 - 2.5 * 1.5 * 20**0.5)
    assert status(db) == "SUSPENDED"
    [event] = db.events(kind="strategy", min_severity="critical")
    assert event.actor == "audytor"
    for part in ("-20.0 R", "20 transakcjach", "+1.0 R", "-15.8 R"):
        assert part in event.payload["message"]


def newer(folder, **score) -> LabReport:
    """The study with another result in the sealed years."""
    old = load(folder / "research" / "results.json")
    assert old is not None
    trials = [old.trials[0].model_copy(update={"holdout": old.trials[0].holdout.model_copy(update=score)})]
    more = {"created": old.created + timedelta(days=90), "trials": trials, "data": {"XAUUSD": "b" * 16}}
    return old.model_copy(update=more)


def test_the_study_in_force_makes_the_promise_and_not_the_newest_one(db, tmp_path):
    trades(db, *[0.0] * 20)
    registry.sync(db, newer(tmp_path, mean_r=0.5), now=NOW - timedelta(days=50))
    assert check(db).expected_r == pytest.approx(10.0)
    registry.sync(db, load(tmp_path / "research" / "results.json"), now=NOW - timedelta(days=40))
    assert check(db).expected_r == pytest.approx(1.0)


def test_a_few_trades_prove_nothing(db):
    trades(db, *[-1.0] * 19)
    assert not check(db).failed
    assert status(db) == "EXPERIMENT"


def test_a_bad_month_that_luck_explains_is_no_reason(db):
    trades(db, *[-1.0, 1.0, -1.0] * 8)  # -8 R; with the scatter of the study luck reaches down to -17 R
    found = check(db)
    assert found.limit_r < found.total_r < found.expected_r
    assert status(db) == "EXPERIMENT"


def test_small_losses_without_one_of_the_rare_wins_are_not_as_certain_as_they_look(db):
    trades(db, *[-0.45, -0.55] * 12)
    assert check(db).total_r == pytest.approx(-12.0)
    assert status(db) == "EXPERIMENT"


def test_one_huge_loss_cannot_hide_behind_the_scatter_that_it_makes(db):
    trades(db, *[0.0] * 19, -30.0)
    assert check(db).failed
    assert status(db) == "SUSPENDED"


def test_a_study_that_was_too_calm_is_not_believed(db, tmp_path):
    registry.sync(db, newer(tmp_path, std_r=0.1), now=NOW - timedelta(days=50))
    trades(db, *[-0.2] * 20)
    assert check(db).limit_r == pytest.approx(1.0 - 2.5 * 0.8 * 20**0.5)
    assert status(db) == "EXPERIMENT"


def test_a_strategy_that_somebody_has_brought_back_starts_again(db):
    trades(db, *[-1.0] * 30)
    check(db)
    registry.resume(db, TRIAL.id, actor="wlasciciel", now=NOW, reason="nowy broker")
    found = check(db)
    assert found.trades == 0
    assert status(db) == "EXPERIMENT"


def test_only_trades_of_the_same_mode_count(db):
    trades(db, *[-1.0] * 30)
    assert check(db, Mode.DEMO).trades == 0
    assert status(db) == "EXPERIMENT"


def test_trades_of_an_older_version_of_the_code_do_not_count(db):
    trades(db, *[-1.0] * 30, fingerprint="starszy kod")
    assert check(db).trades == 0
    assert status(db) == "EXPERIMENT"


def test_a_suspended_strategy_is_shown_but_not_suspended_again(db):
    registry.suspend(db, TRIAL.id, actor="trader", now=NOW - timedelta(days=50), reason="blad")
    trades(db, *[-1.0] * 30)
    assert check(db).failed
    assert len(db.events(kind="strategy", min_severity="critical")) == 1


def test_a_desk_without_strategies_has_nothing_to_review(tmp_path):
    empty = Database(tmp_path / "empty.db")
    audit.enforce(empty, Mode.DEMO, NOW)
    assert audit.review(empty, Mode.DEMO) == []
    empty.close()


# -- what the broker takes on top ------------------------------------------------------------------


def test_slippage_is_measured_at_the_entry_and_at_the_stop(db):
    # 0.50 worse at the entry and 1.00 worse than the stop at 3590, which was 10 away
    trades(db, -1.15, requested_price=3600.0, fill_price=3600.5, close_price=3589.0, exit_reason="STOP")
    trades(db, 0.5, requested_price=3600.0, fill_price=3600.0)
    assert check(db).slip_r == pytest.approx((0.05 + 0.10 + 0.0) / 2)


def test_slippage_beyond_all_costs_of_the_lab_is_reported_once_a_month(db):
    trades(db, *[0.1] * 20, requested_price=3600.0, fill_price=3600.6)  # 0.06 R, the lab counted 0.04
    check(db)
    check(db)
    [event] = db.events(kind="strategy", min_severity="warning")
    assert "0.06 R" in event.payload["message"]
    assert "0.04 R" in event.payload["message"]
    assert status(db) == "EXPERIMENT"
    audit.enforce(db, Mode.DRY_RUN, NOW + timedelta(days=31))
    assert len(db.events(kind="strategy", min_severity="warning")) == 2
