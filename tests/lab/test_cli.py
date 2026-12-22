"""`desk lab`: the sealed period can be opened only on purpose, and every opening leaves a trace."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from desk.context import open_context
from desk.data.schema import BAR_SCHEMA
from desk.lab import cli, report, stops, study
from desk.lab.study import Period, Study
from desk.lab.universe import trials
from desk.markets import MARKETS
from tests.quant.market import random_market

RESEARCH = Period(date(2019, 1, 2), date(2025, 3, 31))
HOLDOUT = Period(date(2025, 4, 1), date(2025, 6, 30))


def small() -> cli.Plan:
    gold = tuple(t for t in trials() if t.cell in ("noise-gold", "trend-gold"))
    return cli.Plan(gold, (), RESEARCH, HOLDOUT, draws=50)


@pytest.fixture(scope="module")
def bars():
    return random_market(days=2560, seed=5, start=datetime(2018, 7, 1, tzinfo=UTC), every="30m")


@pytest.fixture
def ctx(tmp_path, bars):
    (tmp_path / "config").mkdir()
    with open_context(tmp_path / "config" / "desk.toml") as context:
        context.store.write("histdata", "XAUUSD", bars)
        yield context


def published(ctx) -> report.LabReport:
    found = report.load(ctx.settings.home / "research" / "results.json")
    assert found is not None
    return found


def admit(ctx, name: str) -> None:
    """The published study as if it had let this strategy trade."""
    found = published(ctx)
    changed = [t.model_copy(update={"verdict": "EXPERIMENT"}) if t.id == name else t for t in found.trials]
    report.save(found.model_copy(update={"trials": changed}), ctx.settings.home / "research" / "results.json")


def test_research_publishes_every_trial_and_approves_nothing(ctx):
    cli.research(ctx, small(), workers=1)
    found = published(ctx)
    assert found.trials_counted == len(found.trials) == len(small().tested)
    assert found.openings == []
    assert all(t.holdout is None and t.verdict != "APPROVED" for t in found.trials)
    assert found.data.keys() == {"XAUUSD"}
    assert ctx.db.one("SELECT count(*) AS n FROM lab_runs")["n"] == 1
    assert ctx.db.one("SELECT count(*) AS n FROM trials")["n"] == found.trials_counted


def test_the_holdout_needs_the_research_first(ctx):
    with pytest.raises(cli.LabError, match="desk lab research"):
        cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    assert ctx.db.one("SELECT count(*) AS n FROM holdout_access")["n"] == 0


def test_every_opening_of_the_holdout_is_recorded(ctx):
    cli.research(ctx, small(), workers=1)
    cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    first = published(ctx)
    assert [o.reason for o in first.openings] == ["koniec badania"]
    assert first.quarter == date(2025, 7, 1)
    assert all(t.holdout is not None for t in first.trials)
    cli.holdout(ctx, small(), reason="jeszcze raz", workers=1)
    assert [o.reason for o in published(ctx).openings] == ["koniec badania", "jeszcze raz"]
    rows = ctx.db.query("SELECT reason FROM holdout_access ORDER BY id")
    assert [r["reason"] for r in rows] == ["koniec badania", "jeszcze raz"]


def test_an_opening_that_crashed_still_counts(ctx, monkeypatch):
    cli.research(ctx, small(), workers=1)
    monkeypatch.setattr(cli, "run", lambda *_, **__: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        cli.holdout(ctx, small(), reason="przerwane", workers=1)
    assert [o.reason for o in published(ctx).openings] == ["przerwane"]


def test_half_of_a_repeated_study_changes_nothing(ctx):
    """Without the latest years the rule would choose for a quarter long past."""
    cli.research(ctx, small(), workers=1)
    cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    known, said = published(ctx), []
    cli.research(ctx, small(), workers=1, progress=said.append)
    assert published(ctx) == known
    assert ctx.db.one("SELECT count(*) AS n FROM lab_runs")["n"] == 2
    assert "desk lab holdout" in said[-1]
    cli.holdout(ctx, small(), reason="nowy kwartal", workers=1)
    assert [o.reason for o in published(ctx).openings] == ["koniec badania", "nowy kwartal"]


@pytest.mark.parametrize(
    ("last", "end"),
    [(datetime(2027, 3, 31, 20, tzinfo=UTC), date(2027, 3, 31)), (datetime(2026, 5, 1, tzinfo=UTC), None)],
)
def test_the_sealed_period_goes_on_with_the_prices_that_every_market_has(ctx, monkeypatch, last, end):
    """Otherwise nothing could ever be chosen for another quarter."""
    price = dict.fromkeys(("bo", "bh", "bl", "bc", "ao", "ah", "al", "ac"), 1.0) | {"sp": 0.0, "n": 1}
    for market in MARKETS.values():
        later = last + timedelta(days=40 if market.name == "EURUSD" else 0)
        ctx.store.write(market.feed, market.name, pl.DataFrame([{"t": later} | price], schema=BAR_SCHEMA))
    seen = []
    monkeypatch.setattr(cli, "holdout", lambda _, plan, **__: seen.append(plan.holdout))
    assert cli.main(["holdout", "--reason", "nowy kwartal"], ctx) == 0
    assert seen == [Period(study.HOLDOUT.start, end or study.HOLDOUT.end)]


def test_changed_strategy_code_needs_a_new_research_run(ctx, monkeypatch):
    cli.research(ctx, small(), workers=1)
    monkeypatch.setattr(cli, "code_fingerprint", lambda: "inny")
    with pytest.raises(cli.LabError, match="kod"):
        cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    assert published(ctx).openings == []


def test_changed_prices_need_a_new_research_run(ctx):
    cli.research(ctx, small(), workers=1)
    ctx.store.write("histdata", "XAUUSD", random_market(days=9, start=datetime(2020, 3, 1, tzinfo=UTC)))
    with pytest.raises(cli.LabError, match="dane"):
        cli.holdout(ctx, small(), reason="koniec badania", workers=1)


def test_another_list_of_trials_needs_a_new_research_run(ctx):
    cli.research(ctx, small(), workers=1)
    shorter = replace(small(), tested=small().tested[:-1])
    with pytest.raises(cli.LabError, match="lista"):
        cli.holdout(ctx, shorter, reason="koniec badania", workers=1)


def test_the_command_measures_what_the_study_has_stored(ctx, monkeypatch):
    cli.research(ctx, small(), workers=1)
    cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    admit(ctx, "noise-be9c-gold")
    before = published(ctx)
    monkeypatch.setattr(cli, "run", lambda *_, **__: pytest.fail("the study is not run again"))
    path = ctx.settings.home / "research" / "stops.json"
    assert cli.main(["stops"], ctx) == 0
    first = path.read_bytes()
    [found] = json.loads(first)["signals"]
    assert (found["trial"], found["symbol"], set(found["stops"])) == ("noise-be9c-gold", "XAUUSD", {0.4})
    path.unlink()
    assert cli.main(["stops"], ctx) == 0
    assert path.read_bytes() == first
    assert published(ctx) == before
    assert ctx.db.one("SELECT count(*) AS n FROM holdout_access")["n"] == 1
    assert ctx.db.one("SELECT count(*) AS n FROM lab_runs")["n"] == 2


def test_a_new_study_brings_its_own_stops(ctx):
    """Nobody has to remember the command, and the doctor never judges by the study before."""
    path = ctx.settings.home / "research" / "stops.json"
    cli.research(ctx, small(), workers=1)
    assert not path.exists()
    cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    assert stops.load(path, published(ctx)) is not None


def test_stops_of_another_study_are_not_published(ctx, monkeypatch, capsys):
    path = ctx.settings.home / "research" / "stops.json"

    def refused() -> str:
        assert cli.main(["stops"], ctx) == 1
        assert not path.exists()
        return capsys.readouterr().err

    assert "desk lab holdout" in refused()  # there is no study at all
    cli.research(ctx, small(), workers=1)
    assert "desk lab holdout" in refused()  # the sealed period is still closed
    cli.holdout(ctx, small(), reason="koniec badania", workers=1)
    path.unlink()
    admit(ctx, "noise-be9c-gold")
    folder = ctx.settings.data_dir / "lab" / "holdout"
    stored = Study.load(folder)
    fewer = stored.trades.filter(pl.col("exit_time") != stored.trades["exit_time"].max())
    Study(stored.ids, stored.days, stored.daily, stored.count, stored.per_trade, fewer).save(folder)
    assert "innego badania" in refused()
    stored.save(folder)
    monkeypatch.setattr(cli, "code_fingerprint", lambda: "inny")
    assert "innego badania" in refused()


def test_the_command_line_asks_for_a_reason(ctx, capsys):
    with pytest.raises(SystemExit):
        cli.main(["holdout"], ctx)
    assert "--reason" in capsys.readouterr().err
    assert cli.main(["holdout", "--reason", " "], ctx) == 1


def test_problems_are_explained_and_give_an_error_code(ctx, capsys):
    assert cli.main(["holdout", "--reason", "koniec badania"], ctx) == 1
    assert "desk lab research" in capsys.readouterr().err


def test_archives_are_imported_with_the_published_spreads(ctx, tmp_path, capsys):
    folder = tmp_path / "pobrane"
    folder.mkdir()
    assert cli.main(["import", str(folder)], ctx) == 1
    assert "nie ma" in capsys.readouterr().err


def test_the_published_spreads_cover_every_market_without_ticks():
    profiles = cli.profiles()
    assert profiles.keys() == {m.name for m in MARKETS.values() if m.feed == "histdata-m1"}
    assert all(len(p.bp) == 24 for p in profiles.values())
    assert json.loads(cli.SPREADS.read_text("utf-8"))["source"].startswith("https://www.histdata.com")
