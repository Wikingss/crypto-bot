"""What the numbers of one strategy allow. The thresholds were written down before the results were seen.

The study gives its verdicts with `judge`. Whoever reads a published study asks for the `objection` first: a
file can be changed by hand, and one word must not let a strategy trade that the study has rejected.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection

from desk.lab.report import LabReport, Score, Verdict

MIN_TRADES = 300


def judge(
    research: Score,
    holdout: Score | None,
    *,
    stressed: float,
    adjusted_p: float | None,
    candidate: bool,
    chosen: bool,
    proven: bool,
) -> tuple[Verdict, list[str]]:
    """The verdict on one strategy and every doubt about it.

    `candidate`: it is among the best of the past. `chosen`: it is also good enough for the rule.
    `proven`: the procedure that picks them has passed all of its gates.
    """
    doubts = []
    if research.trades < MIN_TRADES:
        doubts.append(f"za mało transakcji: {research.trades} z {MIN_TRADES}")
    if research.mean_r <= 0:
        doubts.append("traci po kosztach")
    elif stressed <= 0:
        doubts.append("traci, gdy koszty są o połowę wyższe")
    if holdout and holdout.mean_r <= 0:
        doubts.append("traci na danych odłożonych na koniec")
    if adjusted_p is None or adjusted_p > 0.05:
        doubts.append("osobno nie do odróżnienia od szczęścia")
    if not candidate:
        return "REJECTED", doubts or ["inny wariant albo inny pomysł ma lepszy wynik"]
    if not proven:
        doubts.append("sama metoda wyboru nie przeszła wszystkich bramek")
    elif not chosen:
        doubts.append("wynik z przeszłości poniżej progu wyboru")
    # not being provable on its own is no obstacle: the evidence is that of the procedure
    solid = research.trades >= MIN_TRADES and stressed > 0 and holdout is not None and holdout.mean_r > 0
    return "APPROVED" if proven and chosen and solid else "EXPERIMENT", doubts


def objection(report: LabReport, known: Collection[str]) -> str:
    """Why the lab of this program, with these strategies, cannot have written the report. Empty if it can."""
    listed = Counter(t.id for t in report.trials)
    if strange := [name for name in listed if name not in known]:
        return f"raport zawiera strategie spoza listy: {', '.join(strange)}"
    if twice := [name for name, count in listed.items() if count > 1]:
        return f"raport wymienia dwa razy: {', '.join(twice)}"
    if changed := contradicted(report):
        return f"ocena nie wynika z liczb, ktore stoja obok niej: {', '.join(changed)}"
    return ""


def contradicted(report: LabReport) -> list[str]:
    """Strategies that a report lets trade although this does not follow from what stands beside them.

    A rejected one needs no proof: taking a strategy away is always allowed.
    """
    proven = bool(report.gates) and all(gate.ok for gate in report.gates)
    drawn = {curve.name for curve in report.curves}  # the study draws a line for every candidate
    found = []
    for t in report.trials:
        possible = [
            judge(
                t.research,
                t.holdout,
                stressed=t.stressed_mean_r,
                adjusted_p=t.adjusted_p,
                candidate=t.id in drawn,
                chosen=chosen,
                proven=proven,
            )
            for chosen in (True, False)
        ]
        if t.verdict != "REJECTED" and (t.verdict, t.reasons) not in possible:
            found.append(t.id)
    return found
