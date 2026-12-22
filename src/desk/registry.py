"""Which strategies may trade.

Only the published report of the lab can add one. A person, a mistake in its code or a result far
below the promise (`desk.audit`, plain arithmetic) can take it away, and only a person can bring it
back, never to more than the lab allowed. A strategy is always looked up in the closed list
of tested trials, so nothing untested can run, whatever the database says.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from desk.lab.report import LabReport
from desk.lab.universe import Trial, trials
from desk.lab.verdict import contradicted
from desk.store.db import Database, dumps, insert, iso, log

_WORDS = {
    "APPROVED": "dopuszczona",
    "EXPERIMENT": "dopuszczona jako eksperyment",
    "SUSPENDED": "wstrzymana",
    "RETIRED": "wycofana",
}


class RegistryError(RuntimeError):
    """The request makes no sense for the strategy's present status."""


@dataclass(frozen=True)
class Entry:
    trial: Trial
    status: str
    """APPROVED, EXPERIMENT or SUSPENDED."""
    fingerprint: str
    """Code with which the lab produced the results."""
    studied: tuple[str, ...]
    """Markets in which the lab has tested it."""
    reason: str

    @property
    def id(self) -> str:
        return self.trial.id

    @property
    def current(self) -> bool:
        """Are this still the code and the markets that were tested?"""
        return self.trial.unchanged(self.fingerprint, self.studied)


def entries(db: Database) -> list[Entry]:
    """Strategies that run or are held back, approved ones first."""
    known = {t.id: t for t in trials()}
    rows = db.query(
        "SELECT * FROM strategies WHERE status IN ('APPROVED', 'EXPERIMENT', 'SUSPENDED')"
        " ORDER BY status != 'APPROVED', id"
    )
    return [
        Entry(known[r["id"]], r["status"], r["fingerprint"], tuple(json.loads(r["symbols"])), r["reason"])
        for r in rows
        if r["id"] in known
    ]


def check(report: LabReport) -> None:
    """Refuse a report that the lab of this program cannot have written like this."""
    known = {t.id for t in trials()}
    if strange := [t.id for t in report.trials if t.id not in known]:
        raise RegistryError(f"raport zawiera strategie spoza listy: {', '.join(strange)}")
    if changed := contradicted(report):
        raise RegistryError(f"ocena nie wynika z liczb, ktore stoja obok niej: {', '.join(changed)}")


