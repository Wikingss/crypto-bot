"""From results to verdicts. Every threshold here was written down before the results were seen.

What is judged is the whole procedure "each quarter, trade what the rule picks". A single strategy
is approved only as a part of a procedure that has proven itself.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime

import numpy as np
import polars as pl

from desk.domain import Side
from desk.lab.accounts import Case, months, summary
from desk.lab.report import (
    AccountCase,
    Curve,
    Gate,
    LabReport,
    Portfolio,
    Score,
    SideCheck,
    Trial,
    Verdict,
)
from desk.lab.select import Choice, choose, follow, next_quarter, walk
from desk.lab.stats import (
    TRADING_DAYS,
    best_block,
    bootstrap_mean,
    dsr,
    long_run_sd,
    max_drawdown,
    moments,
    multiplicity,
    pbo,
    profit_factor,
    psr,
)
from desk.lab.study import Study
from desk.lab.universe import Trial as Tested
from desk.quant.bars import Floats, Ints
from desk.quant.strategy import code_fingerprint
from desk.risk import RiskLimits

SPA_LEVEL = 0.10
PSR_LEVEL = 0.90
MIN_TRADES = 300
MIN_LOSERS = 20

_HIGHEST = RiskLimits(per_trade=0.01, open_total=0.02, daily_loss=0.03, drawdown=0.10)
#: Accounts of the owner's question. The last two take the highest risk that the code allows at all.
CASES = (
    Case(1000, "1 oz", RiskLimits()),
    Case(1000, "0.1 oz", RiskLimits()),
    Case(1000, "0.01 oz", RiskLimits()),
    Case(10_000, "1 oz", RiskLimits()),
    Case(10_000, "0.01 oz", RiskLimits()),
    Case(1000, "0.01 oz", _HIGHEST),
    Case(10_000, "0.01 oz", _HIGHEST),
)


def evaluate(
    research: Study,
    holdout: Study | None,
    tested: Sequence[Tested],
    *,
    created: datetime,
    data: Mapping[str, str] | None = None,
    notes: Sequence[str] = (),
    yen: Mapping[int, float] | None = None,
    draws: int = 5000,
) -> LabReport:
    """Judge the procedure and every trial. Without a holdout nothing can be approved."""
    if [t.id for t in tested] != research.ids or (holdout and holdout.ids != research.ids):
        raise ValueError("wyniki nie pasuja do listy prob")
    whole = _join(research, holdout) if holdout else research
    cells = [t.cell for t in tested]
    base = research.daily["base"]
    many = multiplicity(base, draws=draws)
    doubled = multiplicity(base, block=2 * many.block, draws=draws)
    luck = pbo(base)

    rule = walk(whole.daily["base"], whole.count, whole.days, cells)
    picked = _Series("Reguła wyboru", rule.days, rule.daily, _trades_of(rule.choices, whole))
    equal = _Series(
        "Wszystko naraz",
        rule.days,
        whole.daily["base"][-rule.days.size :].mean(axis=1),
        whole.trades.filter(pl.col("day") >= rule.days[0]),
    )
    end = int(research.days[-1])
    before, after = picked.until(end), picked.since(end + 1) if holdout else None
    stressed = follow(rule.choices, whole.daily["stress"], whole.days)[rule.days <= end]
    gates = _gates(max(many.spa, doubled.spa), before, stressed, after)

    quarter = next_quarter(date.fromordinal(int(whole.days[-1])))
    table = (whole.daily["base"], whole.count, whole.days, cells, quarter)
    chosen, candidates = choose(*table), choose(*table, hurdle=0.0)
    trials = [
        _judge(
            trial,
            _Series(trial.id, research.days, base[:, k], _only(research, trial.id)),
            _Series(trial.id, holdout.days, holdout.daily["base"][:, k], _only(holdout, trial.id))
            if holdout
            else None,
            stressed=float(research.per_trade["stress"][k]),
            deflated=dsr(base[:, k], len(tested)),
            adjusted_p=float(many.adjusted[k]),
            chosen=k in chosen,
            candidate=k in candidates,
            proven=all(g.ok for g in gates),
        )
        for k, trial in enumerate(tested)
    ]
    sealed_from = date.fromordinal(int(holdout.days[0])).strftime("%Y-%m") if holdout else None
    lines = [picked, equal] + [
        _Series(tested[k].id, whole.days, whole.daily["base"][:, k], whole.trades) for k in candidates
    ]
    unseen = after or picked.since(end - 3 * 365)
    allowed = pl.col("trial").is_in([t.id for t in trials if t.verdict != "REJECTED"])
    running = [
        (part.days, part.trades.filter(allowed).sort("entry_time", "trial", "symbol"))
        for part in (research, holdout)
        if part and candidates
    ]
    return LabReport(
        created=created,
        code=code_fingerprint(),
        data=dict(data or {}),
        trials_counted=len(tested),
        pbo=luck.probability,
        winner_loses=luck.loss,
        spa=many.spa,
        trials=trials,
        portfolios=[
            _portfolio(picked, "Co kwartał najwyżej cztery pomysły z najlepszą przeszłością", end),
            _portfolio(equal, "Wszystkie próby po równo, bez wybierania: punkt odniesienia", end),
        ],
        curves=[_curve(line, sealed_from) for line in lines],
        accounts=[_account(unseen.days, unseen.trades, case, yen) for case in CASES],
        running=[_account(*part, case, yen) for part in running for case in CASES],
        notes=list(notes),
        gates=gates,
        quarter=quarter,
    )


def side_checks(research: Study, holdout: Study | None, tested: Sequence[Tested]) -> list[SideCheck]:
    return [
        SideCheck(
            id=trial.id,
            family=trial.family,
            params=dict(trial.params),
            symbols=[u.symbol for u in trial.units],
            research=score(research.daily["base"][:, k], research.days, _only(research, trial.id)),
            holdout=score(holdout.daily["base"][:, k], holdout.days, _only(holdout, trial.id))
            if holdout
            else None,
        )
        for k, trial in enumerate(tested)
    ]


@dataclass(frozen=True)
class _Series:
    """Daily results of something that was traded, and the trades behind them."""

    name: str
    days: Ints
    daily: Floats
    trades: pl.DataFrame

    def until(self, day: int) -> _Series:
        return self._part(self.days <= day, pl.col("day") <= day)

    def since(self, day: int) -> _Series:
        return self._part(self.days >= day, pl.col("day") >= day)

    def _part(self, rows: np.ndarray[tuple[int], np.dtype[np.bool_]], trades: pl.Expr) -> _Series:
        return replace(self, days=self.days[rows], daily=self.daily[rows], trades=self.trades.filter(trades))

    @property
    def score(self) -> Score:
        return score(self.daily, self.days, self.trades)


def score(daily: Floats, days: Ints, trades: pl.DataFrame) -> Score:
    r = trades["r"].to_numpy()
    years = np.array([date.fromordinal(int(d)).year for d in days])
    totals = np.array([daily[years == y].sum() for y in np.unique(years)])
    error = float(long_run_sd(daily[:, None], max(5.0, best_block(daily)))[0]) / np.sqrt(daily.size)
    bought, sold = (r[trades["side"].to_numpy() == side] for side in Side)
    return Score(
        start=date.fromordinal(int(days[0])),
        end=date.fromordinal(int(days[-1])),
        trades=r.size,
        mean_r=float(r.mean()) if r.size else 0.0,
        cost_r=float(trades["cost_r"].to_numpy().mean()) if r.size else 0.0,
        sharpe=moments(daily).sharpe * float(np.sqrt(TRADING_DAYS)),
        t=float(daily.mean()) / error if error > 1e-12 else 0.0,
        profit_factor=profit_factor(r) if (r < 0).any() else None,
        win_rate=float((r > 0).mean()) if r.size else 0.0,
        max_drawdown_r=max_drawdown(daily),
        positive_years=float((totals > 0).mean()),
        buys=bought.size,
        buy_r=float(bought.mean()) if bought.size else None,
        sell_r=float(sold.mean()) if sold.size else None,
    )


def _gates(spa: float, before: _Series, stressed: Floats, after: _Series | None) -> list[Gate]:
    m = moments(before.daily)
    confidence = psr(m.sharpe, m.n, skew=m.skew, kurtosis=m.kurtosis)
    losers = int((before.trades["r"] < 0).sum())
    return [
        Gate(
            name="spa",
            ok=spa <= SPA_LEVEL,
            detail=f"Szansa, że najlepsza próba to samo szczęście: {spa:.1%}, dozwolone {SPA_LEVEL:.0%}",
        ),
        Gate(
            name="walk",
            ok=confidence >= PSR_LEVEL,
            detail=f"Pewność, że reguła zarabia poza próbą: {confidence:.1%}, wymagane {PSR_LEVEL:.0%}",
        ),
        Gate(
            name="costs",
            ok=float(stressed.mean()) > 0,
            detail=f"Średnio dziennie przy kosztach o połowę wyższych: {stressed.mean():+.4f} R",
        ),
        Gate(
            name="trades",
            ok=before.trades.height >= MIN_TRADES and losers >= MIN_LOSERS,
            detail=f"Transakcje poza próbą: {before.trades.height}, w tym stratne {losers}",
        ),
        Gate(
            name="holdout",
            ok=after is not None and float(after.daily.mean()) > 0,
            detail="Dane odłożone na koniec nie były jeszcze otwarte"
            if after is None
            else f"Średnio dziennie na danych odłożonych na koniec: {after.daily.mean():+.4f} R",
        ),
    ]


def _judge(
    trial: Tested,
    research: _Series,
    holdout: _Series | None,
    *,
    stressed: float,
    deflated: float,
    adjusted_p: float,
    chosen: bool,
    candidate: bool,
    proven: bool,
) -> Trial:
    found, later = research.score, holdout.score if holdout else None
    doubts = []
    if found.trades < MIN_TRADES:
        doubts.append(f"za mało transakcji: {found.trades} z {MIN_TRADES}")
    if found.mean_r <= 0:
        doubts.append("traci po kosztach")
    elif stressed <= 0:
        doubts.append("traci, gdy koszty są o połowę wyższe")
    if later and later.mean_r <= 0:
        doubts.append("traci na danych odłożonych na koniec")
    if adjusted_p > 0.05:
        doubts.append("osobno nie do odróżnienia od szczęścia")
    verdict: Verdict = "REJECTED"
    if candidate:
        # not being provable on its own is no obstacle: the evidence is that of the procedure
        solid = found.trades >= MIN_TRADES and stressed > 0 and later is not None and later.mean_r > 0
        verdict = "APPROVED" if proven and chosen and solid else "EXPERIMENT"
        if not proven:
            doubts.append("sama metoda wyboru nie przeszła wszystkich bramek")
        elif not chosen:
            doubts.append("wynik z przeszłości poniżej progu wyboru")
    elif not doubts:
        doubts.append("inny wariant albo inny pomysł ma lepszy wynik")
    return Trial(
        id=trial.id,
        family=trial.family,
        params=dict(trial.params),
        group=trial.group.value,
        symbols=[u.symbol for u in trial.units],
        research=found,
        stressed_mean_r=stressed,
        deflated=deflated,
        holdout=later,
        verdict=verdict,
        reasons=doubts,
        adjusted_p=adjusted_p,
    )


def _portfolio(series: _Series, description: str, end: int) -> Portfolio:
    before, after = series.until(end), series.since(end + 1)
    m = moments(before.daily)
    low, high, _ = bootstrap_mean(before.daily)
    return Portfolio(
        name=series.name,
        description=description,
        research=before.score,
        holdout=after.score if after.days.size else None,
        probability=psr(m.sharpe, m.n, skew=m.skew, kurtosis=m.kurtosis),
        low=low,
        high=high,
    )


def _curve(series: _Series, sealed_from: str | None) -> Curve:
    month = np.array([date.fromordinal(int(d)).strftime("%Y-%m") for d in series.days])
    last = np.flatnonzero(np.append(month[1:] != month[:-1], True))
    total = np.cumsum(series.daily)
    return Curve(
        name=series.name,
        months=month[last].tolist(),
        total_r=[round(float(x), 4) for x in total[last]],
        holdout_from=sealed_from,
    )


def _account(days: Ints, trades: pl.DataFrame, case: Case, yen: Mapping[int, float] | None) -> AccountCase:
    first, last = (date.fromordinal(int(days[i])) for i in (0, -1))
    covered = {date.fromordinal(int(day)).replace(day=1) for day in days}
    found = [month for month in months(trades, case, first, last, yen) if month.start in covered]
    return summary(found, case).model_copy(update={"period": f"{first:%Y-%m} do {last:%Y-%m}"})


def _trades_of(choices: Sequence[Choice], study: Study) -> pl.DataFrame:
    """Trades of the chosen trials, each in its own quarter, in time order."""
    rows = [
        (study.ids[k], c.start.toordinal(), next_quarter(c.start).toordinal())
        for c in choices
        for k in c.trials
    ]
    schema = {"trial": pl.String, "first": pl.Int64, "beyond": pl.Int64}
    return (
        study.trades.join(pl.DataFrame(rows, schema=schema, orient="row"), on="trial")
        .filter((pl.col("day") >= pl.col("first")) & (pl.col("day") < pl.col("beyond")))
        .drop("first", "beyond")
        .sort("entry_time", "trial", "symbol")
    )


def _only(study: Study, trial: str) -> pl.DataFrame:
    return study.trades.filter(pl.col("trial") == trial)


def _join(a: Study, b: Study) -> Study:
    return Study(
        ids=a.ids,
        days=np.concatenate((a.days, b.days)),
        daily={name: np.concatenate((x, b.daily[name])) for name, x in a.daily.items()},
        count=np.concatenate((a.count, b.count)),
        per_trade={},
        trades=pl.concat((a.trades, b.trades)),
    )
