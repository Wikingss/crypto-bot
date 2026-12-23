"""Which strategies may trade: the lab gives, a person or the auditor can only take away."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from desk import registry
from desk.alerts import PHONE
from desk.lab.report import LabReport
from desk.lab.universe import Unit, trials
from desk.store.db import Database
from tests.wishes import Wish, study, trial

NOW = datetime(2027, 1, 4, 12, tzinfo=UTC)
GOLD, INDEX = (next(t for t in trials() if t.cell == cell) for cell in ("trend-gold", "noise-indices"))


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def report(created: datetime = NOW, code: str | None = None, **verdicts: str) -> LabReport:
    listed = {"gold": GOLD, "index": INDEX}
    return study({listed[name]: verdict for name, verdict in verdicts.items()}, created=created, code=code)


def status(db) -> dict[str, str]:
    return {e.id: e.status for e in registry.entries(db)}


def test_the_report_decides_what_may_run(db):
    registry.sync(db, report(gold="APPROVED", index="EXPERIMENT"), now=NOW)
    assert status(db) == {GOLD.id: "APPROVED", INDEX.id: "EXPERIMENT"}
    [first, _] = registry.entries(db)
    assert {u.symbol for u in first.trial.units} == {"XAUUSD"}
    assert first.current


def test_a_rejected_trial_never_enters(db):
    registry.sync(db, report(gold="REJECTED"), now=NOW)
    assert registry.entries(db) == []


def everything(db) -> list[list[tuple]]:
    return [[tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in ("events", "strategies", "lab_runs")]


def test_a_verdict_that_somebody_has_changed_by_hand_is_not_believed(db):
    """One word in a file must not be enough to let a strategy trade. What was in force stays in force."""
    registry.sync(db, report(gold="REJECTED", index="EXPERIMENT"), now=NOW)
    before = everything(db)
    published = report(NOW.replace(month=4), gold="REJECTED", index="EXPERIMENT")
    for changed, verdict in ((0, "APPROVED"), (0, "EXPERIMENT"), (1, "APPROVED")):
        trials = list(published.trials)
        trials[changed] = trials[changed].model_copy(update={"verdict": verdict})
        with pytest.raises(registry.RegistryError, match=f"nie wynika z liczb.*: {trials[changed].id}$"):
            registry.sync(db, published.model_copy(update={"trials": trials}), now=NOW)
    assert everything(db) == before


def test_syncing_twice_changes_nothing(db):
    registry.sync(db, report(gold="APPROVED", index="APPROVED"), now=NOW)
    new = report(NOW.replace(month=4), gold="APPROVED", index="REJECTED")
    registry.sync(db, new, now=NOW)
    before = everything(db)
    registry.sync(db, new, now=NOW.replace(month=5))
    assert everything(db) == before
    assert db.one("SELECT count(*) AS n FROM trials")["n"] == 2


def test_a_strategy_that_the_next_run_does_not_choose_is_retired(db):
    registry.sync(db, report(gold="APPROVED", index="APPROVED"), now=NOW)
    registry.sync(db, report(NOW.replace(month=4), gold="APPROVED", index="REJECTED"), now=NOW)
    assert status(db) == {GOLD.id: "APPROVED"}
    row = db.one("SELECT status FROM strategies WHERE id = ?", (INDEX.id,))
    assert row["status"] == "RETIRED"


def test_a_suspension_survives_a_new_report_until_a_person_lifts_it(db):
    registry.sync(db, report(gold="APPROVED"), now=NOW)
    registry.suspend(db, GOLD.id, actor="audytor", now=NOW, reason="wyniki ponizej oczekiwan")
    registry.sync(db, report(NOW.replace(month=4), gold="APPROVED"), now=NOW)
    assert status(db) == {GOLD.id: "SUSPENDED"}
    registry.resume(db, GOLD.id, actor="wlasciciel", now=NOW, reason="sprawdzone")
    assert status(db) == {GOLD.id: "APPROVED"}


def test_a_suspension_outlives_a_study_that_does_not_choose_the_strategy(db):
    registry.sync(db, report(gold="EXPERIMENT", index="EXPERIMENT"), now=NOW)
    registry.suspend(db, GOLD.id, actor="audytor", now=NOW, reason="wyniki ponizej oczekiwan")
    registry.sync(db, report(NOW.replace(month=4), gold="REJECTED", index="EXPERIMENT"), now=NOW)
    with pytest.raises(registry.RegistryError, match="ostatnie badanie jej nie wybralo"):
        registry.resume(db, GOLD.id, actor="wlasciciel", now=NOW, reason="chce")
    registry.sync(db, report(NOW.replace(month=7), gold="EXPERIMENT", index="EXPERIMENT"), now=NOW)
    assert status(db) == {GOLD.id: "SUSPENDED", INDEX.id: "EXPERIMENT"}
    registry.resume(db, GOLD.id, actor="wlasciciel", now=NOW, reason="wybrana na nowo")
    assert status(db)[GOLD.id] == "EXPERIMENT"


def test_an_older_study_that_is_put_back_is_in_force_again(db):
    first = report(gold="EXPERIMENT", index="REJECTED")
    second = report(NOW.replace(month=4), gold="REJECTED", index="EXPERIMENT")
    for published in (first, second, first, first):
        registry.sync(db, published, now=NOW)
    assert status(db) == {GOLD.id: "EXPERIMENT"}
    assert db.one("SELECT count(*) AS n FROM lab_runs")["n"] == 2


def test_an_older_version_of_the_program_that_is_put_back_trades_again(db):
    old, new = report(gold="EXPERIMENT"), report(NOW.replace(month=4), code="b" * 16, gold="EXPERIMENT")
    for published in (old, new, old):
        registry.sync(db, published, now=NOW)
    [entry] = registry.entries(db)
    assert entry.current


def test_a_market_that_nobody_has_studied_is_not_traded(db, monkeypatch):
    registry.sync(db, report(index="APPROVED"), now=NOW)
    wider = replace(INDEX, units=(*INDEX.units, Unit("XAUUSD", INDEX.units[0].strategy)))
    monkeypatch.setattr(registry, "trials", lambda: (wider,))
    [entry] = registry.entries(db)
    assert not entry.current
    again = report(NOW.replace(month=4), index="APPROVED")
    studied = again.trials[0].model_copy(update={"symbols": [u.symbol for u in wider.units]})
    registry.sync(db, again.model_copy(update={"trials": [studied]}), now=NOW)
    [entry] = registry.entries(db)
    assert entry.current


def test_lifting_a_suspension_cannot_promote(db):
    registry.sync(db, report(gold="EXPERIMENT"), now=NOW)
    with pytest.raises(registry.RegistryError, match="nie jest wstrzymana"):
        registry.resume(db, GOLD.id, actor="wlasciciel", now=NOW, reason="chce")
    registry.suspend(db, GOLD.id, actor="wlasciciel", now=NOW, reason="przerwa")
    registry.resume(db, GOLD.id, actor="wlasciciel", now=NOW, reason="koniec przerwy")
    assert status(db) == {GOLD.id: "EXPERIMENT"}


def test_every_change_is_in_the_journal(db):
    registry.sync(db, report(gold="APPROVED"), now=NOW)
    registry.suspend(db, GOLD.id, actor="audytor", now=NOW, reason="wyniki ponizej oczekiwan")
    found = [(e.actor, e.payload["status"], e.severity) for e in db.events(kind="strategy", ref=GOLD.id)]
    assert found == [("audytor", "SUSPENDED", "critical"), ("rejestr", "APPROVED", "info")]


def test_the_owner_hears_of_strategies_that_need_no_consent_to_experiments(db):
    """Once, on the phone. It is his study, or somebody else has put one there."""

    def told() -> list[tuple[str, str]]:
        return [(e.severity, e.payload["message"]) for e in reversed(db.events()) if e.ref.startswith(PHONE)]

    registry.sync(db, report(gold="EXPERIMENT", index="EXPERIMENT"), now=NOW)
    assert told() == []
    both = report(NOW.replace(month=4), gold="APPROVED", index="APPROVED")
    registry.sync(db, both, now=NOW)
    registry.sync(db, both, now=NOW)
    [(severity, text)] = told()
    assert severity == "warning"
    assert f"nowe badanie dopuscilo strategie: {GOLD.id}, {INDEX.id}; handluja takze bez" in text
    registry.suspend(db, GOLD.id, actor="audytor", now=NOW, reason="wyniki ponizej oczekiwan")
    registry.sync(db, report(NOW.replace(month=7), gold="APPROVED", index="APPROVED"), now=NOW)
    assert len(told()) == 1  # a suspended strategy stays so, whatever a new study says


def test_a_suspension_can_be_read_by_somebody_who_knows_no_statuses(db):
    registry.sync(db, report(gold="APPROVED"), now=NOW)
    registry.suspend(db, GOLD.id, actor="audytor", now=NOW, reason="wyniki gorsze od badania")
    [event, *_] = db.events(kind="strategy", ref=GOLD.id)
    assert event.payload["message"] == f"strategia {GOLD.id} wstrzymana: wyniki gorsze od badania"


def test_results_of_other_code_do_not_count(db):
    registry.sync(db, report(code="stary-kod", gold="APPROVED"), now=NOW)
    [entry] = registry.entries(db)
    assert not entry.current


def test_a_strategy_outside_the_closed_list_is_refused(db):
    odd = trial(Wish(), name="magia")
    for verdict in ("APPROVED", "REJECTED"):
        with pytest.raises(registry.RegistryError, match=f"spoza listy: {odd.id}$"):
            registry.sync(db, study({odd: verdict}), now=NOW)
    assert everything(db) == [[], [], []]


def test_a_strategy_that_stands_twice_in_a_study_is_refused(db):
    """Two rows with different verdicts could contradict each other, and nobody would see which one counts."""
    whole = report(gold="EXPERIMENT")
    twice = whole.model_copy(update={"trials": [*whole.trials, whole.trials[0]]})
    with pytest.raises(registry.RegistryError, match=f"dwa razy: {whole.trials[0].id}$"):
        registry.sync(db, twice, now=NOW)
    assert everything(db) == [[], [], []]


def test_an_unknown_strategy_cannot_be_suspended(db):
    with pytest.raises(registry.RegistryError, match="nie ma"):
        registry.suspend(db, "nic", actor="wlasciciel", now=NOW, reason="x")
