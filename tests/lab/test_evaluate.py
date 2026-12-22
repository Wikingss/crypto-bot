"""From tables of results to verdicts: the rules are fixed and nobody can argue with them."""

from datetime import UTC, date, datetime

import numpy as np
import polars as pl
import pytest

from desk.lab import accounts
from desk.lab.accounts import outlook
from desk.lab.evaluate import CASES, evaluate, score, side_checks
from desk.lab.report import LabReport
from desk.lab.study import SCENARIOS, Period, Study
from desk.lab.universe import trials
from desk.lab.verdict import contradicted
from desk.quant.bars import MINUTE

RESEARCH = Period(date(2010, 1, 4), date(2017, 12, 29))
HOLDOUT = Period(date(2018, 1, 2), date(2019, 12, 31))
TRIALS = [t for t in trials() if t.family in ("noise", "trend", "late")]
NOW = datetime(2026, 12, 22, tzinfo=UTC)


def study(period: Period, edges: dict[int, float], seed: int, cost: float = 0.02) -> Study:
    """One trade a day per trial, with the given mean result."""
    days = period.days()
    rng = np.random.default_rng(seed)
    base = rng.normal(-0.03, 1.0, size=(days.size, len(TRIALS)))
    for column, mean in edges.items():
        base[:, column] += 0.03 + mean
    daily = {name: base - cost * (factor - 1) for name, factor in SCENARIOS.items()}
    frames = []
    for k, trial in enumerate(TRIALS):
        n = days.size
        entry = (days - 719_163) * 1440 * MINUTE + 12 * 60 * MINUTE
        frames.append(
            pl.DataFrame(
                {
                    "trial": [trial.id] * n, "symbol": [trial.units[0].symbol] * n, "signal_time": entry,
                    "entry_time": entry, "exit_time": entry + 60 * MINUTE, "day": days,
                    "side": np.ones(n, dtype=np.int64), "entry": np.full(n, 4000.0),
                    "exit": np.full(n, 4000.0), "stop": np.full(n, 20.0), "r": base[:, k],
                    "cost_r": np.full(n, cost), "reason": ["TIME"] * n,
                }
            )
        )  # fmt: skip
    count = np.ones((days.size, len(TRIALS)), dtype=np.int64)
    per_trade = {name: x.mean(axis=0) for name, x in daily.items()}
    trades = pl.concat(frames).sort("trial", "entry_time")
    return Study([t.id for t in TRIALS], days, daily, count, per_trade, trades)


GOOD = next(k for k, t in enumerate(TRIALS) if t.cell == "trend-gold")
ALSO = next(k for k, t in enumerate(TRIALS) if t.cell == "noise-indices")


def report(edges, later=None):
    before = study(RESEARCH, edges, seed=1)
    after = study(HOLDOUT, edges if later is None else later, seed=2)
    return evaluate(before, after, TRIALS, created=NOW, draws=400)


