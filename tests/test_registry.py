"""Which strategies may trade: the lab gives, a person or the auditor can only take away."""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from desk import registry
from desk.lab.report import LabReport, Score, Trial
from desk.lab.universe import Unit, trials
from desk.quant.strategy import code_fingerprint
from desk.store.db import Database

NOW = datetime(2027, 1, 4, 12, tzinfo=UTC)
SCORE = Score(
    start=date(2010, 1, 4), end=date(2023, 12, 29), trades=900, mean_r=0.05, std_r=1.5, cost_r=0.04,
    sharpe=0.8, t=2.4, profit_factor=1.1, win_rate=0.42, max_drawdown_r=20.0, positive_years=0.7,
)  # fmt: skip
GOLD, INDEX = (next(t for t in trials() if t.cell == cell) for cell in ("trend-gold", "noise-indices"))


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


def report(created: datetime = NOW, code: str | None = None, **verdicts: str) -> LabReport:
    by_cell = {"gold": GOLD, "index": INDEX}
    listed = [
        Trial(
            id=by_cell[name].id,
            family=by_cell[name].family,
            params=dict(by_cell[name].params),
            group=by_cell[name].group.value,
            symbols=[u.symbol for u in by_cell[name].units],
            research=SCORE,
            stressed_mean_r=0.03,
            deflated=0.5,
            holdout=SCORE,
            verdict=verdict,
            reasons=["wynik"],
        )
        for name, verdict in verdicts.items()
    ]
    return LabReport(
        created=created, code=code or code_fingerprint(), data={"XAUUSD": "a" * 16},
        trials_counted=len(listed), pbo=0.2, trials=listed, portfolios=[], curves=[], accounts=[], notes=[],
    )  # fmt: skip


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


def test_syncing_twice_changes_nothing(db):
    registry.sync(db, report(gold="APPROVED", index="APPROVED"), now=NOW)
    new = report(NOW.replace(month=4), gold="APPROVED", index="REJECTED")
    registry.sync(db, new, now=NOW)

    def everything() -> list[list[tuple]]:
        return [
            [tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in ("events", "strategies", "lab_runs")
        ]

    before = everything()
    registry.sync(db, new, now=NOW.replace(month=5))
    assert everything() == before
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
    strange = report(gold="APPROVED")
    odd = strange.trials[0].model_copy(update={"id": "magia-0000-gold"})
    with pytest.raises(registry.RegistryError, match="magia"):
        registry.sync(db, strange.model_copy(update={"trials": [odd]}), now=NOW)
    assert registry.entries(db) == []


def test_an_unknown_strategy_cannot_be_suspended(db):
    with pytest.raises(registry.RegistryError, match="nie ma"):
        registry.suspend(db, "nic", actor="wlasciciel", now=NOW, reason="x")