def sync(db: Database, report: LabReport, *, now: datetime) -> None:
    """Take over a published report: keep its results and update what may run.

    An older report that has been put back, alone or with its version of the program, is in force again.
    """
    check(report)
    known = {t.id: t for t in trials()}
    text = report.model_dump_json()
    run_id = hashlib.sha256(text.encode()).hexdigest()[:16]
    with db.write() as con:
        if not con.execute("SELECT 1 FROM lab_runs WHERE id = ?", (run_id,)).fetchone():
            kind = "holdout" if any(t.holdout for t in report.trials) else "research"
            row = {"id": run_id, "created": iso(report.created), "kind": kind, "config": "{}", "report": text}
            insert(con, "lab_runs", row)
        data = hashlib.sha256(dumps(report.data).encode()).hexdigest()[:16]
        wanted = {}
        for trial in report.trials:
            con.execute(
                "INSERT INTO trials(run_id, family, params, universe, data_fp, code_fp, metrics, created)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
                " run_id = excluded.run_id, metrics = excluded.metrics, created = excluded.created",
                (
                    run_id,
                    trial.family,
                    dumps(trial.params),
                    ",".join(trial.symbols),
                    data,
                    report.code,
                    trial.model_dump_json(),
                    iso(report.created),
                ),
            )
            if trial.verdict != "REJECTED":
                wanted[trial.id] = trial
        old = {r["id"]: r for r in con.execute("SELECT * FROM strategies").fetchall()}
        for name, row in old.items():
            if name in wanted or row["status"] == "RETIRED":
                continue
            if row["status"] == "SUSPENDED":  # else a later study could bring it back without a person
                con.execute(
                    "UPDATE strategies SET evidence = json_set(evidence, '$.verdict', 'REJECTED')"
                    " WHERE id = ?",
                    (name,),
                )
            else:
                _set(con, name, "RETIRED", "nowe badanie jej nie wybralo", "rejestr", now)
        approved = []
        for name, trial in wanted.items():
            held = name in old and old[name]["status"] == "SUSPENDED"
            con.execute(
                "INSERT INTO strategies"
                "(id, family, version, params, fingerprint, symbols, status, reason, evidence, updated)"
                " VALUES (?, ?, ?, ?, ?, ?, 'RESEARCH', '', ?, ?)"
                " ON CONFLICT DO UPDATE SET fingerprint = excluded.fingerprint, symbols = excluded.symbols,"
                " evidence = excluded.evidence",
                (
                    name,
                    trial.family,
                    known[name].units[0].strategy.version,
                    dumps(trial.params),
                    report.code,
                    dumps(trial.symbols),
                    dumps({"verdict": trial.verdict, "run": run_id}),
                    iso(now),
                ),
            )
            if not held and (name not in old or old[name]["status"] != trial.verdict):
                _set(con, name, trial.verdict, "; ".join(trial.reasons), "rejestr", now)
                if trial.verdict == "APPROVED":
                    approved.append(name)
        if approved:  # besides their own entries, by which the audit knows since when they are in
            text = f"nowe badanie potwierdzilo strategie: {', '.join(approved)}"
            payload = {"message": f"{text}; handluja takze bez polecenia desk experiments on"}
            log(con, "rejestr", "strategy", payload, now=now, ref="phone:approved", severity="warning")


def suspend(db: Database, strategy_id: str, *, actor: str, now: datetime, reason: str) -> None:
    """Stop new trades of one strategy. Its open positions run to their own exit."""
    with db.write() as con:
        row = _row(con, strategy_id)
        if row["status"] not in ("APPROVED", "EXPERIMENT"):
            raise RegistryError(f"{strategy_id} nie jest aktywna (stan {row['status']})")
        _set(con, strategy_id, "SUSPENDED", reason, actor, now, severity="critical")


def resume(db: Database, strategy_id: str, *, actor: str, now: datetime, reason: str) -> None:
    """Lift a suspension. The strategy returns to what the lab allowed, never higher."""
    with db.write() as con:
        row = _row(con, strategy_id)
        if row["status"] != "SUSPENDED":
            raise RegistryError(f"{strategy_id} nie jest wstrzymana (stan {row['status']})")
        verdict = con.execute(
            "SELECT json_extract(evidence, '$.verdict') FROM strategies WHERE id = ?", (strategy_id,)
        ).fetchone()[0]
        if verdict == "REJECTED":
            raise RegistryError(f"{strategy_id} nie wroci, bo ostatnie badanie jej nie wybralo")
        _set(con, strategy_id, verdict, reason, actor, now, severity="warning")


def _row(con: sqlite3.Connection, strategy_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = con.execute("SELECT * FROM strategies WHERE id = ?", (strategy_id,)).fetchone()
    if row is None:
        raise RegistryError(f"nie ma strategii {strategy_id}")
    return row


def _set(
    con: sqlite3.Connection,
    strategy_id: str,
    status: str,
    reason: str,
    actor: str,
    now: datetime,
    severity: str = "info",
) -> None:
    con.execute(
        "UPDATE strategies SET status = ?, reason = ?, updated = ? WHERE id = ?",
        (status, reason, iso(now), strategy_id),
    )
    text = f"strategia {strategy_id} {_WORDS[status]}: {reason or 'bez podanego powodu'}"
    payload = {"strategy": strategy_id, "status": status, "reason": reason, "message": text}
    log(con, actor, "strategy", payload, now=now, ref=strategy_id, severity=severity)
