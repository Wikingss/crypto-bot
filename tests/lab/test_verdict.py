"""The rule that turns numbers into a verdict, and the look back from a published verdict to its numbers."""

from pathlib import Path

import pytest

from desk.lab import report
from desk.lab.universe import trials
from desk.lab.verdict import MIN_TRADES, contradicted, judge
from tests.wishes import study

ORDER = ["REJECTED", "EXPERIMENT", "APPROVED"]
TRIAL = trials()[0]


@pytest.fixture(scope="module")
def published() -> report.LabReport:
    found = report.load(Path(__file__).parents[2] / "research" / "results.json")
    assert found is not None
    return found


def with_trial(found: report.LabReport, name: str, **changes: object) -> report.LabReport:
    """The report after somebody has changed one entry."""
    changed = [t.model_copy(update=changes) if t.id == name else t for t in found.trials]
    return found.model_copy(update={"trials": changed})


SINGLE = "osobno nie do odróżnienia od szczęścia"


@pytest.mark.parametrize(
    ("change", "verdict", "reasons"),
    [
        ({}, "APPROVED", []),
        ({"trades": 299}, "EXPERIMENT", ["za mało transakcji: 299 z 300"]),
        ({"past": 0.0, "stressed": -0.01}, "EXPERIMENT", ["traci po kosztach"]),
        ({"stressed": 0.0}, "EXPERIMENT", ["traci, gdy koszty są o połowę wyższe"]),
        ({"sealed": 0.0}, "EXPERIMENT", ["traci na danych odłożonych na koniec"]),
        ({"adjusted_p": 0.051}, "APPROVED", [SINGLE]),
        ({"adjusted_p": None}, "APPROVED", [SINGLE]),
        ({"proven": False}, "EXPERIMENT", ["sama metoda wyboru nie przeszła wszystkich bramek"]),
        ({"chosen": False}, "EXPERIMENT", ["wynik z przeszłości poniżej progu wyboru"]),
        (
            {"proven": False, "chosen": False},
            "EXPERIMENT",
            ["sama metoda wyboru nie przeszła wszystkich bramek"],
        ),
        ({"candidate": False}, "REJECTED", ["inny wariant albo inny pomysł ma lepszy wynik"]),
        ({"candidate": False, "trades": 299}, "REJECTED", ["za mało transakcji: 299 z 300"]),
    ],
    ids=str,
)
def test_a_strategy_that_is_just_good_enough_fails_by_a_single_step(change, verdict, reasons):
    """The thresholds of research/PREREJESTRACJA.md. They were registered before the study was run."""
    [row] = study({TRIAL: "APPROVED"}).trials
    facts = {"trades": 300, "past": 0.001, "sealed": 0.001} | change
    research = row.research.model_copy(update={"trades": facts.pop("trades"), "mean_r": facts.pop("past")})
    holdout = row.research.model_copy(update={"mean_r": facts.pop("sealed")})
    just = {"stressed": 0.001, "adjusted_p": 0.05, "candidate": True, "chosen": True, "proven": True}
    assert judge(research, holdout, **just | facts) == (verdict, reasons)


def test_the_rule_gives_every_published_verdict_again(published):
    """The rejected ones too, reasons included, so the rule is still the one of the published study."""
    drawn, proven = {c.name for c in published.curves}, all(g.ok for g in published.gates)
    for t in published.trials:
        numbers = {"stressed": t.stressed_mean_r, "adjusted_p": t.adjusted_p, "proven": proven}
        possible = [
            judge(t.research, t.holdout, **numbers, candidate=t.id in drawn, chosen=chosen)
            for chosen in (True, False)
        ]
        assert (t.verdict, t.reasons) in possible, t.id
    assert contradicted(published) == []


def test_no_published_strategy_can_be_raised_by_one_word(published):
    for t in published.trials:
        for higher in ORDER[ORDER.index(t.verdict) + 1 :]:
            assert contradicted(with_trial(published, t.id, verdict=higher)) == [t.id], (t.id, higher)


@pytest.mark.parametrize("verdict", ["EXPERIMENT", "APPROVED"])
def test_a_strategy_may_be_taken_away_by_hand(verdict):
    assert contradicted(with_trial(study({TRIAL: verdict}), TRIAL.id, verdict="REJECTED")) == []


@pytest.mark.parametrize("verdict", ["EXPERIMENT", "APPROVED"])
@pytest.mark.parametrize(
    "change",
    [
        {"research": {"trades": MIN_TRADES - 1}},
        {"research": {"mean_r": -0.01}},
        {"holdout": {"mean_r": -0.01}},
        {"stressed_mean_r": -0.01},
        {"adjusted_p": 0.2},
        {"adjusted_p": None},
        {"reasons": ["traci po kosztach"]},
    ],
    ids=str,
)
def test_a_verdict_needs_the_numbers_and_reasons_from_which_it_follows(change, verdict):
    found = study({TRIAL: verdict})
    assert contradicted(found) == []
    [row] = found.trials
    [(name, value)] = change.items()
    new = getattr(row, name).model_copy(update=value) if isinstance(value, dict) else value
    assert contradicted(with_trial(found, TRIAL.id, **{name: new})) == [TRIAL.id]


@pytest.mark.parametrize("verdict", ["EXPERIMENT", "APPROVED"])
@pytest.mark.parametrize(
    "change",
    [{"gates": []}, {"gates": [report.Gate(name="costs", ok=False, detail="")]}, {"curves": []}],
    ids=["no gates", "a closed gate", "not drawn"],
)
def test_a_verdict_needs_the_whole_study_around_it(change, verdict):
    found = study({TRIAL: verdict})
    assert contradicted(found.model_copy(update=change)) == [TRIAL.id]


def test_only_an_approval_needs_the_sealed_period():
    for verdict, wrong in (("EXPERIMENT", []), ("APPROVED", [TRIAL.id])):
        assert contradicted(with_trial(study({TRIAL: verdict}), TRIAL.id, holdout=None)) == wrong
