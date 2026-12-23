"""The Performance Auditor takes away what does not earn what the lab has seen, and nothing else."""

from datetime import UTC, datetime, timedelta

import pytest

from desk import audit, registry
from desk.domain import Mode
from desk.lab.report import LabReport, load
from desk.quant.strategy import code_fingerprint
from desk.store.db import Database, dumps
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


def paid(db: Database, count: int, spread: float, closed: datetime = NOW, **more) -> None:
    """Trades of any strategy, for which the study had reckoned with a spread of 0.20."""
    for number in range(count):
        context = dumps({"quote_spread": spread, "study_spread": 0.20})
        more = {"context": context, "strategy_id": f"s-{number % 2}", "fill_price": 3600.05} | more
        intent(db, closed - timedelta(hours=number), **more)


def warned(db: Database) -> list[str]:
    return [e.payload["message"] for e in db.events(kind="strategy", min_severity="warning")]


def test_the_owner_hears_once_a_month_that_the_broker_is_much_dearer_than_the_study(db):
    paid(db, 6, 0.42)  # with the slippage 0.47 in all instead of 0.25
    check(db)
    check(db)
    [text] = warned(db)
    for part in ("koszty sa 1.9 raza wieksze", "6 transakcji", "brokera", "desk report"):
        assert part in text
    [event] = db.events(kind="strategy", min_severity="warning")
    assert event.ref.startswith("phone:")
    assert status(db) == "EXPERIMENT"  # nothing is taken away for that
    later = NOW + timedelta(days=31)
    paid(db, 6, 0.42, later)
    audit.enforce(db, Mode.DRY_RUN, later)
    assert len(warned(db)) == 2


def test_a_wide_spread_on_an_account_without_slippage_is_not_called_dear_costs(db):
    """In all they are lower than in the study, but on an account with real money they would not be."""
    paid(db, 6, 0.32, fill_price=3600.0)
    check(db)
    [text] = warned(db)
    assert "spread jest 1.6 raza wiekszy niz w badaniu" in text
    assert "koszty sa" not in text
    assert "poszukaj tanszego brokera" in text


def test_a_warning_of_the_simulation_does_not_silence_the_one_of_the_demo_account(db):
    for mode in (Mode.DRY_RUN, Mode.DEMO):
        paid(db, 6, 0.42, mode=mode.value)
        audit.enforce(db, mode, NOW)
        audit.enforce(db, mode, NOW)
    assert len(warned(db)) == 2


def test_costs_like_those_of_the_study_are_no_news(db):
    paid(db, 20, 0.28)
    check(db)
    assert warned(db) == []


def test_costs_of_the_other_mode_or_of_long_ago_warn_nobody(db):
    paid(db, 6, 0.90, mode="DEMO")
    paid(db, 6, 0.90, NOW - timedelta(days=60))
    check(db)
    assert warned(db) == []