@pytest.fixture(scope="module", autouse=True)
def few_draws():
    """Ten orders of the signals of one minute would only cost time here."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(accounts, "ORDERS", 2)
        yield


@pytest.fixture(scope="module")
def strong():
    return report({GOOD: 0.15, ALSO: 0.13})


def test_a_score_describes_one_period():
    s = study(RESEARCH, {GOOD: 0.1}, seed=1)
    trades = s.trades.filter(pl.col("trial") == TRIALS[GOOD].id)
    found = score(s.daily["base"][:, GOOD], s.days, trades)
    x = s.daily["base"][:, GOOD]
    assert (found.start, found.end) == (date(2010, 1, 4), date(2017, 12, 29))
    assert found.trades == s.days.size
    assert found.mean_r == pytest.approx(x.mean())
    assert found.std_r == pytest.approx(trades["r"].std())
    assert found.sharpe == pytest.approx(x.mean() / x.std(ddof=1) * np.sqrt(252))
    assert found.win_rate == pytest.approx((x > 0).mean())
    assert found.positive_years in [k / 8 for k in range(9)]


def test_a_score_tells_buying_from_selling():
    s = study(RESEARCH, {}, seed=1)
    trades = s.trades.filter(pl.col("trial") == TRIALS[GOOD].id)
    sold = pl.int_range(pl.len()) % 3 == 0
    mixed = trades.with_columns(side=pl.when(sold).then(-1).otherwise(1))
    found = score(s.daily["base"][:, GOOD], s.days, mixed)
    assert found.buys == trades.filter(~sold).height
    assert found.buy_r == pytest.approx(trades.filter(~sold)["r"].mean())
    assert found.sell_r == pytest.approx(trades.filter(sold)["r"].mean())
    only = score(s.daily["base"][:, GOOD], s.days, trades)
    assert (only.buys, only.sell_r) == (only.trades, None)
    nothing = score(s.daily["base"][:, GOOD], s.days, trades.clear())
    assert (nothing.buy_r, nothing.std_r) == (None, 0.0)
    assert score(s.daily["base"][:, GOOD], s.days, trades.head(1)).std_r == 0.0


def test_a_real_edge_passes_every_gate_and_is_approved(strong):
    assert all(g.ok for g in strong.gates), strong.gates
    verdicts = {t.id: t.verdict for t in strong.trials}
    assert verdicts[TRIALS[GOOD].id] == "APPROVED"
    assert verdicts[TRIALS[ALSO].id] == "APPROVED"
    assert strong.quarter == date(2020, 1, 1)
    assert sum(v == "APPROVED" for v in verdicts.values()) <= 4


def test_every_trial_is_reported_the_bad_ones_too(strong):
    assert len(strong.trials) == len(TRIALS) == strong.trials_counted
    rejected = [t for t in strong.trials if t.verdict == "REJECTED"]
    assert len(rejected) >= len(TRIALS) - 4
    assert all(t.reasons for t in rejected)


def test_noise_is_never_approved():
    result = report({})
    assert not all(g.ok for g in result.gates)
    assert "APPROVED" not in {t.verdict for t in result.trials}


def test_an_edge_that_died_before_the_holdout_is_only_an_experiment():
    result = report({GOOD: 0.15, ALSO: 0.13}, later={GOOD: -0.15, ALSO: -0.15})
    gates = {g.name: g.ok for g in result.gates}
    assert gates["spa"]
    assert not gates["holdout"]
    assert "APPROVED" not in {t.verdict for t in result.trials}


def test_an_unopened_holdout_approves_nothing():
    result = evaluate(study(RESEARCH, {GOOD: 0.15}, seed=1), None, TRIALS, created=NOW, draws=200)
    assert {g.name: g.ok for g in result.gates}["holdout"] is False
    assert all(t.holdout is None for t in result.trials)
    assert "APPROVED" not in {t.verdict for t in result.trials}


def test_costs_that_eat_the_edge_block_the_approval():
    before = study(RESEARCH, {GOOD: 0.1, ALSO: 0.1}, seed=1, cost=0.4)
    after = study(HOLDOUT, {GOOD: 0.1, ALSO: 0.1}, seed=2, cost=0.4)
    result = evaluate(before, after, TRIALS, created=NOW, draws=200)
    assert not {g.name: g.ok for g in result.gates}["costs"]


def test_the_register_can_follow_every_verdict_of_the_lab(strong):
    """Otherwise it would refuse a study although nobody has touched it."""
    unopened = evaluate(study(RESEARCH, {GOOD: 0.15}, seed=1), None, TRIALS, created=NOW, draws=200)
    for found in (strong, unopened, report({GOOD: 0.15, ALSO: 0.13}, later={GOOD: -0.15, ALSO: -0.15})):
        assert {t.verdict for t in found.trials} > {"REJECTED"}
        assert contradicted(LabReport.model_validate_json(found.model_dump_json())) == []


def test_the_report_shows_the_rule_next_to_no_selection_at_all(strong):
    names = [p.name for p in strong.portfolios]
    assert len(names) == 2
    rule, everything = strong.portfolios
    assert rule.research.sharpe > everything.research.sharpe
    assert rule.holdout is not None
    assert rule.low < rule.research.mean_r * 10
    assert 0.5 < rule.probability <= 1


def test_curves_are_running_sums_at_month_ends(strong):
    curve = strong.curves[0]
    assert curve.months[0] == "2015-01"
    assert curve.months[-1] == "2019-12"
    assert curve.holdout_from == "2018-01"
    assert len(curve.months) == len(curve.total_r) == 60


def test_accounts_of_different_size_are_simulated_on_trades_not_used_for_the_choice(strong):
    cases = strong.accounts
    assert {c.balance for c in cases} == {1000.0, 10_000.0}
    assert all(c.months == 24 for c in cases)
    small = next(c for c in cases if c.balance == 1000 and c.contract == "1 oz")
    micro = next(c for c in cases if c.balance == 1000 and c.contract == "0.01 oz")
    assert small.traded < micro.traded


def test_accounts_are_shown_for_the_strategies_that_may_trade_now_too(strong):
    """The rule held others in the past, so its own accounts say little about these."""
    allowed = [t.id for t in strong.trials if t.verdict != "REJECTED"]
    own = []
    for period, seed in ((RESEARCH, 1), (HOLDOUT, 2)):
        whole = study(period, {GOOD: 0.15, ALSO: 0.13}, seed=seed)
        trades = whole.trades.filter(pl.col("trial").is_in(allowed))
        own += [outlook(whole.days, trades, case) for case in CASES]
    assert strong.running == own
    assert [c.period for c in strong.running] == ["2010-01 do 2017-12"] * 7 + ["2018-01 do 2019-12"] * 7
    assert strong.running[7:] != strong.accounts


def test_a_month_without_any_prices_is_not_a_quiet_month():
    whole = study(RESEARCH, {GOOD: 0.15}, seed=1)
    march = range(date(2012, 3, 1).toordinal(), date(2012, 4, 1).toordinal())
    kept = ~np.isin(whole.days, march)
    before = Study(
        whole.ids, whole.days[kept], {name: x[kept] for name, x in whole.daily.items()}, whole.count[kept],
        whole.per_trade, whole.trades.filter(~pl.col("day").is_in(march)),
    )  # fmt: skip
    found = evaluate(before, None, TRIALS, created=NOW, draws=200)
    assert {c.months for c in found.running} == {8 * 12 - 1}
    assert {c.period for c in found.running} == {"2010-01 do 2017-12"}


def test_without_a_strategy_that_may_trade_there_is_no_account_to_show():
    result = report(dict.fromkeys(range(len(TRIALS)), -0.3))
    assert {t.verdict for t in result.trials} == {"REJECTED"}
    assert result.running == []


def test_the_market_kept_aside_is_shown_without_a_verdict():
    before, after = study(RESEARCH, {GOOD: 0.1}, seed=1), study(HOLDOUT, {}, seed=2)
    found = side_checks(before, after, TRIALS)
    assert [c.id for c in found] == [t.id for t in TRIALS]
    assert found[GOOD].research.mean_r > 0
    assert found[GOOD].holdout is not None
    assert side_checks(before, None, TRIALS)[0].holdout is None
