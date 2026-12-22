"""`desk lab …`: import history, test every trial, open the sealed period, publish what came out."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from desk import registry
from desk.context import Context
from desk.data.histdata import SpreadProfile, import_minute_archives, import_tick_archives
from desk.lab import report, stops
from desk.lab.evaluate import evaluate, side_checks
from desk.lab.report import Opening
from desk.lab.study import HOLDOUT, RESEARCH, Period, Study, run
from desk.lab.universe import Trial, checks, trials
from desk.markets import MARKETS
from desk.quant.bars import resample
from desk.quant.strategy import code_fingerprint
from desk.store.db import dumps, iso

#: Measured spreads for the markets whose history has bid prices only.
SPREADS = Path(__file__).parents[3] / "research" / "spreads.json"

NOTES = (
    "Złoto ma prawdziwe ceny kupna i sprzedaży. Przed 16.12.2018 spread dostawcy jest sztuczny i szerszy "
    "od rynkowego, więc koszty z tamtych lat są raczej zawyżone.",
    "Waluty, indeksy i srebro mają prawdziwą cenę kupna, a cena sprzedaży jest dołożona z typowego "
    "dzisiejszego spreadu dla danej godziny, bo pytanie brzmi: czy to zarobi przy dzisiejszych kosztach.",
    "Od 20.02 do 31.07.2023 dostawca ma dziury we wszystkich rynkach. Te miesiące są pominięte.",
    "Rodzina „trend” powstała po lekturze publikacji sięgających października 2026, więc jej wynik na danych "
    "odłożonych na koniec nie jest w pełni niezależny. W pełni czysty jest dopiero handel na demo.",
    "Wynik z przeszłości niczego nie obiecuje. Na żywo wyniki są zwykle wyraźnie gorsze niż w badaniu.",
)

type Progress = Callable[[str], None]


class LabError(RuntimeError):
    """The lab refuses; the message says what to do about it."""


@dataclass(frozen=True)
class Plan:
    tested: tuple[Trial, ...]
    aside: tuple[Trial, ...]
    """Calculated for information only."""
    research: Period = RESEARCH
    holdout: Period = HOLDOUT
    draws: int = 5000

    @property
    def symbols(self) -> list[str]:
        return sorted({u.symbol for t in (*self.tested, *self.aside) for u in t.units})


def main(argv: Sequence[str], ctx: Context) -> int:
    parser = argparse.ArgumentParser(prog="desk lab", description="Laboratorium strategii")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("import", help="wczytaj archiwa ZIP z histdata.com")
    load.add_argument("folder", type=Path)
    study = commands.add_parser("research", help="przelicz wszystkie proby na okresie badawczym")
    sealed = commands.add_parser(
        "holdout", help="otworz dane odlozone na koniec; kazde otwarcie sie zapisuje"
    )
    sealed.add_argument("--reason", required=True, help="po co otwierasz te dane")
    for command in (load, study, sealed):
        command.add_argument("--workers", type=int, default=2, help="ile procesow naraz")
    commands.add_parser("stops", help="policz stopy zapisanych transakcji, z nich doctor ocenia brokera")
    args = parser.parse_args(argv)
    plan = Plan(trials(), checks())
    try:
        if args.command == "import":
            import_archives(ctx, args.folder, workers=args.workers)
        elif args.command == "research":
            research(ctx, plan, workers=args.workers, progress=print)
        elif args.command == "stops":
            publish_stops(ctx)
        else:
            plan = replace(plan, holdout=_sealed(ctx, plan))
            holdout(ctx, plan, reason=args.reason, workers=args.workers, progress=print)
    except (LabError, FileNotFoundError) as exc:
        print(f"BLAD: {exc}", file=sys.stderr)
        return 1  # argparse ends with 2 when the command itself is wrong
    return 0


def research(ctx: Context, plan: Plan, *, workers: int = 2, progress: Progress = lambda _: None) -> None:
    """Run every trial on the open period and publish all results, the bad ones too.

    Of a repeated study this is only the first half: until `holdout` has been run again, the published
    study and the strategies that it let trade stay as they are.
    """
    _about(ctx).unlink(missing_ok=True)  # until the end the stored results are not usable
    inputs = _inputs(ctx, plan)
    results = run(ctx.store, (*plan.tested, *plan.aside), plan.research, workers=workers, progress=progress)
    results.save(_folder(ctx) / "research")
    previous = report.load(_published(ctx))
    if previous is None or not previous.openings:
        _publish(ctx, plan, results, None, openings=[])
    _about(ctx).write_text(json.dumps(inputs, indent=1), encoding="utf-8")
    if previous and previous.openings:
        progress(
            'To polowa badania. Druga: desk lab holdout --reason "...". Do tego czasu nic sie nie zmienia.'
        )


def holdout(
    ctx: Context, plan: Plan, *, reason: str, workers: int = 2, progress: Progress = lambda _: None
) -> None:
    """Open the sealed period. The opening is recorded before the first price of it is read."""
    if not reason.strip():
        raise LabError("podaj powod otwarcia danych odlozonych na koniec")
    previous = report.load(_published(ctx))
    if previous is None or not _about(ctx).exists():
        raise LabError("najpierw uruchom: desk lab research")
    stored, inputs = json.loads(_about(ctx).read_text("utf-8")), _inputs(ctx, plan)
    if changed := [name for name, value in inputs.items() if stored.get(name) != value]:
        raise LabError(f"od badania zmienilo sie: {', '.join(changed)}; uruchom najpierw: desk lab research")

    opening = Opening(ts=ctx.clock.now(), reason=reason.strip(), code=code_fingerprint())
    openings = [*previous.openings, opening]
    report.save(previous.model_copy(update={"openings": openings}), _published(ctx))
    row = {
        "ts": iso(opening.ts),
        "strategy_id": "*",
        "fingerprint": opening.code,
        "data_fp": hashlib.sha256(dumps(inputs).encode()).hexdigest()[:16],
        "reason": opening.reason,
        "result": "",
    }
    ctx.db.insert("holdout_access", row)
    results = run(ctx.store, (*plan.tested, *plan.aside), plan.holdout, workers=workers, progress=progress)
    results.save(_folder(ctx) / "holdout")
    _publish(ctx, plan, Study.load(_folder(ctx) / "research"), results, openings=openings)
    publish_stops(ctx)


def publish_stops(ctx: Context) -> None:
    """Measure how far away the stops of the admitted strategies stood in the sealed period.

    Its trades were stored when it was opened. Nothing is run or chosen again, so this is no opening.
    """
    study, folder = report.load(_published(ctx)), _folder(ctx) / "holdout"
    if study is None or not study.openings or not folder.exists():
        raise LabError("nie ma zapisanych transakcji z danych odlozonych na koniec: desk lab holdout")
    sealed = Study.load(folder)
    count = dict(sealed.trades.group_by("trial").len().iter_rows())
    same = all(t.holdout and t.holdout.trades == count.get(t.id, 0) for t in study.trials)
    if study.code != code_fingerprint() or not same:
        raise LabError("zapisane transakcje sa z innego badania niz opublikowane, powtorz: desk lab holdout")
    report.save(stops.measure(ctx.store, study, sealed), _published(ctx).with_name("stops.json"))


def import_archives(ctx: Context, folder: Path, *, workers: int = 2) -> None:
    files = sorted(folder.glob("*.zip"))
    ticks = [p for p in files if "_T" in p.name.upper()]
    minutes = [p for p in files if "_M1" in p.name.upper()]
    if not ticks and not minutes:
        raise LabError(f"w katalogu {folder} nie ma archiwow ZIP z histdata.com")
    done = [
        *import_tick_archives(ticks, ctx.store, workers=workers),
        *import_minute_archives(minutes, ctx.store, profiles(), workers=workers),
    ]
    for result in done:
        print(f"{result.file}: {result.error or f'{result.bars} minut'}")
    if failed := [r.file for r in done if r.error]:
        raise LabError(f"nie wczytano: {', '.join(failed)}")


def profiles() -> dict[str, SpreadProfile]:
    stored = json.loads(SPREADS.read_text("utf-8"))["profiles"]
    return {name: SpreadProfile(tuple(bp)) for name, bp in stored.items()}


def _publish(
    ctx: Context, plan: Plan, open_period: Study, sealed: Study | None, *, openings: list[Opening]
) -> None:
    ids, aside = [t.id for t in plan.tested], [t.id for t in plan.aside]
    until = plan.holdout if sealed else plan.research
    found = evaluate(
        open_period.only(ids),
        sealed.only(ids) if sealed else None,
        plan.tested,
        created=ctx.clock.now(),
        data=_fingerprints(ctx, plan, until.end),
        notes=NOTES,
        yen=_yen(ctx, plan.research.start, until.end),
        draws=plan.draws,
    )
    side = side_checks(open_period.only(aside), sealed.only(aside) if sealed else None, plan.aside)
    found = found.model_copy(update={"checks": side, "openings": openings})
    report.save(found, _published(ctx))
    registry.sync(ctx.db, found, now=ctx.clock.now())


def _published(ctx: Context) -> Path:
    return ctx.settings.home / "research" / "results.json"


def _folder(ctx: Context) -> Path:
    return ctx.settings.data_dir / "lab"


def _about(ctx: Context) -> Path:
    return _folder(ctx) / "about.json"


def _inputs(ctx: Context, plan: Plan) -> dict[str, object]:
    """Everything that the results of the open period depend on, by the name shown to the owner."""
    return {
        "kod": code_fingerprint(),
        "dane": _fingerprints(ctx, plan, plan.research.end),
        "lista prob": [t.id for t in (*plan.tested, *plan.aside)],
    }


def _sealed(ctx: Context, plan: Plan) -> Period:
    """The sealed period goes on for as long as every market has prices. Otherwise nothing could ever be
    chosen for another quarter."""
    last = []
    for symbol in plan.symbols:
        feed = MARKETS[symbol].feed
        if not (months := ctx.store.months(feed, symbol)):
            return plan.holdout
        begin = datetime.fromisoformat(f"{months[-1]}-01T00:00:00+00:00")
        last.append(max(ctx.store.load(feed, symbol, begin, begin + timedelta(days=32))["t"]).date())
    return Period(plan.holdout.start, max(plan.holdout.end, min(last)))


def _midnight_after(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(), UTC)


def _fingerprints(ctx: Context, plan: Plan, end: date) -> dict[str, str]:
    return {s: ctx.store.fingerprint(MARKETS[s].feed, s, None, _midnight_after(end)) for s in plan.symbols}


def _yen(ctx: Context, start: date, end: date) -> dict[int, float]:
    """Last dollar-yen rate before each day; it only converts the size of yen crosses into dollars."""
    first = _midnight_after(start - timedelta(days=15))
    m1 = ctx.store.load(MARKETS["USDJPY"].feed, "USDJPY", first, _midnight_after(end))
    if m1.is_empty():
        return {}
    bars = resample(m1, "USDJPY", 1440)
    days = np.arange(start.toordinal(), end.toordinal() + 1)
    known = np.maximum(np.searchsorted(bars.day, days) - 1, 0)
    return dict(zip(days.tolist(), bars.c[known].tolist(), strict=True))
